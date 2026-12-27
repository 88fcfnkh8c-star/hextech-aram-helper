"""本地只读接口、身份映射和从选人到写入战绩的完整流程。"""

import ctypes
import json
import subprocess
import warnings
from ctypes import wintypes
from dataclasses import replace
from urllib.parse import urlparse

import pytest
import requests
from urllib3.exceptions import InsecureRequestWarning

from hextech_aram.data.repository import DataRepository
from hextech_aram.models import BenchChampionInfo, ChampSelectState, LiveMatchState, LivePlayerState
from hextech_aram.monitor import lcu_client, window_tracker
from hextech_aram.monitor.lcu_client import LcuClient
from hextech_aram.monitor.live_client import LiveClientMonitor
from hextech_aram.monitor.orchestrator import MatchOrchestrator
from hextech_aram.storage.match_store import MatchStore

PHASE = "/lol-gameflow/v1/gameflow-phase"
SELECT = "/lol-champ-select/v1/session"
SUMMONER = "/lol-summoner/v1/current-summoner"
EOG = "/lol-end-of-game/v1/eog-stats-block"
LIVE = "/liveclientdata/allgamedata"


class LocalSession:
    """只允许访问回环地址，未设置的响应模拟资源暂未出现。"""

    def __init__(self):
        self.responses = {}
        self.calls = []

    def get(self, url, *, auth, timeout, verify, allow_redirects):
        target = urlparse(url)
        assert target.scheme == "https" and target.hostname == "127.0.0.1"
        assert not target.username and not target.query
        assert not verify and not allow_redirects and 0 < timeout <= 1
        if target.path == LIVE:
            assert target.port == 2999 and auth is None
        else:
            assert auth[0] == "riot"
        self.calls.append((target.path, target.port, auth))
        warnings.warn("本地自签证书", InsecureRequestWarning)
        data = self.responses.get(target.path, 404)
        if isinstance(data, Exception):
            raise data
        result = requests.Response()
        result.status_code = data if type(data) is int else 200
        result._content = json.dumps(data).encode("utf-8")
        return result


@pytest.fixture
def repo():
    return DataRepository(offline=True)


@pytest.fixture
def clients(tmp_path, monkeypatch, repo):
    monkeypatch.setattr(lcu_client, "_process_credentials", lambda: None)
    session = LocalSession()
    lockfile = tmp_path / "lockfile"
    lockfile.write_text("LeagueClient:123:51234:test:https", encoding="utf-8")
    return LcuClient(lockfile, session), LiveClientMonitor(repo, session), session


def test_select_and_rotated_credentials(clients):
    lcu, _, session = clients
    session.responses.update({
        PHASE: "ChampSelect", SUMMONER: {"summonerId": 4}, EOG: {"gameId": 200},
        SELECT: {
            "localPlayerCellId": 6, "rerollsRemaining": 2,
            "timer": {"adjustedTimeLeftInPhase": 12500},
            "myTeam": [{"cellId": 5, "championId": 1}, {"cellId": 6, "championId": 22},
                       {"cellId": 7, "championId": 99}, {"cellId": 8, "championId": 0}],
            "benchChampions": [{"championId": 11}, {"championId": 103, "isAvailable": False}],
        },
    })
    with warnings.catch_warnings():
        warnings.simplefilter("error", InsecureRequestWarning)
        assert lcu.is_connected() and lcu.get_gameflow_phase() == "ChampSelect"
    assert lcu.get_champ_select_session() == ChampSelectState(
        22, (1, 99), (BenchChampionInfo(11), BenchChampionInfo(103, False)), 2, 12.5,
    )
    assert lcu.get_current_summoner() == {"summonerId": 4}
    assert lcu.get_eog_stats() == {"gameId": 200}
    assert session.calls[0] == (PHASE, 51234, ("riot", "test"))
    lcu.lockfile.write_text("LeagueClient:124:54321:new:https", encoding="utf-8")
    old_get = session.get

    def check_credentials(url, **kwargs):
        session.responses[PHASE] = 401 if kwargs["auth"][1] == "test" else "Lobby"
        return old_get(url, **kwargs)

    session.get = check_credentials
    assert lcu.get_gameflow_phase() == "Lobby"
    assert session.calls[-1] == (PHASE, 54321, ("riot", "new"))


def test_process_discovery_and_invalid_lockfile(monkeypatch, tmp_path):
    session = LocalSession()
    session.responses[PHASE] = "None"
    lockfile = tmp_path / "lockfile"
    lockfile.write_text("LeagueClient:123:99999:x:https", encoding="utf-8")

    def scan(command, **kwargs):
        assert "Get-CimInstance" in command[-1] and "LeagueClientUx.exe" in command[-1]
        assert kwargs["timeout"] > 0
        line = b'"LeagueClientUx.exe" "--riotclient-app-port=1111" "--app-port=3456" --remoting-auth-token="a_-2"'
        return subprocess.CompletedProcess(command, 0, stdout=line)

    monkeypatch.setattr(subprocess, "run", scan)
    assert LcuClient(lockfile, session).is_connected()
    assert session.calls == [(PHASE, 3456, ("riot", "a_-2"))]


def test_multiple_rejected_lockfiles_and_rotated_token(monkeypatch, tmp_path):
    paths = [tmp_path / str(index) for index in range(3)]
    for index, path in enumerate(paths):
        path.write_text(f"LeagueClient:123:{5100 + index}:key{index}:https", encoding="utf-8")
    monkeypatch.setattr(lcu_client, "_lockfiles", lambda: [paths[0], *paths])
    monkeypatch.setattr(lcu_client, "_process_credentials", lambda: [])
    session = LocalSession()
    original = session.get
    responses = {"key0": 401, "key1": 403, "key2": "InProgress", "new": "Lobby"}

    def by_token(url, **kwargs):
        session.responses[PHASE] = responses[kwargs["auth"][1]]
        return original(url, **kwargs)

    session.get = by_token
    lcu = LcuClient(session=session)
    assert lcu.get_gameflow_phase() == "InProgress"
    assert [port for _, port, _ in session.calls] == [5100, 5101, 5102]
    responses["key2"] = 401
    paths[1].write_text("LeagueClient:124:5101:new:https", encoding="utf-8")
    assert lcu.get_gameflow_phase() == "Lobby"
    assert [auth[1] for _, _, auth in session.calls[3:]] == ["key2", "new"]


def test_repeated_bad_phase_rotates_through_all_processes(monkeypatch, tmp_path):
    lockfile = tmp_path / "lockfile"
    lockfile.write_text("LeagueClient:123:5201:old:https", encoding="utf-8")
    lines = (b'--app-port=5202 --remoting-auth-token=first\n'
             b'--app-port=5203 --remoting-auth-token=second\n')
    monkeypatch.setattr(subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=lines))
    session = LocalSession()
    original = session.get

    def by_port(url, **kwargs):
        session.responses[PHASE] = {5201: 503, 5202: 401, 5203: "Lobby"}[urlparse(url).port]
        return original(url, **kwargs)

    session.get = by_port
    lcu = LcuClient(lockfile, session)
    assert lcu.get_gameflow_phase() is None
    assert lcu.get_gameflow_phase() == "Lobby"
    assert [port for _, port, _ in session.calls] == [5201, 5201, 5202, 5203]


def test_unavailable_clients_and_bad_payloads(clients):
    lcu, live, session = clients
    assert lcu.get_champ_select_session() is None and lcu.get_eog_stats() is None
    for value in (requests.Timeout(), requests.ConnectionError(), 404, 302, [], {}):
        session.responses[PHASE] = session.responses[LIVE] = value
        assert not lcu.is_connected()
        assert live.poll_once() is None
    lcu.lockfile.unlink()
    session.responses[PHASE] = requests.ConnectionError()
    assert not lcu.is_connected()
    session.responses[PHASE] = "Lobby"
    assert not lcu.is_connected()


@pytest.fixture
def game():
    return {
        "activePlayer": {"riotIdGameName": "同名", "riotIdTagLine": "我"},
        "allPlayers": [
            {"riotId": "同名#敌", "team": "CHAOS", "championName": "Dr. Mundo",
             "isDead": True, "respawnTimer": 9.8, "items": [{"itemID": 3065}]},
            {"riotId": "同名#我", "team": "ORDER", "championName": "艾希", "level": 11,
             "scores": {"kills": 5, "deaths": 2, "assists": 7},
             "items": [{"itemID": 3006}, {"itemID": 0}, {"itemID": 3031}]},
            {"summonerName": "甲", "team": "ORDER", "championName": "光辉女郎"},
            {"summonerName": "乙", "team": "ORDER", "championName": "Kai'Sa"},
            {"summonerName": "丙", "team": "ORDER", "championName": "游戏内部名",
             "rawChampionName": "game_character_displayname_TwistedFate"},
            {"summonerName": "丁", "team": "ORDER", "championName": "Wukong"},
            {"summonerName": "戊", "team": "CHAOS", "championName": "Miss Fortune"},
            {"summonerName": "己", "team": "CHAOS", "championName": "复仇焰魂"},
            {"summonerName": "庚", "team": "CHAOS", "championName": "孙悟空"},
            {"summonerName": "辛", "team": "CHAOS", "championName": "game_character_displayname_Ryze"},
        ],
        "gameData": {"gameMode": "ARAM", "gameTime": 614.3},
    }


def test_live_mapping_identity_and_items(clients, game):
    _, live, session = clients
    session.responses[LIVE] = game
    match = live.poll_once()
    assert (match.elapsed_seconds, match.game_mode) == (614.3, "ARAM")
    me = match.player
    assert (me.hero_id, me.level, me.item_ids, me.kills, me.deaths, me.assists) == (22, 11, (3006, 3031), 5, 2, 7)
    assert [p.hero_id for p in match.allies] == [99, 145, 4, 62]
    assert [p.hero_id for p in match.enemies] == [36, 21, 63, 62, 13]
    enemy = match.enemies[0]
    assert enemy.is_dead and enemy.respawn_timer == 9.8 and enemy.item_ids == (3065,)
    game["activePlayer"] = {"summonerName": "同名"}
    assert live.poll_once() is None
    game["activePlayer"] = {"summonerName": "甲"}
    assert live.poll_once().player.hero_id == 99


def test_live_mapping_uses_one_snapshot_even_during_switch(repo, monkeypatch):
    original = repo.bundle

    def snapshot(prefix):
        band = replace(original.bands["all"], heroes={
            22: replace(original.bands["all"].heroes[22], name=prefix + "统计名"),
        })
        champions = {99: replace(original.champions[99], name=prefix + "静态名")}
        return replace(original, bands={"all": band}, champions=champions)

    first, second = snapshot("旧"), snapshot("新")
    reads = []

    def switch(_):
        # 第一次取得引用后立即模拟同步线程发布新快照，避免依赖线程调度。
        reads.append(1)
        return first if len(reads) == 1 else second

    monkeypatch.setattr(DataRepository, "bundle", property(switch))
    live = LiveClientMonitor(repo)
    assert live._hero_id({"championName": "旧统计名"}) == 22
    assert len(reads) == 1 and live._version is first and live._names["旧静态名"] == 99
    assert live._hero_id({"championName": "新静态名"}) == 99
    assert len(reads) == 2 and live._version is second and live._names["新统计名"] == 22
    assert live._hero_id({"championName": "旧静态名"}) == 0


def test_only_use_legacy_names_when_identity_is_unique(clients, game):
    _, live, session = clients
    session.responses[LIVE] = game
    game["activePlayer"] = {"riotId": "甲#玩家"}
    assert live.poll_once().player.hero_id == 99
    game["allPlayers"][2]["riotId"] = "甲#其他"
    assert live.poll_once() is None


def test_untagged_active_considers_both_legacy_and_tagged_names(clients, game):
    _, live, _ = clients
    game["activePlayer"] = {"riotIdGameName": "同名"}
    game["allPlayers"][1]["riotId"] = "同名"
    assert live.parse_allgamedata(game) is None
    game["allPlayers"][0]["riotId"] = "其他#敌"
    assert live.parse_allgamedata(game).player.hero_id == 22


def test_full_lifecycle_reconnect_and_deduplication(repo, clients, game):
    lcu, live, session = clients
    api = session.responses
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        assert flow.poll_once().phase == "Disconnected"
        api[PHASE] = "Lobby"
        assert flow.poll_once().phase == "Lobby"
        api[PHASE] = "ChampSelect"
        api[SELECT] = {"localPlayerCellId": 0, "myTeam": [{"cellId": 0, "championId": 22}],
                       "benchChampionIds": [11, 12]}
        state = flow.poll_once()
        assert state.phase == "ChampSelect" and state.champ_select.hero_id == 22
        assert state.champ_select.bench == (BenchChampionInfo(11), BenchChampionInfo(12))
        api[PHASE], api[LIVE] = "InProgress", game
        assert flow.poll_once().phase == "InProgress"
        flow.record_augment(1002)
        flow.record_augment(1002)
        flow.record_augment(3081)
        api[PHASE] = requests.Timeout()
        assert flow.poll_once().live_match.player.augment_ids == (1002, 3081)
        api[LIVE] = 404
        assert flow.poll_once().phase == "Disconnected"
        api[PHASE], api[EOG] = "EndOfGame", {"gameId": 123}
        assert flow.poll_once().record is None and store.list_matches() == []
        api[EOG] = {"gameId": 123, "gameLength": 750, "localPlayer": {
            "championId": 22, "items": [3006, 3031, 3072, 0],
            "stats": {"WIN": "1", "CHAMPIONS_KILLED": 8, "NUM_DEATHS": 3, "ASSISTS": 10,
                      "PLAYER_AUGMENT_1": 1002, "PLAYER_AUGMENT_3": 3001},
        }}
        result = flow.poll_once()
        assert result.phase == "EndOfGame" and result.record.won
        assert result.record.match_id == "123" and result.record.duration_seconds == 750
        me = result.record.player
        assert (me.hero_id, me.kills, me.deaths, me.assists, me.level) == (22, 8, 3, 10, 11)
        assert me.augment_ids == (1002, 3081, 3001) and me.item_ids == (3006, 3031, 3072)
        assert flow.poll_once() == result and store.list_matches() == [result.record]
        store.update_match_augments("123", [1002], notes="人工核对")
        resumed = MatchOrchestrator(repo, store, lcu, live).poll_once()
        assert resumed.record.notes == "人工核对" and resumed.record.player.augment_ids == (1002,)
        api[PHASE] = "Lobby"
        assert flow.poll_once().picked_augment_ids == ()
        api[PHASE], api[LIVE] = "InProgress", game
        assert flow.poll_once().live_match.player.augment_ids == ()
        api[PHASE], api[EOG] = "EndOfGame", {"gameId": 124, "won": False}
        second = flow.poll_once().record
        assert not second.won and second.player.kills == 5 and second.duration_seconds == 614
        assert len(store.list_matches()) == 2


def test_result_without_live_uses_identity_not_team_order(repo, clients):
    lcu, live, session = clients
    session.responses.update({
        PHASE: "EndOfGame", SUMMONER: {"summonerId": 7}, EOG: {
            "gameId": "末局", "teams": [
                {"isWinningTeam": True, "players": [{"championId": 11, "summonerId": 4}]},
                {"isWinningTeam": False, "players": [
                    {"championId": 99, "summonerId": 7, "stats": {"ITEM0": 3053, "ITEM1": 3157}},
                ]},
            ],
        },
    })
    with MatchStore(":memory:") as store:
        result = MatchOrchestrator(repo, store, lcu, live).poll_once().record
        assert not result.won and result.player.hero_id == 99 and result.player.item_ids == (3053, 3157)


@pytest.mark.parametrize("fields,won", [
    ({"localPlayer": {"stats": {"LOSE": 1}}}, False),
    ({"teams": [{"isPlayerTeam": False, "isWinningTeam": False},
                {"isPlayerTeam": True, "isWinningTeam": True}]}, True),
])
def test_result_variants(repo, clients, fields, won):
    lcu, live, session = clients
    session.responses.update({PHASE: "EndOfGame", EOG: {"gameId": 4321, "championId": 99, **fields}})
    with MatchStore(":memory:") as store:
        result = MatchOrchestrator(repo, store, lcu, live).poll_once().record
        assert result.won is won and result.player.hero_id == 99


def test_result_summary_merges_confirmed_augments(repo, clients):
    lcu, live, session = clients
    session.responses.update({
        PHASE: "EndOfGame",
        EOG: {"match_id": "结算摘要", "duration_seconds": 1000, "won": True,
              "player": {"hero_id": 22, "kills": 12, "deaths": 2, "assists": 14,
                         "item_ids": [3031, 3036], "augment_ids": [1002, 3081]}},
    })
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        flow.record_augment(1048)
        flow.record_augment(1002)
        result = flow.poll_once()
        assert result.picked_augment_ids == (1048, 1002, 3081)
        assert result.record.player.item_ids == (3031, 3036)
        assert result.record.player.kills == 12 and result.record.duration_seconds == 1000
        assert store.get_match("结算摘要") == result.record


def test_settlement_preserves_concurrent_import_then_applies_manual_edits(repo, clients, monkeypatch):
    lcu, live, session = clients
    session.responses.update({PHASE: "EndOfGame", EOG: {
        "gameId": 12, "gameMode": "KIWI", "championId": 22, "won": True, "augmentIds": [1002],
    }})
    with MatchStore(":memory:") as store:
        insert = store.insert_if_absent

        def imported_first(record):
            store.upsert_match(replace(record, notes="手工核对", won=False,
                                       player=replace(record.player, augment_ids=(3081,))))
            return insert(record)

        monkeypatch.setattr(store, "insert_if_absent", imported_first)
        flow = MatchOrchestrator(repo, store, lcu, live)
        result = flow.poll_once()
        assert result.record == store.get_match("12")
        assert result.picked_augment_ids == (3081,)
        assert result.record.notes == "手工核对" and not result.record.won

        updated = flow.replace_augments((3081, 1002), game_generation=result.game_generation,
                                        match_id=result.match_id)
        assert updated == store.get_match("12") and updated.player.augment_ids == (3081, 1002)
        assert flow.replace_augments((), game_generation=result.game_generation,
                                     match_id=result.match_id) == store.get_match("12")
        assert flow.poll_once().picked_augment_ids == ()
        assert store.get_match("12").notes == "手工核对"


def test_delayed_settlement_edit_only_updates_the_displayed_match(repo, clients):
    lcu, live, session = clients
    summary = {"gameId": 12, "gameMode": "KIWI", "championId": 22, "won": True, "augmentIds": [1002]}
    session.responses.update({PHASE: "EndOfGame", EOG: summary})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        displayed = flow.poll_once()
        session.responses[PHASE] = "Lobby"
        flow.poll_once()
        session.responses.update({PHASE: "EndOfGame", EOG: {**summary, "gameId": 13}})
        current = flow.poll_once()
        corrected = flow.replace_augments((3081,), game_generation=displayed.game_generation,
                                           match_id=displayed.record.match_id)
        assert corrected == store.get_match("12") and corrected.player.augment_ids == (3081,)
        assert store.get_match("13") == current.record
        assert flow.poll_once() == current


def test_settlement_requires_both_keys_and_disconnect_revokes_writes(repo, clients, monkeypatch):
    lcu, live, session = clients
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    session.responses.update({PHASE: "EndOfGame", EOG: {
        "gameId": 12, "gameMode": "KIWI", "championId": 22, "won": True, "augmentIds": [1002],
    }})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        result = flow.poll_once()
        assert result.match_id == "12"
        for binding in ({}, {"match_id": "12"}, {"game_generation": result.game_generation},
                        {"game_generation": result.game_generation, "match_id": "13"},
                        {"game_generation": result.game_generation + 1, "match_id": "12"}):
            assert flow.replace_augments((), **binding) is None
        assert store.get_match("12") == result.record
        session.responses[PHASE] = requests.Timeout()
        lost = flow.poll_once()
        assert lost.phase == "Disconnected" and not lost.record and not lost.match_id
        assert lost.game_generation != result.game_generation
        flow.record_augment(3081)
        assert flow.replace_augments((), game_generation=result.game_generation, match_id="12") is None
        assert store.get_match("12") == result.record


@pytest.mark.parametrize("phase,has_id", [("InProgress", False), ("Reconnect", True), ("GameStart", True)])
def test_disconnected_picks_reconcile_with_same_match(repo, clients, game, monkeypatch, phase, has_id):
    lcu, live, session = clients
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    monkeypatch.setattr(window_tracker, "find_lol_client_window", lambda: None)
    if has_id:
        game["gameData"]["gameId"] = 90
    session.responses.update({PHASE: "InProgress", LIVE: game})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        before = flow.poll_once()
        binding = dict(game_generation=before.game_generation, match_id=before.match_id)
        session.responses.update({PHASE: requests.Timeout(), LIVE: 404})
        lost = flow.poll_once()
        assert lost.phase == "Disconnected" and lost.match_id == before.match_id
        assert lost.match_id and lost.game_generation == before.game_generation
        # 断线快照尚在队列中时用户确认。主线程回收快照时应看到刚提交的选择。
        flow.replace_augments((1002,), **binding)
        assert flow.reconcile_picks(lost).picked_augment_ids == (1002,)
        assert flow.poll_once().picked_augment_ids == (1002,)
        flow.replace_augments((1002, 3081), **binding)
        game["gameData"]["gameId"] = 90
        session.responses.update({PHASE: phase, LIVE: game})
        resumed = flow.poll_once()
        assert resumed.match_id == "90" and resumed.game_generation == before.game_generation
        assert resumed.picked_augment_ids == resumed.live_match.player.augment_ids == (1002, 3081)
        # 重新连接的快照已读完，展示前用户又撤回了第一张卡。
        flow.replace_augments((3081,), **binding)
        current = flow.reconcile_picks(resumed)
        assert current.picked_augment_ids == current.live_match.player.augment_ids == (3081,)
        session.responses.update({PHASE: "EndOfGame", EOG: {"gameId": 90, "won": True}})
        assert flow.poll_once().record.player.augment_ids == (3081,)


@pytest.mark.parametrize("boundary", ["Lobby", "ChampSelect", "new_match"])
def test_disconnect_binding_expires_at_match_boundary(repo, clients, game, monkeypatch, boundary):
    lcu, live, session = clients
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    monkeypatch.setattr(window_tracker, "find_lol_client_window", lambda: None)
    game["gameData"]["gameId"] = 90
    session.responses.update({PHASE: "InProgress", LIVE: game})
    flow = MatchOrchestrator(repo, None, lcu, live)
    before = flow.poll_once()
    session.responses.update({PHASE: 404, LIVE: 404})
    assert flow.poll_once().match_id == "90"
    binding = dict(game_generation=before.game_generation, match_id=before.match_id)
    flow.replace_augments((1002,), **binding)
    if boundary == "new_match":
        game["gameData"]["gameId"] = 91
        session.responses.update({PHASE: "InProgress", LIVE: game})
    else:
        session.responses[PHASE] = boundary
    after = flow.poll_once()
    assert after.game_generation > before.game_generation and not after.picked_augment_ids
    flow.replace_augments((3081,), **binding)
    assert not flow.poll_once().picked_augment_ids


def test_disconnect_cannot_restore_unconfirmed_identity(repo, clients, game, monkeypatch):
    lcu, live, session = clients
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    monkeypatch.setattr(window_tracker, "find_lol_client_window", lambda: None)
    session.responses.update({PHASE: "InProgress", LIVE: game})
    flow = MatchOrchestrator(repo, None, lcu, live)
    ready = flow.poll_once()
    game["activePlayer"] = {"summonerName": "同名"}
    assert flow.poll_once().identity_unconfirmed
    session.responses.update({PHASE: 404, LIVE: 404})
    lost = flow.poll_once()
    assert lost.phase == "Disconnected" and lost.identity_unconfirmed
    flow.replace_augments((1002,), game_generation=ready.game_generation, match_id=ready.match_id)
    assert not flow.reconcile_picks(lost).picked_augment_ids


def test_minimized_game_stays_live_through_weak_lcu_phase_and_ambiguous_player(
        repo, clients, game, monkeypatch):
    lcu, live, session = clients
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    flow = MatchOrchestrator(repo, None, lcu, live)
    game["gameData"]["gameId"] = 888
    session.responses.update({PHASE: "InProgress", LIVE: game})
    initial = flow.poll_once()
    flow.record_augment(1002)
    session.responses[PHASE] = "None"
    confirmed = flow.poll_once()
    assert confirmed.live_match.player.hero_id == 22 and not confirmed.is_loading
    game["activePlayer"] = {"summonerName": "同名"}
    ambiguous = flow.poll_once()
    assert ambiguous.identity_unconfirmed and not ambiguous.is_loading
    assert not ambiguous.live_match and not ambiguous.live_stale
    for state in confirmed, ambiguous:
        assert state.phase == "InProgress" and state.game_generation == initial.game_generation
        assert state.match_id == "888" and state.picked_augment_ids == (1002,)
    assert [path for path, _, _ in session.calls].count(LIVE) == 3


def test_loading_then_timeout_has_bounded_reuse_and_ambiguity_cancels_it(repo, clients, game, monkeypatch):
    lcu, live, session = clients
    now = [10.]
    monkeypatch.setattr("hextech_aram.monitor.orchestrator.monotonic", lambda: now[0])
    session.responses[PHASE] = "InProgress"
    flow = MatchOrchestrator(repo, None, lcu, live)
    loading = flow.poll_once()
    assert loading.is_loading and not loading.identity_unconfirmed and not loading.live_stale
    session.responses[LIVE] = game
    ready = flow.poll_once()
    assert ready.live_match and not ready.is_loading and not ready.live_stale and not ready.identity_unconfirmed
    session.responses[LIVE] = requests.Timeout()
    now[0] += 2
    stale = flow.poll_once()
    assert stale.live_stale and stale.live_match == ready.live_match and not stale.is_loading
    now[0] += 6
    expired = flow.poll_once()
    assert expired.identity_unconfirmed and not expired.live_match and not expired.is_loading
    session.responses[LIVE] = game
    assert flow.poll_once().live_match == ready.live_match
    game["activePlayer"] = {"summonerName": "同名"}
    assert flow.poll_once().identity_unconfirmed
    session.responses[LIVE] = requests.Timeout()
    assert flow.poll_once().live_match is None


def test_none_after_settlement_never_reuses_recent_live_hero(repo, clients, game, monkeypatch):
    lcu, live, session = clients
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    session.responses.update({PHASE: "InProgress", LIVE: game})
    flow = MatchOrchestrator(repo, None, lcu, live)
    assert flow.poll_once().live_match
    session.responses.update({PHASE: "EndOfGame", LIVE: requests.Timeout()})
    assert flow.poll_once().phase == "EndOfGame"
    session.responses[PHASE] = "None"
    after = flow.poll_once()
    assert after.phase == "Lobby" and not after.live_match


def test_credentials_invalidate_loading_name_and_live_identity_replaces_lobby(repo, clients, game):
    lcu, live, session = clients
    session.responses.update({PHASE: "Lobby", SUMMONER: {"displayName": "前账号"}})
    flow = MatchOrchestrator(repo, None, lcu, live)
    assert flow.poll_once().summoner_name == "前账号"
    generation = lcu.credential_generation
    original = session.get
    lcu.lockfile.write_text("LeagueClient:124:54321:next:https", encoding="utf-8")

    def rotate(url, **kwargs):
        if urlparse(url).path == PHASE:
            session.responses[PHASE] = 401 if kwargs["auth"][1] == "test" else "InProgress"
        return original(url, **kwargs)

    session.get = rotate
    loading = flow.poll_once()
    assert lcu.credential_generation > generation and loading.is_loading and not loading.summoner_name
    session.responses[LIVE] = game
    assert flow.poll_once().summoner_name == "同名#我"
    game["activePlayer"] = {"summonerName": "甲"}
    assert flow.poll_once().summoner_name == "甲"


@pytest.mark.parametrize("live_mode,summary,auto_save", [
    ("CLASSIC", {}, False),
    ("", {"gameMode": "classic"}, False),
    ("ARAM", {"gameData": {"gameMode": "CLASSIC"}}, False),
    ("", {"queueId": 420}, False),
    ("", {"queueId": 430}, False),
    ("CHERRY", {}, False),
    ("kiwi", {}, True),
    ("ARAM_MAYHEM", {}, True),
    ("海克斯大乱斗", {}, True),
    ("", {"queueId": 2400}, True),
])
def test_mode_controls_automatic_records(repo, clients, game, live_mode, summary, auto_save):
    lcu, live, session = clients
    game["gameData"]["gameMode"] = live_mode
    session.responses.update({PHASE: "InProgress", LIVE: game})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        running = flow.poll_once()
        assert running.game_mode == live_mode.upper()
        flow.record_augment(1002)
        session.responses.update({PHASE: "EndOfGame", EOG: {"gameId": 3, "won": True, **summary}})
        result = flow.poll_once()
        assert result.game_mode and result.is_other_mode is not auto_save
        assert (result.record is not None) is auto_save
        assert bool(store.list_matches()) is auto_save


def test_classic_mode_survives_ambiguous_live_identity(repo, clients, game):
    lcu, live, session = clients
    game["gameData"]["gameMode"] = "CLASSIC"
    game["activePlayer"] = {"summonerName": "同名"}
    session.responses.update({PHASE: "InProgress", LIVE: game})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        running = flow.poll_once()
        assert running.live_match is None and running.is_other_mode
        session.responses.update({PHASE: "EndOfGame", EOG: {"gameId": 3, "championId": 22, "won": True}})
        assert flow.poll_once().record is None and not store.list_matches()


def test_confirmed_match_keeps_non_aram_mode_from_partial_settlement(repo, clients, game):
    lcu, live, session = clients
    game["gameData"]["gameId"] = 90
    session.responses.update({PHASE: "InProgress", LIVE: game})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        assert flow.poll_once().game_mode == "ARAM"
        session.responses.update({PHASE: "EndOfGame", EOG: {"gameId": 90, "gameMode": "CLASSIC"}})
        partial = flow.poll_once()
        assert partial.match_id == "90" and partial.is_other_mode and not partial.record
        session.responses[EOG] = {"gameId": 90, "won": True}
        final = flow.poll_once()
        assert final.game_mode == "CLASSIC" and not final.record and not store.list_matches()


@pytest.mark.parametrize("final_id", [90, 91])
def test_pending_match_remembers_partial_non_aram_mode_only_for_its_id(repo, clients, game, final_id):
    lcu, live, session = clients
    session.responses.update({PHASE: "InProgress", LIVE: game})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        pending = flow.poll_once()
        session.responses.update({PHASE: "EndOfGame", EOG: {"gameId": 90, "gameMode": "CLASSIC"}})
        partial = flow.poll_once()
        assert partial.match_id == pending.match_id and partial.game_mode == "ARAM"
        assert not partial.record and not store.list_matches()

        session.responses[EOG] = {"gameId": final_id, "championId": 22, "won": False}
        final = flow.poll_once()
        assert final.match_id == str(final_id)
        if final_id == 90:
            assert final.game_mode == "CLASSIC" and not final.record and not store.list_matches()
        else:
            assert final.game_mode == "ARAM" and final.record == store.get_match("91")
            assert final.record.player.hero_id == 22


@pytest.mark.parametrize("next_frame", ["live", "settlement"])
def test_tagless_frame_cannot_hide_a_later_riot_id_change(repo, clients, game, next_frame):
    lcu, live, session = clients
    game["allPlayers"][0]["riotId"] = "对手#敌"
    session.responses.update({PHASE: "InProgress", LIVE: game})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        first = flow.poll_once()
        flow.record_augment(1002)
        game["activePlayer"] = {"riotId": "同名"}
        game["allPlayers"][1]["riotId"] = "同名"
        middle = flow.poll_once()
        assert middle.game_generation == first.game_generation and middle.picked_augment_ids == (1002,)
        assert middle.summoner_name == middle.live_match.player.summoner_name == "同名#我"

        if next_frame == "live":
            game["activePlayer"] = {"riotId": "同名#其他"}
            game["allPlayers"][1]["riotId"] = "同名#其他"
            changed = flow.poll_once()
            assert changed.game_generation > first.game_generation and not changed.picked_augment_ids
            assert changed.summoner_name == "同名#其他"
        else:
            session.responses.update({PHASE: "EndOfGame", EOG: {
                "gameId": 90, "championId": 22, "won": True, "riotId": "同名#其他",
            }})
            assert not flow.poll_once().record and not store.list_matches()
            session.responses[EOG]["riotId"] = "同名"
            assert flow.poll_once().record.player.summoner_name == "同名#我"


@pytest.mark.parametrize("identity", ["其他#你", "同名#你"])
def test_clockless_reconnect_with_new_player_resets_same_hero(repo, clients, game, identity):
    lcu, live, session = clients
    session.responses.update({PHASE: "InProgress", LIVE: game})
    flow = MatchOrchestrator(repo, None, lcu, live)
    before = flow.poll_once()
    flow.record_augment(1002)
    session.responses[PHASE] = "Reconnect"
    del game["gameData"]["gameTime"]
    game["activePlayer"] = {"riotId": identity}
    game["allPlayers"][1]["riotId"] = identity
    after = flow.poll_once()
    assert after.game_generation > before.game_generation and after.summoner_name == identity
    assert after.live_match.elapsed_seconds == 0 and not after.picked_augment_ids


def test_missing_or_invalid_time_keeps_last_valid_clock_until_real_zero(repo, clients, game):
    lcu, live, session = clients
    session.responses.update({PHASE: "InProgress", LIVE: game})
    flow = MatchOrchestrator(repo, None, lcu, live)
    before = flow.poll_once()
    flow.record_augment(1002)
    invalid = [None, "", "未知", "nan", "inf", -1, False]
    for fields in [{}] + [{"gameTime": value} for value in invalid]:
        game["gameData"] = {"gameMode": "ARAM", **fields}
        state = flow.poll_once()
        assert state.game_generation == before.game_generation
        assert state.picked_augment_ids == (1002,)
        assert state.live_match.elapsed_seconds == 614.3 and not state.live_stale
    game["gameData"]["gameTime"] = 0.0
    reset = flow.poll_once()
    assert reset.game_generation > before.game_generation
    assert reset.live_match.elapsed_seconds == 0 and not reset.picked_augment_ids


def test_direct_live_state_zero_is_a_real_rewind(repo, clients, monkeypatch):
    lcu, live, session = clients
    session.responses[PHASE] = "InProgress"
    polls = iter(LiveMatchState(LivePlayerState(22), seconds) for seconds in (600, 0.0))
    monkeypatch.setattr(live, "poll_once", lambda: next(polls))
    flow = MatchOrchestrator(repo, None, lcu, live)
    before = flow.poll_once()
    flow.record_augment(1002)
    after = flow.poll_once()
    assert after.game_generation > before.game_generation and not after.picked_augment_ids


def test_mode_aliases_keep_picks_and_new_mode_resets_even_without_time(repo, clients, game):
    lcu, live, session = clients
    game["gameData"] = {"queueId": 2400, "gameTime": 625}
    session.responses.update({PHASE: "InProgress", LIVE: game})
    flow = MatchOrchestrator(repo, None, lcu, live)
    before = flow.poll_once()
    assert before.game_mode == "KIWI"
    flow.record_augment(1002)
    for mode in ("ARAM_MAYHEM", "HEXTECH_ARAM", "KIWI", "海克斯大乱斗", "ARAM"):
        game["gameData"]["gameMode"] = mode
        state = flow.poll_once()
        assert state.game_mode == mode and state.game_generation == before.game_generation
        assert state.picked_augment_ids == (1002,)
    game["gameData"] = {"gameMode": "CLASSIC"}
    other = flow.poll_once()
    assert other.game_generation > before.game_generation and other.is_other_mode
    assert not other.picked_augment_ids and other.live_match.elapsed_seconds == 0


@pytest.mark.parametrize("boundary", ["game_id", "rewind", "start", "unsettled", "mode"])
def test_same_hero_new_game_cannot_inherit_delayed_picks(repo, clients, game, boundary):
    lcu, live, session = clients
    game["gameData"]["gameId"] = 90
    api = session.responses
    api.update({PHASE: "InProgress", LIVE: game})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        before = flow.poll_once()
        assert before.live_match.game_id == "90"
        flow.record_augment(1002)
        if boundary == "game_id":
            game["gameData"]["gameId"] = 91
        elif boundary == "rewind":
            game["gameData"]["gameTime"] -= 8
        elif boundary == "start":
            api[PHASE] = "GameStart"
        elif boundary == "unsettled":
            api[PHASE] = "WaitingForStats"
            assert flow.poll_once().record is None
            api[PHASE] = "InProgress"
        else:
            game["gameData"]["gameMode"] = "CLASSIC"
        after = flow.poll_once()
        assert after.game_generation > before.game_generation
        assert after.picked_augment_ids == ()
        flow.replace_augments((1002, 3081), game_generation=before.game_generation)
        assert flow.poll_once().picked_augment_ids == ()


def test_stale_result_id_does_not_take_current_picks(repo, clients, game):
    lcu, live, session = clients
    game["gameData"]["gameId"] = 91
    session.responses.update({PHASE: "InProgress", LIVE: game})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        flow.poll_once()
        flow.record_augment(1002)
        session.responses.update({PHASE: "EndOfGame", EOG: {"gameId": 90, "won": True}})
        assert flow.poll_once().record is None and not store.list_matches()
        session.responses[EOG]["gameId"] = 91
        assert flow.poll_once().record.player.augment_ids == (1002,)


@pytest.mark.parametrize("disconnect", [False, True])
def test_pending_game_rejects_previous_settlement_even_with_same_hero(
        repo, clients, game, monkeypatch, disconnect):
    lcu, live, session = clients
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: None)
    api = session.responses
    api.update({PHASE: "EndOfGame", EOG: {
        "gameId": 90, "championId": 22, "won": True, "augmentIds": [3081],
    }})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        previous = flow.poll_once()
        assert previous.record.player.augment_ids == (3081,)
        if disconnect:
            api[PHASE] = requests.Timeout()
            assert flow.poll_once().phase == "Disconnected"
        api.update({PHASE: "InProgress", LIVE: game})
        pending = flow.poll_once()
        flow.record_augment(1002)
        api[PHASE] = "EndOfGame"
        stale = flow.poll_once()
        assert stale.record is None and stale.picked_augment_ids == (1002,)
        assert stale.match_id == pending.match_id and stale.game_generation == pending.game_generation
        api[EOG] = {"gameId": 91, "championId": 22, "won": False}
        current = flow.poll_once()
        assert current.match_id == "91" and current.record.player.augment_ids == (1002,)
        assert store.get_match("90") == previous.record


def test_consecutive_settlements_require_fresh_complete_records(repo, clients):
    lcu, live, session = clients
    first = {"gameId": 90, "championId": 22, "won": True, "augmentIds": [3081]}
    session.responses.update({PHASE: "EndOfGame", EOG: first})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        previous = flow.poll_once()
        session.responses[EOG] = {"gameId": 91, "won": False}
        assert flow.poll_once() == previous
        session.responses[EOG] = {"gameId": 91, "championId": 99, "won": False}
        current = flow.poll_once()
        assert current.game_generation > previous.game_generation
        assert current.record.player.hero_id == 99 and not current.picked_augment_ids
        session.responses[EOG] = first
        assert flow.poll_once() == current
        assert len(store.list_matches()) == 2


@pytest.mark.parametrize("recording", [True, False])
def test_replayed_unrecorded_settlement_cannot_reset_newer_aram(repo, clients, recording):
    lcu, live, session = clients
    classic = {"gameId": 90, "gameMode": "CLASSIC", "championId": 22, "won": False}
    aram = {"gameId": 91, "gameMode": "ARAM", "championId": 99, "won": True, "augmentIds": [1002]}
    session.responses.update({PHASE: "EndOfGame", EOG: classic})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store if recording else None, lcu, live)
        first = flow.poll_once()
        assert first.match_id == "90" and first.is_other_mode and not first.record
        session.responses[EOG] = aram
        saved = flow.poll_once()
        assert saved.match_id == "91" and not saved.is_other_mode
        assert bool(saved.record) is recording
        for replay in (classic, aram):
            session.responses[EOG] = replay
            assert flow.poll_once() == saved
        assert store.list_matches() == ([saved.record] if recording else [])


def test_fresh_aram_settlement_after_unrecorded_classic_match(repo, clients, game):
    lcu, live, session = clients
    game["gameData"].update(gameId=90, gameMode="CLASSIC")
    session.responses.update({PHASE: "InProgress", LIVE: game})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        flow.poll_once()
        flow.record_augment(1002)
        session.responses.update({PHASE: "EndOfGame", EOG: {"gameId": 90, "won": True}})
        previous = flow.poll_once()
        assert previous.is_other_mode and not previous.record
        session.responses[EOG] = {"gameId": 91, "gameMode": "ARAM", "won": False}
        assert flow.poll_once() == previous
        session.responses[EOG]["championId"] = 99
        current = flow.poll_once()
        assert current.game_generation > previous.game_generation and current.match_id == "91"
        assert current.record.player.hero_id == 99 and not current.picked_augment_ids
        assert current.record.duration_seconds == 0 and store.list_matches() == [current.record]


@pytest.mark.parametrize("stale", [
    {"championId": 99, "won": True, "gameMode": "CLASSIC"},
    {"championId": 22, "won": True, "riotId": "同名#敌"},
    {"championId": 22, "won": True, "summonerName": "别人"},
    {"championId": 22},
])
def test_inconsistent_or_incomplete_result_does_not_bind_pending_game(repo, clients, game, stale):
    lcu, live, session = clients
    session.responses.update({PHASE: "InProgress", LIVE: game})
    with MatchStore(":memory:") as store:
        flow = MatchOrchestrator(repo, store, lcu, live)
        pending = flow.poll_once()
        flow.record_augment(1002)
        session.responses.update({PHASE: "EndOfGame", EOG: {"gameId": 90, **stale}})
        rejected = flow.poll_once()
        assert rejected.match_id == pending.match_id and not rejected.is_other_mode
        assert not rejected.record and rejected.picked_augment_ids == (1002,) and not store.list_matches()
        session.responses[EOG] = {"gameId": 91, "won": True, "summonerName": "同名"}
        current = flow.poll_once()
        assert current.match_id == "91" and current.record.player.augment_ids == (1002,)


@pytest.mark.parametrize("saved", [{"championId": 99}, {"championId": 22, "riotId": "同名#敌"}])
def test_historical_record_needs_matching_live_hero_and_identity(repo, clients, game, saved):
    lcu, live, session = clients
    session.responses.update({PHASE: "EndOfGame", EOG: {
        "gameId": 90, "won": True, "augmentIds": [3081], **saved,
    }})
    with MatchStore(":memory:") as store:
        previous = MatchOrchestrator(repo, store, lcu, live).poll_once().record
        game["gameData"]["gameId"] = 90
        session.responses.update({PHASE: "InProgress", LIVE: game})
        flow = MatchOrchestrator(repo, store, lcu, live)
        flow.poll_once()
        flow.record_augment(1002)
        session.responses.update({PHASE: "EndOfGame", EOG: {"gameId": 90, "won": True}})
        result = flow.poll_once()
        assert not result.record and result.picked_augment_ids == (1002,)
        assert store.get_match("90") == previous


def test_no_store_still_reports_lifecycle(repo, clients):
    lcu, live, session = clients
    session.responses.update({PHASE: "EndOfGame", EOG: {
        "gameId": 123, "gameMode": "KIWI", "won": True, "championId": 22,
    }})
    result = MatchOrchestrator(repo, None, lcu, live).poll_once()
    assert result.phase == "EndOfGame" and result.game_mode == "KIWI" and not result.record


def test_no_store_rejects_previous_or_incomplete_settlement_for_pending_game(repo, clients, game):
    lcu, live, session = clients
    session.responses.update({PHASE: "EndOfGame", EOG: {
        "gameId": 90, "gameMode": "CLASSIC", "championId": 22, "won": True,
    }})
    flow = MatchOrchestrator(repo, None, lcu, live)
    assert flow.poll_once().match_id == "90"
    session.responses.update({PHASE: "InProgress", LIVE: game})
    pending = flow.poll_once()
    flow.record_augment(1002)
    session.responses[PHASE] = "EndOfGame"
    stale = flow.poll_once()
    assert stale.match_id == pending.match_id and stale.game_mode == "ARAM"
    session.responses[EOG] = {"gameId": 92}
    assert flow.poll_once().match_id == pending.match_id
    session.responses[EOG] = {"gameId": 91, "won": True}
    current = flow.poll_once()
    assert current.match_id == "91" and current.picked_augment_ids == (1002,)


class FakeUser32:
    windows = {
        1: ("RiotWindowClass", "已隐藏"),
        2: ("RCLIENT", "已最小化"),
        3: ("RiotWindowClass", "正在创建"),
        4: ("RCLIENT", "定位失败"),
        5: ("RiotWindowClass", "League of Legends"),
        6: ("RCLIENT", "英雄联盟"),
        7: ("RCLIENT", "国际服 League of Legends (TM) Client v1"),
        8: ("", "League of Legends"),
    }
    foreground = 7
    enumerations = 0

    def GetWindowThreadProcessId(self, hwnd, out):
        ctypes.cast(out, wintypes.LPDWORD).contents.value = hwnd + 100
        return 1

    def OpenProcess(self, rights, inherit, pid):
        assert rights == 0x1000 and not inherit
        return pid + 1000

    def QueryFullProcessImageNameW(self, handle, flags, path, size):
        name = "League of Legends.exe" if handle - 1100 in (1, 3, 5, 7) else "LeagueClient.exe"
        path.value = rf"C:\Riot\{name}"
        return True

    def CloseHandle(self, handle):
        return True

    def EnumWindows(self, callback, param):
        self.enumerations += 1
        return all(callback(hwnd, param) for hwnd in self.windows)

    def GetForegroundWindow(self):
        return self.foreground

    def IsWindowVisible(self, hwnd):
        return hwnd != 1

    def IsIconic(self, hwnd):
        return hwnd == 2

    def GetClassNameW(self, hwnd, name, size):
        name.value = self.windows[hwnd][0]
        return len(name.value)

    def GetWindowTextW(self, hwnd, title, size):
        title.value = self.windows[hwnd][1]
        return len(title.value)

    def GetClientRect(self, hwnd, out):
        rect = ctypes.cast(out, wintypes.LPRECT).contents
        rect.right = 0 if hwnd == 3 else 1600
        rect.bottom = 900
        return True

    def ClientToScreen(self, hwnd, out):
        origin = ctypes.cast(out, wintypes.LPPOINT).contents
        origin.x, origin.y = -1824, 76
        return hwnd != 4

    def GetCursorPos(self, out):
        cursor = ctypes.cast(out, wintypes.LPPOINT).contents
        cursor.x, cursor.y = -1918, 2
        return True

    def GetAsyncKeyState(self, code):
        return {0x70: -32768, 0x71: 1, 0x7A: 0x8001}[code]


def test_game_and_client_window_detection(monkeypatch):
    api = FakeUser32()
    monkeypatch.setattr(window_tracker, "_kernel32", lambda: api)
    rect = window_tracker.WindowRect(-1824, 76, 1600, 900)
    assert window_tracker.find_lol_game_window(api) == (7, rect, True)
    assert not api.enumerations
    assert window_tracker.find_lol_client_window(api) == (6, rect, False)
    api.foreground = 8
    assert window_tracker.find_lol_client_window(api) == (8, rect, True)
    assert window_tracker.find_lol_game_window(api) == (5, rect, False)
    api.foreground = None
    api.windows = {7: api.windows[7]}
    assert window_tracker.find_lol_client_window(api) is None
    assert window_tracker.find_lol_game_window(api) == (7, rect, False)


@pytest.mark.parametrize("link", ["same_pid", "root_owner", "same_caption", "unrelated"])
def test_game_foreground_from_child_or_ime(link):
    api = FakeUser32()
    game, child = 0x123456789, 0x23456789A
    # 前面还有一个合法但处于后台的游戏实例。
    api.windows = {5: api.windows[5], game: api.windows[5], child: ("IME", "候选词")}
    if link == "same_caption":
        api.windows[child] = ("Child", "League of Legends (TM) Client")
    api.foreground = child
    pid = api.GetWindowThreadProcessId

    def process(hwnd, out):
        if hwnd == game or (hwnd == child and link in ("same_pid", "same_caption")):
            return pid(7, out)
        return pid(8 if hwnd == child else hwnd, out)

    def ancestor(hwnd, flag):
        assert hwnd == child and flag == 3
        return game if link in ("root_owner", "same_caption") else child

    api.GetWindowThreadProcessId = process
    api.GetAncestor = ancestor
    rect = window_tracker.WindowRect(-1824, 76, 1600, 900)
    expected = (5, rect, False) if link == "unrelated" else (game, rect, True)
    assert window_tracker.find_lol_game_window(api, api) == expected


@pytest.mark.parametrize("owner,child_size", [
    (7, (640, 360)), (7, (220, 100)), (9, (319, 400)), (9, (640, 179)),
])
def test_localized_game_owner_or_same_pid_beats_ime_with_game_title(owner, child_size):
    api = FakeUser32()
    title = "英雄联盟™ 客户端"
    api.windows = {5: api.windows[5], 7: ("新窗口类", title), 9: ("IME", title)}
    api.foreground = 9
    api.GetAncestor = lambda hwnd, flag: owner
    pid, area = api.GetWindowThreadProcessId, api.GetClientRect
    api.GetWindowThreadProcessId = lambda hwnd, out: pid(7 if hwnd == 9 else hwnd, out)

    def get_rect(hwnd, out):
        if hwnd != 9:
            return area(hwnd, out)
        rect = ctypes.cast(out, wintypes.LPRECT).contents
        rect.right, rect.bottom = child_size
        return True

    api.GetClientRect = get_rect
    window = window_tracker.find_lol_game_window(api, api)
    assert window == (7, window_tracker.WindowRect(-1824, 76, 1600, 900), True)
    assert api.enumerations == int(owner == 9)


@pytest.mark.parametrize("failure", ["hidden", "minimized", "wrong_process", "denied"])
def test_ime_cannot_bypass_game_window_checks(failure):
    api = FakeUser32()
    api.windows = {5: api.windows[5], 9: ("IME", "候选词")}
    api.foreground = 9
    api.GetAncestor = lambda hwnd, flag: 5
    if failure == "hidden":
        api.IsWindowVisible = lambda hwnd: hwnd != 5
    elif failure == "minimized":
        api.IsIconic = lambda hwnd: hwnd == 5
    elif failure == "wrong_process":
        pid = api.GetWindowThreadProcessId
        api.GetWindowThreadProcessId = lambda hwnd, out: pid(8, out)
    else:
        api.OpenProcess = lambda *args: None
    assert window_tracker.find_lol_game_window(api, api) is None


def test_foreground_requires_a_usable_game_client_area():
    rect = window_tracker.WindowRect(-1920, 0, 320, 180)
    assert window_tracker.is_game_foreground((1, rect, True))
    for window in (None, (0, rect, True), (-1, rect, True), (1, None, True), (1, rect, False),
                   (1, replace(rect, width=319), True), (1, replace(rect, height=179), True)):
        assert not window_tracker.is_game_foreground(window)


def test_assistant_foreground_requires_matching_process(monkeypatch):
    api = FakeUser32()
    monkeypatch.setattr(window_tracker.os, "getpid", lambda: 107)
    assert window_tracker.is_assistant_foreground(api)
    api.foreground = 8
    assert not window_tracker.is_assistant_foreground(api)
    api.foreground = None
    assert not window_tracker.is_assistant_foreground(api)


@pytest.mark.parametrize("game,window", [(True, 5), (True, 7), (False, 6), (False, 8)])
@pytest.mark.parametrize("failure", ["browser", "wrong_process", "denied", "query_error", "query_false"])
def test_window_titles_and_classes_require_correct_executable(monkeypatch, game, window, failure):
    api = FakeUser32()
    api.foreground = window
    api.windows = {window: api.windows[window]}
    closed = []
    handle = 0x123456789

    def process(rights, inherit, pid):
        assert rights == 0x1000 and not inherit and pid == window + 100
        return None if failure == "denied" else handle

    def query(opened, flags, path, size):
        assert opened == handle and not flags
        if failure == "query_error":
            raise PermissionError()
        if failure == "query_false":
            return False
        name = "LeagueClient.exe" if game else "League of Legends.exe"
        path.value = r"C:\Browser\msedge.exe" if failure == "browser" else rf"C:\Riot\{name}"
        return True

    monkeypatch.setattr(api, "OpenProcess", process)
    monkeypatch.setattr(api, "QueryFullProcessImageNameW", query)
    monkeypatch.setattr(api, "CloseHandle", closed.append)
    find = window_tracker.find_lol_game_window if game else window_tracker.find_lol_client_window
    assert find(api, api) is None
    assert closed == ([] if failure == "denied" else [handle])


def test_peek_press_release_and_cursor():
    api = FakeUser32()
    for n in range(1, 12):
        assert window_tracker.peek_key_code(f" f{n} ") == 0x6F + n
    for value in ("", "F0", "F12", "Ctrl+F1", "A"):
        assert window_tracker.peek_key_code(value) is None
    assert window_tracker.is_virtual_key_pressed(0x70, api)
    assert not window_tracker.is_virtual_key_pressed(0x71, api)
    assert window_tracker.is_virtual_key_pressed(0x7A, api)
    assert not window_tracker.is_virtual_key_pressed(0, api)
    assert window_tracker.get_cursor_pos(api) == (-1918, 2)
    api.GetCursorPos = lambda point: False
    assert window_tracker.get_cursor_pos(api) is None


def test_unavailable_desktop(monkeypatch):
    monkeypatch.setattr(window_tracker, "_user32", lambda: None)
    assert window_tracker.find_lol_game_window() is None
    assert window_tracker.find_lol_client_window() is None
    assert window_tracker.get_cursor_pos() is None
    assert not window_tracker.is_virtual_key_pressed(0x70)
