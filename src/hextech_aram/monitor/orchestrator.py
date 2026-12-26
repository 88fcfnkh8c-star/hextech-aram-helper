"""按次轮询游戏流程。短暂断线保留已确认的选择，结算信息齐全后再入库。"""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal

from ..data.repository import DataRepository
from ..models import ChampSelectState, LiveMatchState, LivePlayerState, PersonalMatchRecord
from ..storage.match_store import MatchStore
from ._local import integer, read_ids, rows
from .lcu_client import LcuClient
from .live_client import LiveClientMonitor, game_id, game_mode, is_other_mode

Phase = Literal["Disconnected", "Lobby", "ChampSelect", "InProgress", "EndOfGame"]


@dataclass(frozen=True, slots=True)
class MatchSnapshot:
    phase: Phase
    champ_select: ChampSelectState | None = None
    live_match: LiveMatchState | None = None
    record: PersonalMatchRecord | None = None
    picked_augment_ids: tuple[int, ...] = ()
    game_mode: str = ""
    game_generation: int = 0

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
        self._reset()

    def _reset(self) -> None:
        self._generation += 1
        self._game_id = ""
        self._mode = ""
        self._picked: list[int] = []
        self._removed: set[int] = set()
        self._last_live: LiveMatchState | None = None
        self._record: PersonalMatchRecord | None = None

    def record_augment(self, augment_id: int) -> None:
        """手动选择和 OCR 确认共用此入口，不把尚未选择的候选项写入战绩。"""
        if type(augment_id) is not int or augment_id <= 0:
            raise ValueError("海克斯 ID 必须为正整数")
        if augment_id not in self._picked:
            self.replace_augments((*self._picked, augment_id))

    def replace_augments(self, ids: tuple[int, ...], *, game_generation: int | None = None,
                         match_id: str | None = None) -> PersonalMatchRecord | None:
        """轮询串行队列里的延迟更正只作用于操作时的对局。"""
        if any(type(ident) is not int or ident <= 0 for ident in ids):
            raise ValueError("海克斯 ID 必须为正整数")
        stale = game_generation is not None and game_generation != self._generation
        if stale and not match_id:
            return None
        current_id = self._record.match_id if self._record else None
        if target := match_id or current_id:
            if self.store is None or not self.store.update_match_augments(target, ids):
                return None
            updated = self.store.get_match(target)
            # 用户点击时界面仍停留在上一局结算页，轮询可能已移至大厅或下一局。
            if stale or target != current_id:
                return updated
            self._record = updated
        self._removed.update(self._picked)
        self._removed.difference_update(ids)
        self._picked = list(dict.fromkeys(ids))
        return self._record

    def _snapshot(self, phase: Phase, **kwargs) -> MatchSnapshot:
        return MatchSnapshot(phase, picked_augment_ids=tuple(self._picked),
                             game_mode=self._mode, game_generation=self._generation, **kwargs)

    def _changed_game(self, live: LiveMatchState | None, mode: str) -> bool:
        if mode and self._mode and mode != self._mode:
            return True
        if live is None:
            return False
        if live.game_id and self._game_id and live.game_id != self._game_id:
            return True
        old = self._last_live
        return old is not None and (
            live.player.hero_id != old.player.hero_id
            or live.elapsed_seconds + 2 < old.elapsed_seconds
        )

    def poll_once(self) -> MatchSnapshot:
        phase = self.lcu.get_gameflow_phase()
        previous_phase = self._phase
        if phase is not None:
            self._phase = phase
        if phase == "ChampSelect":
            if previous_phase != phase:
                self._reset()
            return self._snapshot("ChampSelect", champ_select=self.lcu.get_champ_select_session())
        if phase in ("WaitingForStats", "PreEndOfGame", "EndOfGame"):
            if phase == "EndOfGame":
                if data := self.lcu.get_eog_stats():
                    self._record = self._save_result(data)
                    if self._record:
                        self._picked = list(self._record.player.augment_ids)
            return self._snapshot("EndOfGame", record=self._record)
        if phase in ("InProgress", "GameStart", "Reconnect", None):
            # LCU 重启或暂时不可用时，本机游戏进程仍可能提供有效的局内快照。
            live = self.live.poll_once()
            mode = live.game_mode if live else getattr(self.live, "observed_mode", "")
            if phase is None and live is None and not mode:
                return self._snapshot("Disconnected")
            if (previous_phase in ("Lobby", "ChampSelect", "WaitingForStats", "PreEndOfGame", "EndOfGame")
                    or (phase == "GameStart" and previous_phase != phase)
                    or self._changed_game(live, mode)):
                self._reset()
            self._phase = phase or "InProgress"
            self._mode = mode or self._mode
            if live:
                self._game_id = live.game_id or self._game_id
                for ident in live.player.augment_ids:
                    if ident not in self._removed:
                        self.record_augment(ident)
                live = replace(live, game_mode=self._mode, game_id=self._game_id,
                               player=replace(live.player, augment_ids=tuple(self._picked)))
                self._last_live = live
            return self._snapshot("InProgress", live_match=live)
        if phase != previous_phase:
            self._reset()
        return self._snapshot("Lobby")

    def _save_result(self, data: dict) -> PersonalMatchRecord | None:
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

        summoner = {}
        if data.get("teams") and not data.get("localPlayer"):
            summoner = self.lcu.get_current_summoner() or {}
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
