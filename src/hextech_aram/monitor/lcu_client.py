"""查找本机客户端的连接参数，只读查询游戏流程与选人、结算数据。"""

import json
import os
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from time import monotonic

import requests

from ..models import BenchChampionInfo, ChampSelectState
from ._local import get_json, integer, local_session, rows, seconds

_Credentials = tuple[int, str]
_PHASE = "/lol-gameflow/v1/gameflow-phase"


def _lockfiles():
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
            if path.drive.endswith(":") and path.name.lower() == "leagueclient.exe":
                yield path.with_name("lockfile")
    for drive in "CDEF":
        root = Path(f"{drive}:/")
        yield root / "Riot Games/League of Legends/lockfile"
        yield root / "WeGameApps/英雄联盟/LeagueClient/lockfile"
        yield root / "英雄联盟/LeagueClient/lockfile"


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
        self._rejected: dict[_Credentials, float] = {}
        self._phase_failures = 0
        self._processes: list[_Credentials] = []
        self._next_scan = 0.0

    def _candidates(self) -> Iterator[_Credentials]:
        if self._current:
            yield self._current
        paths = (self.lockfile,) if self.lockfile else _lockfiles()
        for path in paths:
            if candidate := _read_lockfile(path):
                yield candidate
        # 客户端未运行时限制启动 PowerShell 的频率。
        if monotonic() >= self._next_scan:
            self._processes = _process_credentials() or []
            self._next_scan = monotonic() + 5
        yield from self._processes

    def _get(self, path: str) -> object:
        now = monotonic()
        self._rejected = {c: until for c, until in self._rejected.items() if until > now}
        seen = set(self._rejected)
        for candidate in self._candidates():
            if candidate in seen:
                continue
            seen.add(candidate)
            port, token = candidate
            status, result = get_json(self.session, port, path, self.timeout, ("riot", token))
            if status in (0, 401, 403):
                # 短暂断线只跳过本轮；明确鉴权失败的旧口令在后续几轮也不再重试。
                if status:
                    self._rejected[candidate] = monotonic() + 5
                self._current = None
                continue
            self._current = candidate
            # 选人、结算等资源可能暂未出现，只有阶段接口持续异常才重新发现。
            if path == _PHASE:
                if not isinstance(result, str) or not result.strip():
                    self._phase_failures += 1
                    if self._phase_failures < 2:
                        return None
                    self._rejected[candidate] = monotonic() + 5
                    self._current = None
                    continue
                self._phase_failures = 0
            return result
        return None

    def is_connected(self) -> bool:
        return self.get_gameflow_phase() is not None

    def get_gameflow_phase(self) -> str | None:
        value = self._get(_PHASE)
        return value if isinstance(value, str) and value else None

    def get_champ_select_session(self) -> ChampSelectState | None:
        data = self._get("/lol-champ-select/v1/session")
        return _champ_select(data) if isinstance(data, dict) and data else None

    def get_current_summoner(self) -> dict | None:
        data = self._get("/lol-summoner/v1/current-summoner")
        return data if isinstance(data, dict) else None

    def get_eog_stats(self) -> dict | None:
        data = self._get("/lol-end-of-game/v1/eog-stats-block")
        return data if isinstance(data, dict) else None
