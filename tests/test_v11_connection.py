"""v1.1 只读发现、接口诊断及启动过渡期回归。"""

import ctypes
import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hextech_aram.models import LiveMatchState, LivePlayerState
from hextech_aram.monitor import LcuClient, LiveClientMonitor, MatchOrchestrator
from hextech_aram.monitor import lcu_client, live_client, window_tracker
from hextech_aram.monitor.window_tracker import WindowRect

WINDOW = 123, WindowRect(-1920, 0, 1920, 1080), False


def test_process_discovery_queries_only_lcu_with_limited_rights(tmp_path, monkeypatch):
    folder = tmp_path / "自定义安装目录"
    folder.mkdir()
    (folder / "lockfile").write_text("LeagueClient:4:5101:private:https", encoding="utf-8")
    snapshot = 0x123456789
    names = iter(enumerate([
        "other.exe", "LeagueClient.exe", "LeagueClientUx.exe", "LEAGUECLIENTUX.EXE", "LeagueClient.exe",
    ], 1))
    opened, closed = [], []

    def next_process(handle, pointer):
        assert handle == snapshot
        entry = ctypes.cast(pointer, ctypes.POINTER(lcu_client._ProcessEntry32W)).contents
        assert entry.dwSize == ctypes.sizeof(entry)
        row = next(names, None)
        if row:
            entry.th32ProcessID, entry.szExeFile = row
        return bool(row)

    def open_process(rights, inherit, pid):
        assert rights == 0x1000 and not inherit
        opened.append(pid)
        return None if pid == 2 else pid + 100

    def query(handle, flags, target, size):
        assert flags == 0
        if handle == 103:
            raise PermissionError()
        target.value = str(folder / ("LeagueClientUx.exe" if handle == 104 else "LeagueClient.exe"))
        return True

    api = SimpleNamespace(
        CreateToolhelp32Snapshot=Mock(return_value=snapshot), Process32FirstW=next_process,
        Process32NextW=next_process, OpenProcess=open_process, QueryFullProcessImageNameW=query,
        CloseHandle=closed.append,
    )
    monkeypatch.setattr(lcu_client, "_kernel32", lambda: api)
    monkeypatch.setattr(lcu_client, "_registry_lockfiles", lambda: pytest.fail("意外扫描注册表"))
    monkeypatch.setattr(lcu_client, "_process_credentials", lambda: pytest.fail("意外运行 CIM"))

    def get_json(session, port, path, timeout, auth):
        assert closed == [103, 104, 105, snapshot]
        assert port == 5101 and auth == ("riot", "private")
        return 200, "Lobby"

    monkeypatch.setattr(lcu_client, "get_json", get_json)
    assert LcuClient().get_gameflow_phase() == "Lobby"
    api.CreateToolhelp32Snapshot.assert_called_once_with(2, 0)
    assert opened == [2, 3, 4, 5]


@pytest.mark.parametrize("stale_status", [401, 404, 503])
def test_ordered_registry_manifest_fixed_drives_and_diagnostics(tmp_path, monkeypatch, stale_status):
    first = tmp_path / "国服"
    second = tmp_path / "另一个目录"
    riot = tmp_path / "国际服"
    entries = {
        ("HKCU", r"Software\Tencent\LOL"): first,
        ("HKLM", r"SOFTWARE\WOW6432Node\Tencent\LOL"): first,
        ("HKLM", r"SOFTWARE\Tencent\LOL"): second,
    }

    def query_value(handle, field):
        assert field == "InstallPath"
        return str(entries[handle]), 1

    registry = SimpleNamespace(
        HKEY_CURRENT_USER="HKCU", HKEY_LOCAL_MACHINE="HKLM",
        OpenKey=lambda hive, key: nullcontext((hive, key)), QueryValueEx=query_value,
    )
    monkeypatch.setattr(lcu_client, "winreg", registry)
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path))
    manifest = tmp_path / "Riot Games/RiotClientInstalls.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"associated_client": {
        str(second / "LeagueClient.exe"): "", str(riot / "LeagueClient.exe"): "",
        r"\\server\share\LeagueClient.exe": "", str(riot / "Other.exe"): "",
    }}), encoding="utf-8-sig")
    monkeypatch.setattr(lcu_client, "find_lcu_process_dirs", lambda: [first / "LeagueClient"])
    drives = SimpleNamespace(
        GetLogicalDrives=lambda: (1 << 0) | (1 << 5) | (1 << 25),
        GetDriveTypeW=lambda name: {"A:\\": 2, "F:\\": 4, "Z:\\": 3}[name],
    )
    monkeypatch.setattr(lcu_client, "_kernel32", lambda: drives)
    paths = list(lcu_client._lockfiles())
    assert paths[:5] == [
        first / "LeagueClient/lockfile", first / "lockfile",
        second / "LeagueClient/lockfile", second / "lockfile", riot / "lockfile",
    ]
    assert all(path.drive == "Z:" for path in paths[5:])
    assert Path("Z:/腾讯游戏/英雄联盟/LeagueClient/lockfile") in paths
    assert Path("Z:/WeGameApps/英雄联盟/LeagueClient/lockfile") in paths
    assert Path("Z:/Riot Games/League of Legends/lockfile") in paths
    assert len(set(paths)) == len(paths)

    # 仅在测试临时目录读写，避免实际访问模拟的 Z 盘。
    monkeypatch.setattr(lcu_client, "_fixed_drives", lambda: [])
    monkeypatch.setattr(lcu_client, "_process_credentials", lambda: pytest.fail("意外运行 CIM"))
    for index, port in ((0, 5101), (3, 5102)):
        paths[index].parent.mkdir(parents=True)
        paths[index].write_text(f"LeagueClient:10:{port}:private:https", encoding="utf-8")

    def get_json(session, port, path, timeout, auth):
        if port == 5101:
            return stale_status, None
        return 200, "Lobby" if path == lcu_client._PHASE else {"displayName": " ", "gameName": "召唤师"}

    monkeypatch.setattr(lcu_client, "get_json", get_json)
    assert LcuClient().diagnose() == {
        "lockfiles": [str(paths[0]), str(paths[3])], "connected": True, "phase": "Lobby",
        "auth_source": str(paths[3]), "empty_lockfiles": [],
        "summoner_name": "召唤师", "error": "",
    }


@pytest.mark.parametrize("fallback", ["empty", "invalid", "other_file", "cim"])
def test_empty_lockfile_diagnosis_still_tries_all_sources(tmp_path, monkeypatch, fallback):
    files = [tmp_path / folder / "lockfile" for folder in ("旧安装", "新安装")]
    for path in files:
        path.parent.mkdir()
        path.touch()
    if fallback == "other_file":
        files[1].write_text("LeagueClient:4:5101:private:https", encoding="utf-8")
    elif fallback == "invalid":
        files[1].write_text("incomplete", encoding="utf-8")
    cim = Mock(return_value=[(5101, "private")] if fallback == "cim" else [])
    monkeypatch.setattr(lcu_client, "_process_credentials", cim)
    monkeypatch.setattr(lcu_client, "_lockfiles", lambda: files)
    get_json = Mock(side_effect=[(200, "Lobby"), (200, {"displayName": "玩家"})])
    monkeypatch.setattr(lcu_client, "get_json", get_json)
    info = LcuClient().diagnose()
    assert info["lockfiles"] == [str(path) for path in files]
    assert cim.call_count == (0 if fallback == "other_file" else 1)
    if fallback in ("cim", "other_file"):
        assert info["connected"] and info["summoner_name"] == "玩家" and not info["error"]
        assert info["auth_source"] == ("进程命令行" if fallback == "cim" else str(files[1]))
        assert str(files[0]) in info["empty_lockfiles"]
    else:
        get_json.assert_not_called()
        assert not info["connected"] and info["error"]
        assert ("lockfile 为空，等待客户端写入" in info["error"]) == (fallback == "empty")


@pytest.mark.parametrize("status", [0, 401, 503])
def test_diagnosis_redacts_credentials_and_throttles_cim(tmp_path, monkeypatch, status):
    lockfile = tmp_path / "lockfile"
    lockfile.write_text("LeagueClient:4:5101:private:https", encoding="utf-8")
    cim = Mock(return_value=[])
    monkeypatch.setattr(lcu_client, "_process_credentials", cim)
    monkeypatch.setattr(lcu_client, "monotonic", lambda: 40.)
    monkeypatch.setattr(lcu_client, "get_json", lambda *args: (status, None))
    client = LcuClient(lockfile)
    info = client.diagnose()
    assert not info["connected"] and info["phase"] is None and not info["summoner_name"]
    assert info["lockfiles"] == [str(lockfile)] and info["error"]
    assert "private" not in str(info)
    if status:
        assert str(status) in info["error"]
    client.get_gameflow_phase()
    client.get_gameflow_phase()
    cim.assert_called_once()


@pytest.mark.parametrize("phases", [
    (None, None, None), ("", "GameStart", "InProgress"), ("None", "GameStart", "InProgress"),
    ("GameStart", "GameStart", "InProgress"), ("InProgress", "InProgress", "InProgress"),
])
def test_loading_polls_through_to_live_data_without_resetting_match(monkeypatch, phases):
    monkeypatch.setattr(window_tracker, "find_lol_client_window", lambda: None)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: WINDOW)
    lcu = SimpleNamespace(get_gameflow_phase=Mock(side_effect=phases))
    match = LiveMatchState(LivePlayerState(22, summoner_name="实机玩家"))
    live = SimpleNamespace(poll_once=Mock(side_effect=[None, None, match]))
    flow = MatchOrchestrator(None, None, lcu, live)
    initial = flow.poll_once()
    assert initial.phase == "InProgress" and initial.is_loading and initial.live_match is None
    assert initial.lcu_connected == bool(phases[0])
    flow.record_augment(1002)
    assert flow.poll_once().is_loading
    ready = flow.poll_once()
    assert ready.phase == "InProgress" and not ready.is_loading
    assert ready.game_generation == initial.game_generation and ready.picked_augment_ids == (1002,)
    assert ready.summoner_name == "实机玩家" and live.poll_once.call_count == 3


def test_client_launch_summoner_switch_and_lobby_reconnect(monkeypatch):
    monkeypatch.setattr(window_tracker, "find_lol_client_window", lambda: WINDOW)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    lcu = SimpleNamespace(
        get_gameflow_phase=Mock(side_effect=[None, "Lobby", "Lobby", "InProgress", None, "Lobby"]),
        get_current_summoner=Mock(side_effect=[{"displayName": "玩家甲"}, {"displayName": "玩家乙"},
                                               {"gameName": "玩家丙"}]),
    )
    flow = MatchOrchestrator(None, None, lcu, SimpleNamespace(poll_once=lambda: None))
    launch = flow.poll_once()
    assert launch.client_window_detected and not launch.lcu_connected
    for name in ("玩家甲", "玩家乙", "玩家乙"):
        connected = flow.poll_once()
        assert connected.lcu_connected and connected.summoner_name == name
    assert lcu.get_current_summoner.call_count == 2
    assert not flow.poll_once().summoner_name
    assert flow.poll_once().summoner_name == "玩家丙"


def test_live_diagnostic_is_independent_of_identity_matching(monkeypatch):
    results = Mock(side_effect=[(0, None), (200, {"allPlayers": []})])
    monkeypatch.setattr(live_client, "get_json", results)
    client = LiveClientMonitor(None)
    assert not client.is_connected()
    assert client.is_connected()
    assert results.call_args.args[1:3] == (2999, "/liveclientdata/allgamedata")


@pytest.mark.parametrize("title,game", [
    ("英雄联盟", False), ("英雄联盟客户端", False), ("League of Legends™ Client", True),
])
def test_localized_titles_without_known_window_class(monkeypatch, title, game):
    def caption(hwnd, target, size):
        target.value = title
        return len(title)

    def process(hwnd, pid):
        pid._obj.value = 44
        return 11

    def image(handle, flags, target, size):
        target.value = r"C:\Riot\League of Legends.exe" if game else r"C:\Riot\LeagueClientUx.exe"
        return True

    api = SimpleNamespace(
        GetForegroundWindow=lambda: WINDOW[0], GetClassNameW=lambda *args: 0,
        IsWindowVisible=lambda hwnd: True, IsIconic=lambda hwnd: False,
        GetWindowTextW=caption, EnumWindows=lambda *args: None,
        GetWindowThreadProcessId=process,
    )
    kernel = SimpleNamespace(OpenProcess=Mock(return_value=45), QueryFullProcessImageNameW=image,
                             CloseHandle=Mock())
    monkeypatch.setattr(window_tracker, "_client_rect", lambda *args: WINDOW[1])
    assert bool(window_tracker.find_lol_game_window(api, kernel)) is game
    assert bool(window_tracker.find_lol_client_window(api, kernel)) is not game
    kernel.OpenProcess.assert_called_once_with(0x1000, False, 44)
    kernel.CloseHandle.assert_called_once_with(45)
