"""查找本机客户端的连接参数，只读查询游戏流程与选人、结算数据。"""

import ctypes
import json
import os
import re
import subprocess
from collections.abc import Iterator
from ctypes import wintypes
from functools import cache
from pathlib import Path
from stat import S_ISREG
from time import monotonic

import requests

try:
    import winreg
except ImportError:
    winreg = None

from ..models import BenchChampionInfo, ChampSelectState
from ._local import get_json, integer, local_session, rows, seconds

_Credentials = tuple[int, str]
_PHASE = "/lol-gameflow/v1/gameflow-phase"
_CLIENT_NAMES = {"leagueclient.exe", "leagueclientux.exe"}
_TH32CS_SNAPPROCESS = 0x2
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_DRIVE_FIXED = 3


class _ProcessEntry32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * wintypes.MAX_PATH),
    ]


@cache
def _kernel32():
    if os.name != "nt":
        return None
    try:
        api = ctypes.WinDLL("kernel32")
        # 快照和进程句柄在 64 位系统上不能用 ctypes 默认的 int 接收。
        api.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        for function in (api.Process32FirstW, api.Process32NextW):
            function.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry32W)]
            function.restype = wintypes.BOOL
        api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        api.OpenProcess.restype = wintypes.HANDLE
        api.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, wintypes.LPDWORD,
        ]
        api.QueryFullProcessImageNameW.restype = wintypes.BOOL
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        api.CloseHandle.restype = wintypes.BOOL
        api.GetLogicalDrives.argtypes = []
        api.GetLogicalDrives.restype = wintypes.DWORD
        api.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
        api.GetDriveTypeW.restype = wintypes.UINT
        return api
    except (OSError, AttributeError):
        return None


def _process_image(api, pid: int) -> Path | None:
    """仅以查询权限读取映像，成功、退出、权限变化时都及时释放句柄。"""
    try:
        handle = api.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            path = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(path))
            if api.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                exe = Path(path.value)
                if exe.is_absolute():
                    return exe
        finally:
            api.CloseHandle(handle)
    except OSError:
        pass
    return None


def find_lcu_process_dirs(kernel32=None) -> Iterator[Path]:
    """只请求查询映像路径的最小权限，个别进程查询失败不影响其余项。"""
    api = _kernel32() if kernel32 is None else kernel32
    if api is None:
        return
    directories = {}
    try:
        snapshot = api.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snapshot or snapshot == wintypes.HANDLE(-1).value:
            return
        try:
            entry = _ProcessEntry32W()
            entry.dwSize = ctypes.sizeof(entry)
            more = api.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                if entry.szExeFile.casefold() in _CLIENT_NAMES:
                    # 进程可能退出或 PID 被重用，读取完整映像后再次核对文件名。
                    image = _process_image(api, entry.th32ProcessID)
                    if image and image.name.casefold() in _CLIENT_NAMES:
                        directories[image.parent] = None
                more = api.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            api.CloseHandle(snapshot)
    except OSError:
        pass
    # 在开始读取 lockfile、发出 HTTP 请求之前关闭所有句柄。
    yield from directories


def _registry_lockfiles() -> Iterator[Path]:
    if winreg is None:
        return
    for hive, key in (
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\LOL"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Tencent\LOL"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Tencent\LOL"),
    ):
        try:
            with winreg.OpenKey(hive, key) as handle:
                value, _ = winreg.QueryValueEx(handle, "InstallPath")
            if isinstance(value, str):
                root = Path(os.path.expandvars(value.strip().strip('"')))
                if root.is_absolute() and root.drive.endswith(":"):
                    yield root / "LeagueClient/lockfile"
                    yield root / "lockfile"
        except (OSError, ValueError):
            continue


def _manifest_lockfiles() -> Iterator[Path]:
    # 安装清单可定位非默认盘和自定义安装目录。仅考虑本机盘符。
    manifest = Path(os.getenv("PROGRAMDATA", r"C:\ProgramData")) / "Riot Games/RiotClientInstalls.json"
    try:
        installs = json.loads(manifest.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        installs = {}
    paths = installs.get("associated_client") if isinstance(installs, dict) else None
    if isinstance(paths, dict):
        for entry in paths:
            path = Path(entry)
            if path.is_absolute() and path.drive.endswith(":") and path.name.casefold() in _CLIENT_NAMES:
                yield path.with_name("lockfile")


def _fixed_drives(kernel32=None) -> Iterator[Path]:
    api = _kernel32() if kernel32 is None else kernel32
    if api is None:
        return
    try:
        mask = api.GetLogicalDrives()
    except OSError:
        return
    for index in range(26):
        if mask & (1 << index):
            root = f"{chr(ord('A') + index)}:\\"
            try:
                if api.GetDriveTypeW(root) == _DRIVE_FIXED:
                    yield Path(root)
            except OSError:
                continue


def _installation_lockfiles() -> Iterator[Path]:
    for directory in find_lcu_process_dirs():
        yield directory / "lockfile"
    yield from _registry_lockfiles()
    yield from _manifest_lockfiles()
    for root in _fixed_drives():
        yield root / "Riot Games/League of Legends/lockfile"
        yield root / "WeGameApps/英雄联盟/LeagueClient/lockfile"
        yield root / "腾讯游戏/英雄联盟/LeagueClient/lockfile"
        yield root / "英雄联盟/LeagueClient/lockfile"


def _lockfiles() -> Iterator[Path]:
    # 保持发现优先级，命中后无需继续访问注册表、磁盘或启动 PowerShell。
    seen = set()
    for path in _installation_lockfiles():
        if path not in seen:
            seen.add(path)
            yield path


def summoner_name(data: dict | None) -> str:
    if isinstance(data, dict):
        for key in ("displayName", "gameName"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _credentials(port: str, token: str) -> _Credentials | None:
    number = integer(port)
    if 0 < number <= 65535 and token and token.isascii() and token.isprintable():
        return number, token
    return None


def _read_lockfile(path: Path) -> _Credentials | None:
    try:
        process, _, port, token, protocol = path.read_text(encoding="utf-8-sig").strip().split(":")
    except (OSError, ValueError):
        return None
    if process in ("LeagueClient", "LeagueClientUx") and protocol == "https":
        return _credentials(port, token)
    return None


def _process_credentials() -> list[_Credentials]:
    if os.name != "nt":
        return []
    command = (
        "Get-CimInstance -ClassName Win32_Process -Filter \"Name='LeagueClientUx.exe'\" "
        "| Select-Object -ExpandProperty CommandLine"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            timeout=3, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in result.stdout.decode("ascii", errors="replace").splitlines():
        port = re.search(r'(?<![\w-])--app-port="?(\d+)(?=["\s]|$)', line)
        token = re.search(r'(?<![\w-])--remoting-auth-token="?([^\s"]+)', line)
        if port and token and (candidate := _credentials(port[1], token[1])):
            found.append(candidate)
    return found


def _champ_select(data: dict) -> ChampSelectState:
    local_cell = integer(data.get("localPlayerCellId"), -1)
    hero_id = None
    allies = []
    for slot in rows(data.get("myTeam")):
        champion = integer(slot.get("championId"))
        if champion <= 0:
            continue
        if integer(slot.get("cellId"), -2) == local_cell:
            hero_id = champion
        else:
            allies.append(champion)

    bench = []
    entries = data.get("benchChampions") or data.get("benchChampionIds")
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            entry = {"championId": entry}
        champion = integer(entry.get("championId"))
        if champion > 0:
            available = entry.get("available", entry.get("isAvailable", True))
            bench.append(BenchChampionInfo(champion, bool(available and data.get("benchEnabled", True))))
    timer = data.get("timer")
    remaining = timer.get("adjustedTimeLeftInPhase") if isinstance(timer, dict) else None
    return ChampSelectState(
        hero_id=hero_id, ally_hero_ids=tuple(allies), bench=tuple(bench),
        rerolls=max(0, integer(data.get("rerollsRemaining"))),
        remaining_seconds=seconds(remaining) / 1000,
    )


class LcuClient:
    def __init__(self, lockfile: Path | str | None = None, session: requests.Session | None = None,
                 *, timeout: float = 0.8):
        self.lockfile = Path(lockfile) if lockfile is not None else None
        self.session = session or local_session()
        self.timeout = timeout
        self._current: _Credentials | None = None
        self.credential_generation = 0
        self.auth_source = ""
        self._rejected: dict[_Credentials, float] = {}
        self._phase_failures = 0
        self._phase_error = ""
        self._processes: list[_Credentials] = []
        self._next_scan = 0.0

    def _lockfile_paths(self) -> Iterator[Path]:
        if self.lockfile:
            yield self.lockfile
        else:
            yield from _lockfiles()

    def _set_current(self, candidate: _Credentials | None, source: str = "") -> None:
        if candidate != self._current:
            self.credential_generation += 1
        self._current = candidate
        self.auth_source = source

    def _candidates(self, paths: list[Path] | None = None) -> Iterator[tuple[_Credentials, str]]:
        if self._current:
            yield self._current, self.auth_source
        for path in self._lockfile_paths() if paths is None else paths:
            if candidate := _read_lockfile(path):
                yield candidate, str(path)
        # 客户端未运行时限制启动 PowerShell 的频率。
        if monotonic() >= self._next_scan:
            self._processes = _process_credentials() or []
            self._next_scan = monotonic() + 5
        for candidate in self._processes:
            yield candidate, "进程命令行"

    def _get(self, path: str, *, diagnostic_paths: list[Path] | None = None) -> object:
        if path == _PHASE:
            self._phase_error = ""
        now = monotonic()
        self._rejected = {c: until for c, until in self._rejected.items() if until > now}
        seen = set(self._rejected)
        for candidate, source in self._candidates(diagnostic_paths):
            if candidate in seen:
                continue
            seen.add(candidate)
            port, token = candidate
            status, result = get_json(self.session, port, path, self.timeout, ("riot", token))
            if status in (0, 401, 403):
                # 短暂断线只跳过本轮；明确鉴权失败的旧口令在后续几轮也不再重试。
                if status:
                    self._rejected[candidate] = monotonic() + 5
                if path == _PHASE:
                    self._phase_error = f"LCU 鉴权失败（HTTP {status}）" if status else "LCU 接口未响应"
                self._set_current(None)
                continue
            # 选人、结算等资源可能暂未出现，只有阶段接口持续异常才重新发现。
            if path == _PHASE:
                if not isinstance(result, str) or not result.strip():
                    self._phase_error = (f"LCU 阶段接口不可用（HTTP {status}）" if status != 200
                                         else "LCU 暂未返回有效阶段")
                    # 诊断只有一次探测机会，不能因旧安装返回 404 / 503 错过其他候选。
                    if diagnostic_paths is not None:
                        self._set_current(None)
                        continue
                    self._phase_failures += 1
                    if self._phase_failures < 2:
                        return None
                    self._rejected[candidate] = monotonic() + 5
                    self._set_current(None)
                    continue
                self._phase_failures = 0
                self._phase_error = ""
                self._set_current(candidate, source)
                return result.strip()
            if status == 200:
                self._set_current(candidate, source)
            return result
        return None

    def diagnose(self) -> dict:
        """仅返回可展示的诊断信息，不包含口令、命令行或原始异常。"""
        paths = []
        empty = []
        for path in self._lockfile_paths():
            try:
                info = path.stat()
                if S_ISREG(info.st_mode):
                    paths.append(path)
                    if info.st_size == 0:
                        empty.append(str(path))
            except (ValueError, OSError):
                continue
        phase = self._get(_PHASE, diagnostic_paths=paths)
        source = self.auth_source if phase else ""
        error = ""
        if phase is None:
            error = self._phase_error
            if paths and len(empty) == len(paths):
                error = "lockfile 为空，等待客户端写入连接信息" + (f" · {error}" if error else "")
            if not error and self._rejected:
                error = "LCU 连接参数暂不可用，稍后重试"
            if not error:
                error = "lockfile 无效或暂不可读" if paths else "未发现 lockfile 或可用的客户端进程参数"
        return {
            "lockfiles": [str(p) for p in paths], "connected": phase is not None, "phase": phase,
            "auth_source": source, "empty_lockfiles": empty,
            "summoner_name": summoner_name(self.get_current_summoner()) if phase else "",
            "error": error,
        }

    def is_connected(self) -> bool:
        return self.get_gameflow_phase() is not None

    def get_gameflow_phase(self) -> str | None:
        value = self._get(_PHASE)
        return value if isinstance(value, str) else None

    def get_champ_select_session(self) -> ChampSelectState | None:
        data = self._get("/lol-champ-select/v1/session")
        return _champ_select(data) if isinstance(data, dict) and data else None

    def get_current_summoner(self) -> dict | None:
        data = self._get("/lol-summoner/v1/current-summoner")
        return data if isinstance(data, dict) else None

    def get_eog_stats(self) -> dict | None:
        data = self._get("/lol-end-of-game/v1/eog-stats-block")
        return data if isinstance(data, dict) else None
