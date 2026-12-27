"""按次轮询游戏流程。短暂断线保留已确认的选择，结算信息齐全后再入库。"""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from threading import RLock
from time import monotonic
from typing import Literal

from ..data.repository import DataRepository
from ..models import ChampSelectState, LiveMatchState, LivePlayerState, PersonalMatchRecord
from ..storage.match_store import MatchStore
from . import window_tracker
from ._local import integer, read_ids, rows
from .lcu_client import LcuClient, summoner_name
from .live_client import LiveClientMonitor, game_id, game_mode, is_other_mode

Phase = Literal["Disconnected", "Lobby", "ChampSelect", "InProgress", "EndOfGame"]
_GAME = ("GameStart", "InProgress", "Reconnect")
_SETTLEMENT = ("WaitingForStats", "PreEndOfGame", "EndOfGame")
_LIVE_GRACE_SECONDS = 6.0


@dataclass(frozen=True, slots=True)
class MatchSnapshot:
    phase: Phase
    champ_select: ChampSelectState | None = None
    live_match: LiveMatchState | None = None
    record: PersonalMatchRecord | None = None
    picked_augment_ids: tuple[int, ...] = ()
    game_mode: str = ""
    game_generation: int = 0
    is_loading: bool = False
    client_window_detected: bool = False
    summoner_name: str = ""
    lcu_connected: bool = False
    match_id: str = ""
    live_stale: bool = False
    identity_unconfirmed: bool = False

    @property
    def is_other_mode(self) -> bool:
        return is_other_mode(self.game_mode or (self.live_match.game_mode if self.live_match else ""))


def _local_result(data: dict, summoner: dict) -> tuple[dict, dict]:
    """优先用结算中的本机玩家。旧版只返回队伍时，按稳定身份匹配，避免写入队友战绩。"""
    local = data.get("localPlayer") or data.get("player")
    if not isinstance(local, dict):
        local = {}
    player_team = {}
    for team in rows(data.get("teams")):
        for row in rows(team.get("players")):
            if row.get("isLocalPlayer") or any(
                row.get(key) and str(row[key]) == str(local.get(key) or summoner.get(key))
                for key in ("puuid", "summonerId")
            ):
                return row | local, team
        if team.get("isPlayerTeam") or (local.get("teamId") and local["teamId"] == team.get("teamId")):
            player_team = team
    return local or data, player_team


def _won(*values: object) -> bool | None:
    for value in values:
        text = str(value).casefold()
        if text in ("1", "true", "win", "victory"):
            return True
        if text in ("0", "false", "loss", "lose", "fail", "defeat"):
            return False
    return None


class MatchOrchestrator:
    def __init__(self, repo: DataRepository, store: MatchStore | None,
                 lcu_client: LcuClient, live_client: LiveClientMonitor):
        self.repo = repo
        self.store = store
        self.lcu = lcu_client
        self.live = live_client
        self._generation = -1
        self._phase = None
        self._lcu_connected = False
        self._summoner_name = ""
        self._credential_generation = getattr(self.lcu, "credential_generation", 0)
        self._writes = RLock()
        self._writes_paused = False
        self._last_settlement: tuple[int, str] | None = None
        self._record: PersonalMatchRecord | None = None
        self._reset()

    def _reset(self) -> None:
        if self._record:
            self._last_settlement = self._generation, self._record.match_id
        self._generation += 1
        self._game_id = ""
        self._pending_id = ""
        self._mode = ""
        self._picked: list[int] = []
        self._removed: set[int] = set()
        self._last_live: LiveMatchState | None = None
        self._record = None
        self._live_at = 0.
        self._unconfirmed = False

    def flush_writes(self) -> None:
        """与同步提交共用短锁。等待已有事务完成，阻止退出时仍在查网络的线程再写库。"""
        with self._writes:
            self._writes_paused = True

    def resume_writes(self) -> None:
        with self._writes:
            self._writes_paused = False

    def reconcile_picks(self, snapshot: MatchSnapshot) -> MatchSnapshot:
        """工作线程生成快照后，主线程可能已提交了更新的选择。"""
        with self._writes:
            if snapshot.game_generation != self._generation or not snapshot.match_id:
                return snapshot
            return replace(snapshot, picked_augment_ids=tuple(self._picked), record=self._record)

    def record_augment(self, augment_id: int) -> None:
        """合并本局接口报告的选择，不允许隐式更正已保存的结算。"""
        if type(augment_id) is not int or augment_id <= 0:
            raise ValueError("海克斯 ID 必须为正整数")
        with self._writes:
            if self._writes_paused or self._record or self._phase == "Disconnected":
                return
            if augment_id not in self._picked and augment_id not in self._removed:
                self._picked.append(augment_id)

    def replace_augments(self, ids: tuple[int, ...], *, game_generation: int | None = None,
                         match_id: str | None = None) -> PersonalMatchRecord | None:
        """仅接受由活跃快照签发的局次和 ID。延迟结算更正不能改变新局。"""
        if any(type(ident) is not int or ident <= 0 for ident in ids):
            raise ValueError("海克斯 ID 必须为正整数")
        with self._writes:
            if self._writes_paused or self._phase == "Disconnected" or not match_id or game_generation is None:
                return None
            stale = game_generation != self._generation
            if stale:
                if (game_generation, match_id) != self._last_settlement:
                    return None
            elif (self._phase not in _GAME + _SETTLEMENT
                  or match_id not in (self._game_id, self._pending_id)):
                return None
            if stale or self._record:
                target = match_id if stale else self._game_id
                if self.store is None or not self.store.update_match_augments(target, ids):
                    return None
                updated = self.store.get_match(target)
                if stale:
                    return updated
                self._record = updated
            self._removed.update(self._picked)
            self._removed.difference_update(ids)
            self._picked = list(dict.fromkeys(ids))
            return self._record

    def _snapshot(self, phase: Phase, **kwargs) -> MatchSnapshot:
        match_id = ""
        if phase in ("InProgress", "EndOfGame"):
            # 旧版 Live 可能到结算才提供 gameId。临时 ID 只绑定当前局次，永不作为数据库键。
            if not self._game_id:
                self._pending_id = f"pending:{self._generation}"
            match_id = self._game_id or self._pending_id
        return MatchSnapshot(
            phase, picked_augment_ids=tuple(self._picked), game_mode=self._mode,
            game_generation=self._generation, lcu_connected=self._lcu_connected,
            client_window_detected=self._client_window, match_id=match_id,
            summoner_name=self._summoner_name, **kwargs,
        )

    def _changed_game(self, live: LiveMatchState | None, mode: str, ident: str) -> bool:
        if mode and self._mode and mode != self._mode:
            return True
        if ident and self._game_id and ident != self._game_id:
            return True
        if live is None:
            return False
        old = self._last_live
        return old is not None and (
            live.player.hero_id != old.player.hero_id
            or live.elapsed_seconds + 2 < old.elapsed_seconds
        )

    def poll_once(self) -> MatchSnapshot:
        # 发现进程、读窗口、调用 LCU / 2999 都在锁外。手工更正不等待任何网络调用。
        phase = self.lcu.get_gameflow_phase() or None
        connected = phase is not None
        self._client_window = window_tracker.find_lol_client_window() is not None
        live = selection = data = summoner = None
        mode = ident = ""
        received = False
        if phase in _GAME or phase in (None, "None"):
            # 字符串 "None" 仅说明 LCU 暂未报告开局，最小化游戏仍有 2999 接口。
            live = self.live.poll_once()
            mode = live.game_mode if live else getattr(self.live, "observed_mode", "")
            ident = live.game_id if live else getattr(self.live, "observed_game_id", "")
            received = bool(live or mode or getattr(self.live, "received_data", False))
            if phase in (None, "None"):
                if received or window_tracker.find_lol_game_window():
                    phase = "InProgress"
                elif phase == "None":
                    recent_game = self._phase in _GAME and self._can_reuse_live()
                    phase = "InProgress" if recent_game else "Lobby"
                else:
                    phase = "Disconnected"
        if phase == "ChampSelect":
            selection = self.lcu.get_champ_select_session()
        if phase == "EndOfGame":
            data = self.lcu.get_eog_stats()
            if data and data.get("teams") and not data.get("localPlayer"):
                summoner = self.lcu.get_current_summoner() or {}
        if phase not in _GAME + _SETTLEMENT and phase != "Disconnected":
            # 同一客户端可直接切号，保持同一阶段、同一套认证信息。以最新身份为准。
            summoner = self.lcu.get_current_summoner() or {}
        credentials = getattr(self.lcu, "credential_generation", 0)
        with self._writes:
            if self._writes_paused:
                return MatchSnapshot("Disconnected", game_generation=self._generation)
            self._lcu_connected = connected
            if credentials != self._credential_generation or not connected:
                self._credential_generation = credentials
                self._summoner_name = ""
            if summoner is not None:
                self._summoner_name = summoner_name(summoner)
            previous, self._phase = self._phase, phase
            if phase == "Disconnected":
                # 断线仅保留未结算的本局选择，撤销所有已结算对局的写入绑定。
                if self._record:
                    self._reset()
                self._last_settlement = None
                return self._snapshot("Disconnected")
            if phase in _SETTLEMENT:
                if data:
                    self._record = self._save_result(data, summoner or {})
                    if self._record:
                        self._picked = list(self._record.player.augment_ids)
                return self._snapshot("EndOfGame", record=self._record)
            if phase in _GAME:
                return self._advance_game(previous, phase, live, mode, ident, received)
            if previous != phase:
                self._reset()
            if phase == "ChampSelect":
                return self._snapshot("ChampSelect", champ_select=selection)
            return self._snapshot("Lobby")

    def _can_reuse_live(self) -> bool:
        return (self._last_live is not None and not self._unconfirmed
                and monotonic() - self._live_at <= _LIVE_GRACE_SECONDS)

    def _advance_game(self, previous, phase, live, mode, ident, received) -> MatchSnapshot:
        # 窗口先出现、随后 LCU 才报告 GameStart，仍属同一次加载。
        already_loading = previous == "InProgress" and self._last_live is None and not self._mode
        if (previous in ("Lobby", "ChampSelect", *_SETTLEMENT)
                or (phase == "GameStart" and previous != phase and not already_loading)
                or self._changed_game(live, mode, ident)):
            self._reset()
        self._mode = mode or self._mode
        self._game_id = ident or self._game_id
        if live:
            self._unconfirmed = False
            self._live_at = monotonic()
            self._summoner_name = live.player.summoner_name or self._summoner_name
            for aid in live.player.augment_ids:
                self.record_augment(aid)
            self._last_live = replace(live, game_mode=self._mode, game_id=self._game_id,
                                      player=replace(live.player, augment_ids=tuple(self._picked)))
            return self._snapshot("InProgress", live_match=self._last_live)
        if not received and self._can_reuse_live():
            # 短暂超时可沿用本局已确认英雄，但绝不重新推送旧候选。
            cached = replace(self._last_live, offered_augments=(),
                             player=replace(self._last_live.player, augment_ids=tuple(self._picked)))
            return self._snapshot("InProgress", live_match=cached, live_stale=True)
        # 已收到数据却无法唯一确认本机玩家，或数据已长期中断，均需重新确认身份。
        self._unconfirmed = self._unconfirmed or received or self._last_live is not None
        if self._unconfirmed:
            self._summoner_name = ""
        return self._snapshot("InProgress", is_loading=not self._unconfirmed,
                              identity_unconfirmed=self._unconfirmed)

    def _save_result(self, data: dict, summoner: dict) -> PersonalMatchRecord | None:
        match_id = game_id(data)
        if not match_id or (self._record and match_id == self._record.match_id):
            return self._record
        if self._game_id and self._game_id != match_id:
            if self._last_live and self._last_live.game_id and not self._record:
                # LCU 可能暂时仍在返回上局结算，不把本局已选写入旧局。
                return None
            self._reset()
        self._game_id = match_id
        # 任一来源明确识别出其他模式时，不受另一端缺失模式信息影响。
        if not is_other_mode(self._mode):
            self._mode = game_mode(data) or self._mode
        if self.store is None or is_other_mode(self._mode):
            return None

        row, team = _local_result(data, summoner)
        stats = row.get("stats")
        if not isinstance(stats, dict):
            stats = {}
        # 部分版本败场仅有 LOSE=1，缺少 WIN 字段本身不能作为败场依据。
        won = _won(stats.get("WIN"), False if integer(stats.get("LOSE")) == 1 else None,
                   row.get("win"), row.get("won"), team.get("isWinningTeam"),
                   team.get("win"), data.get("won"), data.get("win"))
        live = self._last_live
        previous = live.player if live else LivePlayerState(0)
        hero_id = integer(row.get("championId") or row.get("heroId") or row.get("hero_id")
                          or data.get("championId")) or previous.hero_id
        if won is None or hero_id <= 0 or (live and previous.hero_id != hero_id):
            return self.store.get_match(match_id)

        items = read_ids(row.get("items", row.get("itemIds", row.get("item_ids"))), "itemId")
        if not items:
            items = read_ids([stats.get(f"ITEM{i}") for i in range(7)], "itemId")
        augments = read_ids(row.get("augmentIds", row.get("augments", row.get("augment_ids"))), "augmentId")
        augments += read_ids([stats.get(f"PLAYER_AUGMENT_{i}") for i in range(1, 7)], "augmentId")
        augments = [ident for ident in augments if ident not in self._removed]
        player = LivePlayerState(
            hero_id=hero_id, summoner_name=str(row.get("summonerName") or previous.summoner_name),
            level=max(1, integer(stats.get("LEVEL", row.get("level")), previous.level)),
            kills=max(0, integer(stats.get("CHAMPIONS_KILLED", stats.get("KILLS", row.get("kills"))), previous.kills)),
            deaths=max(0, integer(stats.get("NUM_DEATHS", stats.get("DEATHS", row.get("deaths"))), previous.deaths)),
            assists=max(0, integer(stats.get("ASSISTS", row.get("assists")), previous.assists)),
            item_ids=items or previous.item_ids,
            augment_ids=tuple(dict.fromkeys((*self._picked, *augments))),
        )
        duration = data.get("gameLength") or data.get("gameDuration") or data.get("duration_seconds")
        record = PersonalMatchRecord(
            match_id=match_id, played_at=datetime.now(UTC),
            patch=str(data.get("patch") or data.get("gameVersion") or self.repo.meta.patch),
            player=player, won=won, band=self.repo.band,
            duration_seconds=max(0, integer(duration, int(live.elapsed_seconds) if live else 0)),
        )
        # 结算与手工导入可并发。以数据库唯一约束决定是否新增，再展示实际保存的记录。
        self.store.insert_if_absent(record)
        return self.store.get_match(match_id)
