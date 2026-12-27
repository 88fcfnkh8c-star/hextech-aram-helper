"""检查发行版，校验便携包，并在主进程退出后安全地替换程序文件。"""

import hashlib
import json
import ntpath
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
import zlib
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from threading import Event
from urllib.parse import urljoin, urlsplit

import requests

from .config import APP_VERSION, UPDATES_DIR, USER_AGENT, is_safe_url
from .data.snapshot import ALL_FILES

MAX_DOWNLOAD_BYTES = 300 * 1024**2
MAX_UNPACKED_BYTES = 1024**3
_PORTABLE_EXE = "HextechAramHelper.exe"
# 与构建脚本的 onedir 资源布局一致，Python DLL 的小版本可随发行版变化。
_QT_MODULES = ("Core", "Gui", "Widgets", "Network")
_REQUIRED_FILES = (
    "_internal/base_library.zip",
    "_internal/PySide6/plugins/platforms/qwindows.dll",
    *(f"_internal/PySide6/Qt6{module}.dll" for module in _QT_MODULES),
    *(f"_internal/PySide6/Qt{module}.pyd" for module in _QT_MODULES),
    "_internal/assets/hextech_icon.ico", "_internal/assets/hextech_emblem.png",
    *(f"_internal/data/fallback/{name}" for name in ALL_FILES),
)
_MAX_CHECKSUM_BYTES = 16384
_VERSION = re.compile(
    r"[vV]?([0-9]+(?:\.[0-9]+)*)(?:-([a-zA-Z0-9.-]+)|([a-zA-Z][a-zA-Z0-9.-]*))?"
    r"(?:\+[a-zA-Z0-9.-]+)?"
)
# 两种常见命名分别把版本放在平台前后。保留预发布后缀和构建号，不能只比数字部分。
# 平台在前时，x86_64 内部的下划线不能作为版本分隔符。
_ASSET_VERSION = re.compile(
    r"(?:^|[- .]|(?<!x86)_)v?([0-9].*?)"
    r"(?:[-_](?:win(?:dows)?(?:64)?|x64|x86_64|amd64|portable))*\.zip$", re.I
)
_REPO = r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_-][a-zA-Z0-9._-]*"
_GITHUB_ASSET = re.compile(rf"https://github\.com/{_REPO}/releases/download/[^/?#]+/[^/?#]+")
_HASH = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])", re.I)
_ERRORS = (OSError, ValueError, RuntimeError, zipfile.BadZipFile, EOFError, zlib.error)
_Stop = Event | Callable[[], bool] | None


class UpdateError(RuntimeError):
    """更新源、网络、文件或更新包异常。"""


class _NetworkError(UpdateError):
    """只对网络传输失败重试，校验失败、取消和磁盘错误都必须立即停止。"""


@dataclass(frozen=True, slots=True)
class ReleaseInfo:
    version: str
    title: str = ""
    notes: str = ""
    download_url: str = ""
    sha256: str = ""
    size_bytes: int = 0
    html_url: str = ""
    source_kind: str = "manifest"
    published_at: str = ""


def _version_parts(text: str):
    match = _VERSION.fullmatch(text.strip()) if isinstance(text, str) and len(text) <= 100 else None
    if not match:
        return (), ()
    suffix = match[2] or match[3] or ""
    # 同版本正式版排在所有预发布版之后，rc.10 排在 rc.2 之后。
    tokens = tuple((0, int(s)) if s.isdigit() else (1, s.lower())
                   for s in re.findall(r"[0-9]+|[a-zA-Z-]+", suffix))
    return tuple(map(int, match[1].split("."))), (not suffix, tokens)


def parse_version(text: str) -> tuple[int, ...]:
    """提取数字主版本，无效输入返回空元组。"""
    return _version_parts(text)[0]


def is_newer_version(remote: str, current: str) -> bool:
    a, a_suffix = _version_parts(remote)
    b, b_suffix = _version_parts(current)
    if not a or not b:
        return False
    length = max(len(a), len(b))
    return (a + (0,) * (length - len(a)), a_suffix) > (b + (0,) * (length - len(b)), b_suffix)


def _safe_url(value: object) -> str:
    if not is_safe_url(value):
        raise UpdateError("更新地址无效，请使用 HTTPS 或本机回环 HTTP 地址")
    return value


def resolve_update_endpoint(source: str) -> tuple[str, str]:
    """返回来源类别和请求地址，支持仓库简称、Release API 和自托管清单。"""
    source = source.strip() if isinstance(source, str) else ""
    if re.fullmatch(_REPO, source):
        return "github", f"https://api.github.com/repos/{source}/releases/latest"
    if source.startswith("gitee:") and re.fullmatch(_REPO, source[6:]):
        return "gitee", f"https://gitee.com/api/v5/repos/{source[6:]}/releases/latest"
    url = urlsplit(_safe_url(source))
    hosts = {"api.github.com": ("github", "/repos/"), "gitee.com": ("gitee", "/api/v5/repos/"),
             "api.gitee.com": ("gitee", "/api/v5/repos/")}
    if url.hostname in hosts:
        kind, prefix = hosts[url.hostname]
        path = url.path.rstrip("/")
        if re.fullmatch(rf"{prefix}{_REPO}/releases(?:/.+)?", path):
            if path.endswith("/releases"):
                path += "/latest"
            return kind, url._replace(path=path).geturl()
    return "manifest", source


def _check_stop(stopping: _Stop) -> None:
    if stopping is not None and (stopping() if callable(stopping) else stopping.is_set()):
        raise UpdateError("已取消程序更新")


def _check_hash(digest: str) -> str:
    if not isinstance(digest, str) or not _HASH.fullmatch(digest):
        raise UpdateError("发布方提供的 SHA-256 格式错误")
    return digest.lower()


def _checksum_text(text: str) -> str:
    hashes = {value.lower() for value in _HASH.findall(text)}
    if len(hashes) != 1:
        raise UpdateError("校验文件必须包含唯一有效的 SHA-256")
    return hashes.pop()


def local_update_checksum(zip_path: Path) -> str:
    """两种同名校验文件均缺失才返回空串，供界面决定是否需要额外确认。"""
    expected = ""
    for sidecar in (zip_path.with_name(zip_path.name + ".sha256"), zip_path.with_suffix(".sha256")):
        try:
            with sidecar.open("rb") as file:
                data = file.read(_MAX_CHECKSUM_BYTES + 1)
        except FileNotFoundError:
            if sidecar.is_symlink():
                raise UpdateError("无法读取 SHA-256 校验文件链接")
            continue
        except OSError as exc:
            raise UpdateError(f"无法读取 SHA-256 校验文件。{exc}") from exc
        if len(data) > _MAX_CHECKSUM_BYTES:
            raise UpdateError("SHA-256 校验文件过大")
        try:
            digest = _checksum_text(data.decode("utf-8-sig"))
        except UnicodeDecodeError as exc:
            raise UpdateError("SHA-256 校验文件编码错误") from exc
        if expected and expected != digest:
            raise UpdateError("两个 SHA-256 校验文件的内容不一致")
        expected = digest
    return expected


def _asset_score(name: str, version: str) -> tuple[bool, int] | None:
    if len(name) > 255 or not name.lower().endswith(".zip"):
        return None
    match = _ASSET_VERSION.search(name)
    if match and match[1] != version:
        return None
    name = name.lower()
    if (("win" not in name and "portable" not in name)
            or re.search(r"linux|darwin|macos|arm64|win32|source|源码", name)):
        return None
    # 只有找不到精确版本时，才在无版本号的候选中比较平台与包名。
    score = sum(weight for key, weight in (("win64", 8), ("portable", 4), ("win", 2),
                                           ("hextech", 1)) if key in name)
    return match is not None, score


def _asset_url(asset: dict) -> str:
    return _safe_url(asset.get("browser_download_url") or asset.get("url"))


def _reserved(part: str) -> bool:
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(part)
    return PureWindowsPath(part).is_reserved()  # Python 3.12


def _member_parts(info: zipfile.ZipInfo) -> list[str]:
    """拒绝绝对路径、链接、Windows 设备名、短文件名别名及 NTFS 数据流。"""
    name = info.orig_filename
    parts = name.removesuffix("/").split("/")
    mode = stat.S_IFMT(info.external_attr >> 16)
    if (len(name) > 1024 or len(parts) > 64 or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
            or info.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or re.search(r'[\\~:\x00-\x1f"<>|?*]', name)
            or any(part in ("", ".", "..") or part.endswith((" ", ".")) or _reserved(part)
                   for part in parts)):
        raise UpdateError(f"更新包包含不安全的路径或链接：{name}")
    return parts


def _verify_archive(file, *, stage: Path | None = None, exe_name: str = _PORTABLE_EXE,
                    stopping: _Stop = None) -> None:
    """完整读取每个成员，触发 CRC 校验。解压时只在新建的独立目录写入。"""
    with zipfile.ZipFile(file) as archive:
        members = archive.infolist()
        if (not members or len(members) > 10000
                or sum(m.file_size for m in members) > MAX_UNPACKED_BYTES):
            raise UpdateError("更新包为空或解压体积、文件数量超出限制")
        paths = [_member_parts(m) for m in members]
        names = {"/".join(p).casefold(): m for p, m in zip(paths, members)}
        if len(names) != len(paths):
            raise UpdateError("更新包包含重复路径")
        for name in names:
            parent = name.rpartition("/")[0]
            while parent:
                if parent in names and not names[parent].is_dir():
                    raise UpdateError("更新包内文件与目录路径冲突")
                parent = parent.rpartition("/")[0]
        # 支持直接打包的程序文件，以及带单一顶层目录的绿色包。
        prefix = int(len({p[0] for p in paths}) == 1 and any(len(p) > 1 for p in paths))
        files = {"/".join(p[prefix:]) for m, p in zip(members, paths)
                 if m.file_size and not m.is_dir()}
        if exe_name not in files:
            raise UpdateError(f"更新包缺少主程序 {exe_name}")
        for required in _REQUIRED_FILES:
            if required not in files:
                raise UpdateError(f"绿色版结构不完整，缺少或为空：{required}")
        if not any(re.fullmatch(r"_internal/python3[0-9]+t?\.dll", name) for name in files):
            raise UpdateError("绿色版结构不完整，缺少 Python 运行库")
        for member, parts in zip(members, paths):
            _check_stop(stopping)
            if member.is_dir():
                if member.file_size:
                    raise UpdateError("更新包包含异常目录")
                continue
            path = stage.joinpath(*parts[prefix:]) if stage else None
            if path:
                path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as src, (path.open("xb") if path else nullcontext()) as target:
                while chunk := src.read(256 * 1024):
                    _check_stop(stopping)
                    if target:
                        target.write(chunk)


def _verify_portable_zip(zip_path: Path, *, stage: Path | None = None, exe_name: str = _PORTABLE_EXE,
                         expected_sha256: str = "", stopping: _Stop = None) -> None:
    """安装时再次核验，确保哈希校验和解压操作读取同一个文件句柄。"""
    if zip_path.suffix.lower() != ".zip":
        raise UpdateError("请选择绿色便携版 ZIP 更新包")
    with zip_path.open("rb") as file:
        if os.fstat(file.fileno()).st_size > MAX_DOWNLOAD_BYTES:
            raise UpdateError("更新包超过体积限制")
        # 固定用户确认时的摘要，同时检查此刻仍存在或新放入的同名校验文件。
        digest = local_update_checksum(zip_path)
        if expected_sha256:
            expected = _check_hash(expected_sha256)
            if digest and expected != digest:
                raise UpdateError("SHA-256 校验文件与原摘要不一致")
            digest = expected
        if digest and hashlib.file_digest(file, "sha256").hexdigest() != digest:
            raise UpdateError("更新包 SHA-256 校验失败，请重新获取")
        _verify_archive(file, stage=stage, exe_name=exe_name, stopping=stopping)


def _prepare_dir(path: Path) -> None:
    for parent in (*path.parents, path):
        if parent.is_symlink() or parent.is_junction():
            raise UpdateError("更新目录不能位于链接中")
    path.mkdir(parents=True, exist_ok=True)


def _chunks(response: requests.Response, size: int):
    try:
        yield from response.iter_content(size)
    except OSError as exc:
        raise _NetworkError(f"更新数据传输中断。{exc}") from exc


class AppUpdater:
    def __init__(self, session: requests.Session | None = None, timeout: float = 20):
        self.session = session
        self.timeout = timeout

    def _get(self, url: str) -> requests.Response:
        # 发行平台会跳转至对象存储，逐跳验证，避免 HTTPS 被降级。
        get = self.session.get if self.session is not None else requests.get
        for _ in range(6):
            try:
                response = get(_safe_url(url), stream=True, timeout=self.timeout, allow_redirects=False,
                               headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
            except OSError as exc:
                raise _NetworkError(f"无法连接更新服务器。{exc}") from exc
            if response.status_code == 200:
                return response
            response.close()
            if not response.is_redirect:
                raise _NetworkError(f"请求更新失败，服务器返回 HTTP {response.status_code}")
            new_url = urljoin(url, response.headers["Location"])
            if urlsplit(url).scheme == "https" and urlsplit(new_url).scheme != "https":
                raise UpdateError("拒绝不安全的更新重定向")
            url = new_url
        raise UpdateError("更新地址重定向次数过多")

    def _read_text(self, url: str, limit: int) -> str:
        with self._get(url) as response:
            body = bytearray()
            for chunk in _chunks(response, 16384):
                body.extend(chunk)
                if len(body) > limit:
                    raise UpdateError("发布清单或校验文件过大")
            return body.decode("utf-8-sig")

    def _release_asset(self, doc: dict, notes: str, version: str) -> tuple[str, str, int]:
        assets = doc.get("assets")
        if isinstance(assets, dict):
            assets = assets.get("links")
        if not isinstance(assets, list):
            assets = []
        files = [a for a in assets if isinstance(a, dict) and isinstance(a.get("name"), str)]
        scored = [(score, a) for a in files if (score := _asset_score(a["name"], version)) is not None]
        if not scored:
            raise UpdateError(f"新版缺少适用于 Windows 的 v{version} 便携 ZIP 包")
        best = max(score for score, _ in scored)
        matches = [a for score, a in scored if score == best]
        if len(matches) != 1:
            raise UpdateError(f"存在多个匹配 v{version} 的 Windows 便携 ZIP 包，无法确定更新包")
        asset = matches[0]
        name = asset["name"]
        url = _asset_url(asset)
        by_name = {a["name"]: a for a in files}
        sidecar = by_name.get(name + ".sha256") or by_name.get(name[:-4] + ".sha256")
        # 优先使用 API 对该附件给出的摘要，避免直连附件站点受阻时拿不到校验值。
        if isinstance(asset.get("digest"), str) and asset["digest"].startswith("sha256:"):
            digest = _check_hash(asset["digest"][7:])
        elif sidecar:
            digest = _checksum_text(self._read_text(_asset_url(sidecar), _MAX_CHECKSUM_BYTES))
        else:
            match = _HASH.search(notes)
            digest = match[0] if match else ""
        return url, digest.lower(), asset.get("size", 0)

    def check_for_update(self, source: str, current_version: str = APP_VERSION) -> ReleaseInfo | None:
        kind, url = resolve_update_endpoint(source)
        endpoints = [(kind, url)]
        repo = re.fullmatch(rf"/repos/({_REPO})/releases/latest", urlsplit(url).path)
        if kind == "github" and repo:
            endpoints.extend([
                ("manifest", f"https://cdn.jsdelivr.net/gh/{repo[1]}@main/update-manifest.json"),
                ("manifest", f"https://fastly.jsdelivr.net/gh/{repo[1]}@main/update-manifest.json"),
                ("manifest", f"https://raw.githubusercontent.com/{repo[1]}/main/update-manifest.json"),
            ])
        # 主通道成功时以其为准。备用 CDN 的缓存可能滞后，未发现新版时继续复查。
        checked = False
        for index, (kind, url) in enumerate(endpoints):
            try:
                release = self._check_endpoint(kind, url, current_version)
            except _NetworkError:
                if index == len(endpoints) - 1 and not checked:
                    raise
                continue
            if index == 0 or release:
                return release
            checked = True
        return None

    def _check_endpoint(self, kind: str, url: str, current_version: str) -> ReleaseInfo | None:
        try:
            doc = json.loads(self._read_text(url, 2 * 1024**2))
            if not isinstance(doc, dict):
                raise UpdateError("更新清单必须是 JSON 对象")
            version = doc.get("version" if kind == "manifest" else "tag_name")
            if not parse_version(version):
                raise UpdateError("发布版本号无效")
            if not is_newer_version(version, current_version):
                return None
            version = version.strip().lstrip("vV")
            if kind == "manifest":
                notes = doc.get("notes")
                download_url = _safe_url(doc.get("download_url"))
                digest = _check_hash(doc["sha256"]) if doc.get("sha256") not in ("", None) else ""
                size = doc.get("size_bytes", 0)
            else:
                notes = doc.get("body")
                download_url, digest, size = self._release_asset(doc, str(notes or ""), version)
            if type(size) is int and size > MAX_DOWNLOAD_BYTES:
                raise UpdateError("更新包超过体积限制")
            return ReleaseInfo(
                version, str(doc.get("name") or doc.get("title") or f"v{version}"), str(notes or ""),
                download_url, digest, size if type(size) is int and size > 0 else 0,
                _safe_url(doc["html_url"]) if doc.get("html_url") else "", kind,
                str(doc.get("published_at") or doc.get("created_at") or ""),
            )
        except UpdateError:
            raise
        except _ERRORS as exc:
            raise UpdateError(f"无法读取程序更新信息。{exc}") from exc

    def download_update(self, release: ReleaseInfo, dest_dir: Path = UPDATES_DIR,
                        progress_cb: Callable[[int, int, str], None] | None = None,
                        stopping: _Stop = None) -> Path:
        _check_stop(stopping)
        if not parse_version(release.version):
            raise UpdateError("发布版本号无效")
        if release.size_bytes > MAX_DOWNLOAD_BYTES:
            raise UpdateError("更新包超过体积限制")
        expected = _check_hash(release.sha256) if release.sha256 else ""
        url = _safe_url(release.download_url)
        mirrors = []
        # 只转发有校验值的公开 Release 链接，避免把自定义地址或查询令牌交给第三方。
        if expected and _GITHUB_ASSET.fullmatch(url):
            mirrors = [f"https://gh-proxy.com/{url}", f"https://ghfast.top/{url}"]
        while True:
            _check_stop(stopping)
            try:
                return self._download_once(url, release, expected, dest_dir, progress_cb, stopping)
            except _NetworkError:
                if not mirrors:
                    raise
                url = mirrors.pop(0)

    def _download_once(self, url: str, release: ReleaseInfo, expected: str, dest_dir: Path,
                       progress_cb: Callable[[int, int, str], None] | None, stopping: _Stop) -> Path:
        temporary = None
        try:
            digest = hashlib.sha256()
            done = 0
            with self._get(url) as response:
                length = int(response.headers.get("Content-Length") or 0)
                if not 0 <= length <= MAX_DOWNLOAD_BYTES:
                    raise UpdateError("更新包超过体积限制")
                total = release.size_bytes or length
                _prepare_dir(dest_dir)
                with tempfile.NamedTemporaryFile(dir=dest_dir, suffix=".part", delete=False) as output:
                    temporary = Path(output.name)
                    for chunk in _chunks(response, 256 * 1024):
                        _check_stop(stopping)
                        done += len(chunk)
                        if done > MAX_DOWNLOAD_BYTES:
                            raise UpdateError("更新包超过体积限制")
                        digest.update(chunk)
                        output.write(chunk)
                        if progress_cb:
                            progress_cb(done, total, "正在下载程序更新")
            _check_stop(stopping)
            if not expected:
                raise UpdateError("发布方未提供 SHA-256，无法校验联网更新包")
            if digest.hexdigest() != expected:
                raise UpdateError("更新包 SHA-256 校验失败")
            if total and total != done:
                raise UpdateError("更新包大小与清单不符")
            if progress_cb:
                progress_cb(done, done, "正在校验更新包")
            _verify_archive(temporary, stopping=stopping)
            _check_stop(stopping)
            version = release.version.strip().lstrip("vV")
            return temporary.replace(dest_dir / f"HextechAramHelper-v{version}-win64.zip")
        except UpdateError:
            raise
        except _ERRORS as exc:
            raise UpdateError(f"无法下载或校验更新包。{exc}") from exc
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    @staticmethod
    def verify_local_update_zip(zip_path: Path) -> Path:
        """检查本地便携包的文件结构、CRC 和同目录下的 SHA-256 校验文件。"""
        try:
            _verify_portable_zip(zip_path)
            return zip_path
        except UpdateError:
            raise
        except _ERRORS as exc:
            raise UpdateError(f"无法校验本地更新包。{exc}") from exc

    @staticmethod
    def stage_and_apply_portable_update(zip_path: Path, app_dir: Path, current_pid: int,
                                        exe_name: str = _PORTABLE_EXE, *,
                                        expected_sha256: str = "", stopping: _Stop = None) -> Path:
        """生成独立更新脚本。源码模式仅返回已下载的包。"""
        if not getattr(sys, "frozen", False):
            return zip_path
        if (type(current_pid) is not int or not 0 < current_pid <= 0x7fffffff
                or not re.fullmatch(r"[\w.-]+\.exe", exe_name, re.I)):
            raise UpdateError("主进程编号或程序文件名无效")
        updates = app_dir / "data" / "updates"
        work = None
        try:
            _check_stop(stopping)
            _prepare_dir(updates)
            work = Path(tempfile.mkdtemp(dir=updates, prefix="apply-"))
            stage = work / "stage"
            stage.mkdir()
            _verify_portable_zip(zip_path, stage=stage, exe_name=exe_name,
                                 expected_sha256=expected_sha256, stopping=stopping)
            _check_stop(stopping)
            script = work / "apply_update.ps1"
            # Windows PowerShell 5.1 通过 BOM 识别 UTF-8。路径由脚本自身位置推导。
            script.write_text(f"$oldPid = {current_pid}\n$exe = '{exe_name}'\n" + _APPLY_SCRIPT,
                              encoding="utf-8-sig")
            return script
        except _ERRORS as exc:
            if work:
                shutil.rmtree(work, ignore_errors=True)
            raise UpdateError(f"无法准备程序更新。{exc}") from exc

    @staticmethod
    def launch_updater_script(script_path: Path) -> None:
        if not getattr(sys, "frozen", False) or sys.platform != "win32":
            raise UpdateError("仅 Windows 绿色便携版可执行原地更新")
        ready = script_path.with_name("ready.ok")
        try:
            if ready.is_symlink() or ready.is_junction() or ready.exists():
                raise UpdateError("更新目录已存在就绪标记，请重新准备更新包")
            shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            process = subprocess.Popen(
                [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", script_path.absolute()], cwd=script_path.parent, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
            )
            deadline = time.monotonic() + 2.5
            while True:
                signalled = not ready.is_symlink() and ready.is_file()
                if (code := process.poll()) is not None:
                    raise UpdateError(f"更新脚本提前退出，退出码 {code}")
                if signalled:
                    return
                if time.monotonic() >= deadline:
                    # 不留下可能在用户稍后退出时意外安装的脚本。
                    process.terminate()
                    process.wait(timeout=1)
                    raise UpdateError("等待更新脚本就绪超时")
                time.sleep(.05)
        except (KeyError, OSError, subprocess.SubprocessError) as exc:
            raise UpdateError(f"无法启动更新脚本。{exc}") from exc


verify_local_update_zip = AppUpdater.verify_local_update_zip
stage_and_apply_portable_update = AppUpdater.stage_and_apply_portable_update
launch_updater_script = AppUpdater.launch_updater_script


# 仅在新版 GUI 写入健康标记后提交。回滚用复制恢复旧文件，失败现场留存原备份。
_APPLY_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$app = [IO.Path]::GetFullPath([IO.Path]::Combine($PSScriptRoot, '..\..\..'))
$stage = [IO.Path]::Combine($PSScriptRoot, 'stage')
$backup = [IO.Path]::Combine($PSScriptRoot, 'backup')
$ready = [IO.Path]::Combine($PSScriptRoot, 'ready.ok')
$health = [IO.Path]::Combine($PSScriptRoot, 'health.ok')
$log = [IO.Path]::Combine($PSScriptRoot, 'update.log')
$changes = [Collections.Stack]::new()
$newDirs = [Collections.Stack]::new()
$candidate = $null
$canRestart = $false
$protected = '^(settings\.json|logs|data\\(personal\.db[^\\]*|cache|icons|updates))(\\|$)'

function Write-UpdateLog([string]$message) {
    # 日志介质异常也不能阻止回滚。
    try {
        if ([IO.File]::Exists($log)) { Assert-RegularPath $log }
        $line = [DateTime]::UtcNow.ToString('o') + ' ' + $message + [Environment]::NewLine
        [IO.File]::AppendAllText($log, $line)
    } catch {}
}

function Assert-RegularPath([string]$path) {
    if ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) {
        throw "禁止更新链接路径 $path"
    }
}

function Install-Files([string]$relative) {
    $src = [IO.Path]::Combine($stage, $relative)
    foreach ($file in [IO.Directory]::EnumerateFileSystemEntries($src)) {
        $sub = [IO.Path]::Combine($relative, [IO.Path]::GetFileName($file))
        if ($sub -match $protected) { continue }
        Assert-RegularPath $file
        $dst = [IO.Path]::Combine($app, $sub)
        if ([IO.File]::Exists($dst) -or [IO.Directory]::Exists($dst)) {
            Assert-RegularPath $dst
        }
        if ([IO.Directory]::Exists($file)) {
            if (![IO.Directory]::Exists($dst)) {
                [void][IO.Directory]::CreateDirectory($dst)
                $newDirs.Push($dst)
            }
            Install-Files $sub
        } else {
            $saved = $null
            if ([IO.File]::Exists($dst)) {
                $saved = [IO.Path]::Combine($backup, $sub)
                [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($saved))
                [IO.File]::Move($dst, $saved)
            }
            $changes.Push(@{Dst=$dst; Saved=$saved; Installed=$false})
            [IO.File]::Move($file, $dst)
            $changes.Peek().Installed = $true
        }
    }
}

function Start-Helper([bool]$checkHealth) {
    # 参数在此单独构造，兼容中文、空格、方括号等安装路径。
    $start = [Diagnostics.ProcessStartInfo]::new([IO.Path]::Combine($app, $exe))
    $start.UseShellExecute = $false
    $start.WorkingDirectory = $app
    $start.CreateNoWindow = $true
    if ($checkHealth) { $start.Arguments = '--health-check-file "' + $health + '"' }
    return [Diagnostics.Process]::Start($start)
}

function Wait-Healthy([Diagnostics.Process]$process) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($timer.ElapsedMilliseconds -lt 15000) {
        if ($process.HasExited) { throw "新版启动后退出，退出码 $($process.ExitCode)" }
        if ([IO.File]::Exists($health)) {
            Assert-RegularPath $health
            try {
                if ([IO.File]::ReadAllText($health) -ceq 'OK' -and !$process.HasExited) { return }
            } catch [IO.IOException] {}  # 文件可能正在创建
        }
        Start-Sleep -Milliseconds 100
    }
    throw '新版启动健康检查超时（15 秒）'
}

function Restore-Files {
    $failed = $false
    while ($changes.Count) {
        $change = $changes.Pop()
        try {
            if ($change.Installed) { [IO.File]::Delete($change.Dst) }
            if ($change.Saved) { [IO.File]::Copy($change.Saved, $change.Dst) }
        } catch {
            $failed = $true
            Write-UpdateLog "恢复失败 $($change.Dst) $_"
        }
    }
    while ($newDirs.Count) {
        # 保留新版运行时产生的用户文件，仅移除本次安装创建的空目录。
        try { [IO.Directory]::Delete($newDirs.Pop(), $false) } catch [IO.IOException] {}
    }
    if ($failed) { throw "部分文件恢复失败，备份位于 $backup" }
}

foreach ($path in @($app, [IO.Path]::Combine($app, 'data'),
                     [IO.Path]::Combine($app, 'data\updates'), $PSScriptRoot, $stage)) {
    Assert-RegularPath $path
}
if ([IO.Directory]::Exists($backup) -or [IO.File]::Exists($health)) {
    Write-UpdateLog '更新目录已使用，拒绝复用上次的备份或健康标记'
    throw '更新目录已使用，拒绝复用上次的备份或健康标记'
}
try {
    $stagedExe = [IO.Path]::Combine($stage, $exe)
    if (![IO.File]::Exists($stagedExe)) { throw '更新文件缺失' }
    Assert-RegularPath $stagedExe
    Write-UpdateLog "等待原进程退出 $oldPid"
    $old = Get-Process -Id $oldPid -ErrorAction SilentlyContinue
    [IO.File]::Open($ready, [IO.FileMode]::CreateNew).Dispose()
    if ($old -and !$old.WaitForExit(20000)) { throw '程序未能在 20 秒内退出' }
    $canRestart = $true
    Write-UpdateLog "备份并安装 $backup"
    Install-Files ''
    Write-UpdateLog '启动新版'
    $candidate = Start-Helper $true
    Write-UpdateLog "等待健康标记 $($candidate.Id)"
    Wait-Healthy $candidate
    Write-UpdateLog '健康检查通过，提交更新'
} catch {
    $failure = $_
    Write-UpdateLog "更新失败 $failure"
    try {
        $errorFile = [IO.Path]::Combine($PSScriptRoot, 'error.txt')
        if (![IO.File]::Exists($errorFile)) { [IO.File]::WriteAllText($errorFile, ($failure | Out-String)) }
    } catch {}
    if ($canRestart) {
        try {
            if ($candidate -and !$candidate.HasExited) {
                try { $candidate.Kill() } catch { if (!$candidate.HasExited) { throw } }
                if (!$candidate.WaitForExit(5000)) { throw '新版进程未退出，保留备份' }
            }
            Write-UpdateLog '开始回滚'
            Restore-Files
            Write-UpdateLog '回滚完成，重启旧版'
            $previous = Start-Helper $false
            Write-UpdateLog "已重启旧版 $($previous.Id)"
        } catch {
            Write-UpdateLog "回滚或重启异常，保留备份 $backup $_"
            throw
        }
    }
    throw $failure
} finally {
    try { [IO.Directory]::Delete($stage, $true) } catch { Write-UpdateLog "清理暂存目录失败 $_" }
}
try {
    if ([IO.Directory]::Exists($backup)) { [IO.Directory]::Delete($backup, $true) }
    [IO.File]::Delete($health)
    Write-UpdateLog '更新完成'
} catch { Write-UpdateLog "更新已提交，清理异常 $_" }
"""
