"""按次轮询游戏流程。短暂断线保留已确认的选择，结算信息齐全后再入库。"""

from collections import OrderedDict, deque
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
from .live_client import LiveClientMonitor, _riot_id, game_id, game_mode, is_other_mode

Phase = Literal["Disconnected", "Lobby", "ChampSelect", "InProgress", "EndOfGame"]
_GAME = ("GameStart", "InProgress", "Reconnect")
_SETTLEMENT = ("WaitingForStats", "PreEndOfGame", "EndOfGame")
_LIVE_GRACE_SECONDS = 6.0
_SETTLEMENT_HISTORY_SIZE = 16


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


def _same_player(left: str, right: str) -> bool:
    # 旧版摘要可能只有游戏名，两端都提供标签时必须连同标签一起核对。
    a, _, tag_a = left.strip().casefold().partition("#")
    b, _, tag_b = right.strip().casefold().partition("#")
    return not a or not b or (a == b and (not tag_a or not tag_b or tag_a == tag_b))


def _confirmed_name(previous: str, current: str) -> str:
    """仅在核对为同一玩家后合并，旧版接口漏报标签时保留完整 Riot ID。"""
    if previous.partition("#")[2] and not current.partition("#")[2]:
        return previous
    return current or previous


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
        # 去重与手工更正绑定独立。未启用战绩库、非大乱斗或断线后仍须识别上局结算。
        self._recent_results: deque[str] = deque(maxlen=_SETTLEMENT_HISTORY_SIZE)
        self._pending_non_aram_modes: OrderedDict[str, str] = OrderedDict()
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
        self._interrupted = False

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
            picked = tuple(self._picked)
            live = snapshot.live_match
            if live and live.player.augment_ids != picked:
                live = replace(live, player=replace(live.player, augment_ids=picked))
            return replace(snapshot, live_match=live, picked_augment_ids=picked, record=self._record)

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
        """沿用原有接口，仅在更正已保存的战绩时返回记录。"""
        _, record = self.try_replace_augments(ids, game_generation=game_generation, match_id=match_id)
        return record

    def try_replace_augments(self, ids: tuple[int, ...], *, game_generation: int | None,
                             match_id: str | None) -> tuple[bool, PersonalMatchRecord | None]:
        """在写锁内确认本次更正是否生效。局内更正成功时尚无战绩可返回。"""
        if any(type(ident) is not int or ident <= 0 for ident in ids):
            raise ValueError("海克斯 ID 必须为正整数")
        with self._writes:
            if self._writes_paused or not match_id or game_generation is None:
                return False, None
            stale = game_generation != self._generation
            if stale:
                if (game_generation, match_id) != self._last_settlement:
                    return False, None
            elif ((self._phase not in _GAME + _SETTLEMENT and not self._interrupted)
                  or (self._unconfirmed and self._phase not in _SETTLEMENT)
                  or match_id not in (self._game_id, self._pending_id)):
                return False, None
            if stale or self._record:
                target = match_id if stale else self._game_id
                if self.store is None or not self.store.update_match_augments(target, ids):
                    return False, None
                updated = self.store.get_match(target)
                if updated is None:
                    return False, None
                if stale:
                    return True, updated
                self._record = updated
            self._removed.update(self._picked)
            self._removed.difference_update(ids)
            self._picked = list(dict.fromkeys(ids))
            return True, self._record

    def _snapshot(self, phase: Phase, **kwargs) -> MatchSnapshot:
        match_id = ""
        if phase in ("InProgress", "EndOfGame") or self._interrupted:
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

    def _elapsed(self, live: LiveMatchState) -> float:
        # 旧版接口会漏报计时。只在同局沿用上次有效值，显式零秒仍可识别回拨。
        if self._last_live and not getattr(self.live, "game_time_known", True):
            return self._last_live.elapsed_seconds
        return live.elapsed_seconds

    def _changed_game(self, live: LiveMatchState | None, mode: str, ident: str) -> bool:
        # 大乱斗可能交替上报队列别名、模式名或本地化名称。快照仍保留原始模式。
        if (mode and self._mode and mode != self._mode
                and (is_other_mode(mode) or is_other_mode(self._mode))):
            return True
        if ident and self._game_id and ident != self._game_id:
            return True
        if live is None:
            return False
        old = self._last_live
        return old is not None and (
            live.player.hero_id != old.player.hero_id
            or not _same_player(live.player.summoner_name, old.player.summoner_name)
            or self._elapsed(live) + 2 < old.elapsed_seconds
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
                    recent_game = (self._phase in _GAME or self._interrupted) and self._can_reuse_live()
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
                # 仅延续局内断线前签发的绑定，允许更正同一局，绝不恢复历史结算的写入权。
                if self._record:
                    self._reset()
                if previous != "Disconnected":
                    self._interrupted = previous in _GAME
                self._last_settlement = None
                return self._snapshot("Disconnected", identity_unconfirmed=self._unconfirmed)
            self._interrupted = False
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
        same_reconnect = previous == "Disconnected" and ident and ident == self._game_id
        if (previous in ("Lobby", "ChampSelect", *_SETTLEMENT)
                or (phase == "GameStart" and previous != phase and not already_loading and not same_reconnect)
                or self._changed_game(live, mode, ident)):
            self._reset()
        self._mode = mode or self._mode
        self._game_id = ident or self._game_id
        if live:
            self._unconfirmed = False
            self._live_at = monotonic()
            previous_name = self._last_live.player.summoner_name if self._last_live else ""
            name = _confirmed_name(previous_name, live.player.summoner_name)
            self._summoner_name = name or self._summoner_name
            for aid in live.player.augment_ids:
                self.record_augment(aid)
            player = replace(live.player, summoner_name=name, augment_ids=tuple(self._picked))
            self._last_live = replace(live, game_mode=self._mode, game_id=self._game_id,
                                      elapsed_seconds=self._elapsed(live), player=player)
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
        if not match_id or match_id in self._recent_results:
            return self._record
        # 非大乱斗和未启用战绩库的对局也会完成结算。只有仍待结算的已知局号才排斥其他 ID。
        settled = self._game_id in self._recent_results
        if not settled and self._game_id and self._game_id != match_id:
            return None

        row, team = _local_result(data, summoner)
        stats = row.get("stats")
        if not isinstance(stats, dict):
            stats = {}
        # 部分版本败场仅有 LOSE=1，缺少 WIN 字段本身不能作为败场依据。
        won = _won(stats.get("WIN"), False if integer(stats.get("LOSE")) == 1 else None,
                   row.get("win"), row.get("won"), team.get("isWinningTeam"),
                   team.get("win"), data.get("won"), data.get("win"))
        # 两次轮询之间可能错过整场游戏。连续结算必须独立提供完整信息，
        # 不能用前一局的英雄、时长或选择补齐，也不能切回已存的历史记录。
        live = None if settled else self._last_live
        previous = live.player if live else LivePlayerState(0)
        hero_id = integer(row.get("championId") or row.get("heroId") or row.get("hero_id")
                          or data.get("championId")) or previous.hero_id
        name = _riot_id(row)
        if ((live and previous.hero_id != hero_id)
                or not _same_player(previous.summoner_name, name)
                or any(row.get(key) and summoner.get(key) and str(row[key]) != str(summoner[key])
                       for key in ("puuid", "summonerId"))):
            return self._record
        name = _confirmed_name(previous.summoner_name, name)
        incomplete = won is None or hero_id <= 0
        summary_mode = game_mode(data)
        # Live 未提供局号时，残缺摘要只能为自己的 ID 保留模式，不能认领当前局。
        if incomplete and is_other_mode(summary_mode):
            self._pending_non_aram_modes[match_id] = summary_mode
            if len(self._pending_non_aram_modes) > _SETTLEMENT_HISTORY_SIZE:
                self._pending_non_aram_modes.popitem(last=False)
        if settled:
            if (incomplete
                    or (self._record and not _same_player(self._record.player.summoner_name, name))
                    or (self.store and self.store.get_match(match_id))):
                return self._record
            self._reset()

        # 任一来源明确识别出其他模式时，不受另一端缺失模式信息影响。
        summary_mode = self._pending_non_aram_modes.get(match_id, summary_mode)
        mode = self._mode if is_other_mode(self._mode) else summary_mode or self._mode
        record = None
        if self.store is not None and not is_other_mode(mode):
            # 断线会撤销上局的更正绑定。未确认 ID 的新局仍不可认领库中已有的历史战绩。
            if self._pending_id and not self._game_id and self.store.get_match(match_id):
                return None
            if not incomplete:
                player = replace(previous, hero_id=hero_id, summoner_name=name)
                self.store.insert_if_absent(self._make_record(match_id, data, row, stats, player, won))
            # 手工导入可与结算并发。按实际保存的记录再次核对，避免用异局数据覆盖本局选择。
            record = self.store.get_match(match_id)
            if (not record or (hero_id and record.player.hero_id != hero_id)
                    or not _same_player(name, record.player.summoner_name)
                    or not _same_player(previous.summoner_name, record.player.summoner_name)):
                return None
        if not record and incomplete:
            # 仅已确认的本局可沿用不完整摘要中的模式，避免旧摘要污染待确认的新局。
            if match_id == self._game_id and is_other_mode(mode):
                self._mode = mode
            return None
        self._mode = mode
        self._game_id = match_id
        self._pending_non_aram_modes.pop(match_id, None)
        self._recent_results.append(match_id)
        return record

    def _make_record(self, match_id: str, data: dict, row: dict, stats: dict,
                     previous: LivePlayerState, won: bool) -> PersonalMatchRecord:
        items = read_ids(row.get("items", row.get("itemIds", row.get("item_ids"))), "itemId")
        if not items:
            items = read_ids([stats.get(f"ITEM{i}") for i in range(7)], "itemId")
        augments = read_ids(row.get("augmentIds", row.get("augments", row.get("augment_ids"))), "augmentId")
        augments += read_ids([stats.get(f"PLAYER_AUGMENT_{i}") for i in range(1, 7)], "augmentId")
        augments = [ident for ident in augments if ident not in self._removed]
        player = LivePlayerState(
            hero_id=previous.hero_id, summoner_name=previous.summoner_name,
            level=max(1, integer(stats.get("LEVEL", row.get("level")), previous.level)),
            kills=max(0, integer(stats.get("CHAMPIONS_KILLED", stats.get("KILLS", row.get("kills"))), previous.kills)),
            deaths=max(0, integer(stats.get("NUM_DEATHS", stats.get("DEATHS", row.get("deaths"))), previous.deaths)),
            assists=max(0, integer(stats.get("ASSISTS", row.get("assists")), previous.assists)),
            item_ids=items or previous.item_ids,
            augment_ids=tuple(dict.fromkeys((*self._picked, *augments))),
        )
        duration = data.get("gameLength") or data.get("gameDuration") or data.get("duration_seconds")
        live = self._last_live
        return PersonalMatchRecord(
            match_id=match_id, played_at=datetime.now(UTC),
            patch=str(data.get("patch") or data.get("gameVersion") or self.repo.meta.patch),
            player=player, won=won, band=self.repo.band,
            duration_seconds=max(0, integer(duration, int(live.elapsed_seconds) if live else 0)),
        )
