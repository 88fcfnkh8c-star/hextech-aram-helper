"""多源同步与本地 JSON 数据包。AramHex 统计来自 github.com/czgreat/aramhex-data
（CC BY-NC 4.0，非商用）。统计文件保留原始字节，以便离线复核清单。
"""

import json
import re
from collections.abc import Callable
from datetime import datetime
from functools import partial
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event

import requests

from ..config import (
    ARAMHEX_BASE_URL, ARAMHEX_LICENSE, ARAMHEX_LICENSE_URL, ARAMHEX_SOURCE,
    CACHE_DIR, USER_AGENT, DataMirror, normalize_data_url, validate_export_path,
)
from .loader import PreparedSnapshot, prepare_snapshot
from .snapshot import (
    ALL_FILES, ARAMHEX_FILES, MANIFEST, STATIC_FILES, SnapshotError, check_hash, decode_files,
    publish, read_cache, snapshot_dir,
)

MIRRORS = {
    "github": ARAMHEX_BASE_URL,
    "jsdelivr": "https://cdn.jsdelivr.net/gh/czgreat/aramhex-data@main",
    "fastly": "https://fastly.jsdelivr.net/gh/czgreat/aramhex-data@main",
}
DDRAGON = "https://ddragon.leagueoflegends.com"
CDRAGON = "https://raw.communitydragon.org/latest"
CHERRY_URL = f"{CDRAGON}/plugins/rcp-be-lol-game-data/global/zh_cn/v1/cherry-augments.json"
ARENA_URL = f"{CDRAGON}/cdragon/arena/zh_cn.json"
PACKAGE_FORMAT = "hextech_aram/1"
ProgressCallback = Callable[[int, int, str], None]
_DATA_ERRORS = (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError,
                OverflowError, RecursionError)


class SyncError(RuntimeError):
    """同步或数据包校验失败，调用方可继续使用原有数据。"""


class SyncResult(Path):
    """兼容原来返回的缓存路径，附带本次已提交的快照摘要。"""

    def __init__(self, path: Path, *, patch: str, seq: int | None, source_used: str,
                 synced_at: str, all_cached: bool):
        super().__init__(path)
        self.patch = patch
        self.seq = seq
        self.source_used = source_used
        self.synced_at = synced_at
        self.all_cached = all_cached

    def with_segments(self, *segments) -> Path:
        # 父、子路径仅代表磁盘位置，不继承快照摘要。
        return Path(*segments)


def _mirrors(mirror: DataMirror, custom: str) -> dict[str, str]:
    if mirror == "auto":
        return MIRRORS
    if mirror == "custom":
        base = normalize_data_url(custom)
        if not base:
            raise SyncError("自定义数据源须为 HTTPS 或本机 HTTP 目录地址，不含查询参数和片段")
        return {"custom": base, **MIRRORS}
    if mirror not in MIRRORS:
        raise SyncError("未知的数据下载源，请重新选择")
    return {mirror: MIRRORS[mirror]}


def _decode_manifest(raw: bytes) -> dict:
    # 代理偶尔以 HTTP 200 返回 HTML 错误页，也应尝试其他源。
    manifest = json.loads(raw)
    if not isinstance(manifest, dict) or not {"patch", "mode", "path", "files"} <= manifest.keys():
        raise SnapshotError("服务器未返回有效的统计清单")
    return manifest


def _verified_bytes(name: str, digest: str, raw: bytes) -> bytes:
    check_hash(name, raw, digest)
    return raw


class SyncService:
    def __init__(self, cache_dir: Path = CACHE_DIR, session: requests.Session | None = None,
                 timeout: float = 8, *, stopping: Event | None = None, mirror: DataMirror = "auto",
                 custom_data_base_url: str = ""):
        self.cache_dir = Path(cache_dir)
        self.session = session if session is not None else requests.Session()
        self.timeout = timeout
        self.stopping = stopping
        self.mirror = mirror
        self.custom_data_base_url = custom_data_base_url
        self.last_snapshot: PreparedSnapshot | None = None

    def _check_stop(self):
        if self.stopping is not None and self.stopping.is_set():
            raise InterruptedError("已取消同步")

    def _get(self, url: str) -> bytes:
        self._check_stop()
        # 镜像必须直接返回文件，禁止重定向到未配置的地址或降级为 HTTP。
        options = {"allow_redirects": False} if isinstance(self.session, requests.Session) else {}
        limit = (1 if url.endswith("/latest.json") else 32) * 1024 * 1024
        with self.session.get(url, headers={"User-Agent": USER_AGENT}, timeout=self.timeout,
                              stream=True, **options) as response:
            if response.status_code != 200:
                raise requests.HTTPError(f"HTTP {response.status_code}", response=response)
            body = bytearray()
            for chunk in response.iter_content(16 * 1024):
                self._check_stop()
                if len(body) + len(chunk) > limit:
                    raise SnapshotError("文件超过允许大小")
                body.extend(chunk)
            if "X-Checksum-Sha256" in response.headers:
                check_hash(url.rsplit("/", 1)[-1], body, response.headers["X-Checksum-Sha256"])
            return bytes(body)

    def _fetch[T](self, sources: dict[str, str], relative: str, validate: Callable[[bytes], T],
                  seq: int | None = None) -> tuple[T, str]:
        """清单与每个统计文件分别回退。固定清单后所有源沿用同一份哈希。"""
        errors = []
        for source, base in sources.items():
            try:
                if seq is not None and source in ("jsdelivr", "fastly"):
                    pinned = base.removesuffix("@main") + f"@data-v{seq}"
                    try:
                        raw = self._get(f"{pinned}/{relative}")
                    except requests.HTTPError as exc:
                        if exc.response is None or exc.response.status_code != 404:
                            raise
                        raw = self._get(f"{base}/{relative}")
                else:
                    raw = self._get(f"{base}/{relative}")
                return validate(raw), source
            except InterruptedError:
                raise
            except (OSError, ValueError, KeyError) as exc:
                errors.append(f"{source}（{exc}）")
        raise SnapshotError(f"无法获取 {relative}，" + "、".join(errors))

    def _cached_static(self, root: Path, manifest: dict) -> dict[str, bytes] | None:
        """只有整份快照一致且静态文件逐一通过校验，才省略第三方网络访问。"""
        try:
            old = json.loads((self.cache_dir / MANIFEST).read_bytes())
            if any(old.get(key) != manifest.get(key) for key in ("patch", "seq", "files")):
                return None
            hashes = manifest.get("static_sha256", old["static_sha256"])
            cached = {}
            for name in STATIC_FILES:
                cached[name] = (root / name).read_bytes()
                check_hash(name, cached[name], hashes[name])
            return cached
        except _DATA_ERRORS:
            return None

    def _download_static(self, report: Callable[[str], None]) -> dict[str, bytes]:
        version = json.loads(self._get(f"{DDRAGON}/api/versions.json"))[0]
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            raise SnapshotError("Data Dragon 版本格式错误")
        files = {"static/version.json": json.dumps(version).encode()}
        report(f"Data Dragon {version}")
        for name in ("champion.json", "summoner.json"):
            files[f"static/{name}"] = self._get(f"{DDRAGON}/cdn/{version}/data/zh_CN/{name}")
            report(f"已获取 {name}")
        files["static/cherry-augments.json"] = self._get(CHERRY_URL)
        report("已获取海克斯图标及标签")
        files["static/arena.json"] = self._get(ARENA_URL)
        report("已获取中文效果描述")
        return files

    def sync(self, progress_cb: ProgressCallback | None = None, *, mirror: DataMirror | None = None,
             custom_data_base_url: str | None = None) -> SyncResult:
        """下载最新常规模式。进度依次为清单、18 份统计、5 份静态资料和提交。"""
        step = 0

        def report(message: str) -> None:
            nonlocal step
            step += 1
            if progress_cb:
                progress_cb(step, len(ALL_FILES) + 2, message)

        try:
            sources = _mirrors(self.mirror if mirror is None else mirror,
                               self.custom_data_base_url if custom_data_base_url is None
                               else custom_data_base_url)
            manifest, source = self._fetch(sources, "latest.json", _decode_manifest)
            used = [source]
            root = snapshot_dir(self.cache_dir, manifest)
            seq = manifest.get("seq")
            if type(seq) is not int or seq < 0:
                seq = None
            report(f"已读取常规模式 {manifest['patch']} 清单")
            files, all_cached = {}, True
            for name in ARAMHEX_FILES:
                self._check_stop()
                expected = manifest["files"][name]["sha256"].lower()
                cached = root / name
                raw = cached.read_bytes() if cached.is_file() else None
                if raw is not None and sha256(raw).hexdigest() == expected:
                    report(f"缓存命中 {name}")
                else:
                    raw, source = self._fetch(sources, f"{manifest['path']}/{name}",
                                              partial(_verified_bytes, name, expected), seq)
                    if source not in used:
                        used.append(source)
                    all_cached = False
                    report(f"已下载并校验 {name}")
                files[name] = raw

            static = self._cached_static(root, manifest) if all_cached else None
            if static is None:
                static = self._download_static(report)
                all_cached = False
            else:
                for name in STATIC_FILES:
                    report(f"缓存命中 {name}")
            files.update(static)
            # 若发布者提供静态文件摘要，保留并交由 decode_files 强制核验。
            if "static_sha256" not in manifest:
                manifest["static_sha256"] = {n: sha256(raw).hexdigest() for n, raw in static.items()}
            result = self._install(manifest, files)
        except _DATA_ERRORS as exc:
            raise SyncError(f"同步失败，保留原有缓存。{exc}") from exc
        report("同步完成")
        return SyncResult(result, patch=manifest["patch"], seq=seq, source_used=",".join(used),
                          synced_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                          all_cached=all_cached)

    def _install(self, manifest: dict, files: dict[str, bytes]) -> Path:
        snapshot_dir(self.cache_dir, manifest)
        prepared = prepare_snapshot(decode_files(files, manifest))
        self._check_stop()
        root = publish(self.cache_dir, manifest, files)
        self.last_snapshot = prepared
        return root

    def export_bundle(self, path: Path) -> Path:
        """将已校验的原始 UTF-8 文本打包，保留换行与空白，便于逐字节复核。"""
        path = Path(path)
        try:
            parent = self.cache_dir.resolve().parent
            validate_export_path(path, parent.parent if parent.name.casefold() == "data" else parent)
            if path.resolve().is_relative_to((self.cache_dir / "aramhex").resolve()):
                raise SnapshotError("请将数据包导出到缓存目录之外")
            manifest, files = read_cache(self.cache_dir)
            prepare_snapshot(decode_files(files, manifest))
            package = {
                "format": PACKAGE_FORMAT,
                "source": ARAMHEX_SOURCE, "license": ARAMHEX_LICENSE,
                "license_url": ARAMHEX_LICENSE_URL,
                "manifest": manifest,
                "files": {name: raw.decode("utf-8") for name, raw in files.items()},
            }
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False)
            try:
                with temp:
                    json.dump(package, temp, ensure_ascii=False, separators=(",", ":"))
                Path(temp.name).replace(path)
            finally:
                Path(temp.name).unlink(missing_ok=True)
            return path
        except _DATA_ERRORS as exc:
            raise SyncError(f"无法导出数据包。{exc}") from exc

    def import_bundle(self, path: Path) -> Path:
        """完全本地导入，不解压任意路径，也不信任数据包提供的文件名。"""
        try:
            package = json.loads(Path(path).read_text(encoding="utf-8-sig"))
            if package["format"] != PACKAGE_FORMAT or set(package["files"]) != set(ALL_FILES):
                raise SnapshotError("数据包版本或文件列表不符")
            files = {n: package["files"][n].encode("utf-8") for n in ALL_FILES}
            return self._install(package["manifest"], files)
        except _DATA_ERRORS as exc:
            raise SyncError(f"导入失败，保留原有缓存。{exc}") from exc
