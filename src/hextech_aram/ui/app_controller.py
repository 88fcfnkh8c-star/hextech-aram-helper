"""桌面端共享状态。所有视图（含浮窗）订阅同一份主线程状态。"""

import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sqlite3 import DatabaseError
from time import monotonic
from typing import Literal, get_args

import requests
from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal
from PySide6.QtGui import QGuiApplication

from ..config import (
    APP_DIR, DB_PATH, DEFAULT_CARD_TITLE_REGIONS, DEFAULT_OCR_REGIONS, FROZEN, ICON_CACHE_DIR,
    SETTINGS_PATH, AppSettings, CloseAction, DataMirror,
    HUD_CHOICES, HUD_SWITCHES, UPDATE_CHECK_MINUTES_RANGE, VISIBILITY_SETTINGS, normalize_data_url,
    normalize_update_source, peek_key_code,
)
from ..data.icons import IconCache
from ..data.repository import DataRepository
from ..data.sync_service import SyncService
from ..engine import DemoSimulator, Recommender
from ..models import BuildAdvice, BuildRoute, LiveMatchState, LivePlayerState
from ..monitor import LcuClient, LiveClientMonitor, MatchOrchestrator, MatchSnapshot
from ..monitor.window_tracker import (
    find_lol_game_window, is_assistant_foreground, is_game_foreground, is_usable_game_window,
)
from ..ocr import AugmentMatch, WinRtOcrEngine
from ..storage import MatchStore
from ..updater import (
    AppUpdater, ReleaseInfo, UpdateError, is_newer_version, launch_updater_script, local_update_checksum,
)
from .augment_copy import recognition_feedback
from .hotkeys import GlobalHotkeys
from .tasks import BackgroundTasks, diagnostic_checks, recognize_cards, rematch_cards

CandidateOrigin = Literal["manual", "f8", "hud", "legacy", "live"]


class AppController(QObject):
    mode_changed = Signal()
    phase_changed = Signal()
    connection_changed = Signal()
    diagnostics_progress = Signal(object)
    diagnostics_ready = Signal(object)
    hero_changed = Signal()
    select_changed = Signal()
    live_changed = Signal()
    recommendations_changed = Signal()
    offer_consumed = Signal()
    picks_changed = Signal()
    history_changed = Signal()
    data_changed = Signal()
    band_changed = Signal()
    strategy_changed = Signal()
    settings_changed = Signal()
    hotkey_error_changed = Signal(str)
    sync_busy_changed = Signal()
    sync_progress = Signal(int, int, str)
    update_available = Signal(object)
    update_busy_changed = Signal()
    update_progress = Signal(int, int, str)
    update_status_changed = Signal(str)
    update_downloaded = Signal(object)
    ocr_busy_changed = Signal()
    ocr_finished = Signal(object)
    ocr_failed = Signal()
    ocr_error = Signal(str)
    capturing = Signal(bool)
    icon_ready = Signal(str, int, str)
    notice = Signal(str)
    navigate = Signal(int)
    calibrate_requested = Signal()
    toggle_overlay = Signal()
    hide_all_requested = Signal()
    game_visibility_changed = Signal(bool)
    show_overlay_requested = Signal()
    open_main = Signal()
    quit_requested = Signal()

    def __init__(self, repo=None, *, settings=None, settings_path=SETTINGS_PATH,
                 db_path=DB_PATH, icon_dir=ICON_CACHE_DIR, offline=False, demo=None,
                 seed=None, parent=None):
        super().__init__(parent)
        self.settings_path = Path(settings_path)
        self.settings = settings or AppSettings.load(settings_path)
        self.settings.resolve_peek_hotkey()
        self.settings.overlay_opacity = max(.30, self.settings.overlay_opacity)
        self.repo = repo or DataRepository(offline=offline, band=self.settings.band)
        self.offline = offline or self.repo.offline
        self.repo.set_band(self.settings.band)
        self.store_error = ""
        try:
            self.store = MatchStore(db_path)
        except (DatabaseError, OSError) as exc:
            self.store = None
            self.store_error = (
                "个人战绩库损坏或无法打开，本次已停用战绩读写和自动记录。其他功能仍可使用。\n"
                f"原库已保留在 {db_path}。\n"
                "请先退出助手，备份原库和同名附属文件，再恢复有效备份。"
                "也可移走这些文件后重启，创建新库并导入战绩 JSON。\n"
                f"详细原因：{exc}"
            )
        self.recommender = Recommender(self.repo)
        self.simulator = DemoSimulator(self.repo, seed=seed)
        self.orchestrator = MatchOrchestrator(
            self.repo, self.store, LcuClient(), LiveClientMonitor(self.repo))
        self.ocr = WinRtOcrEngine()
        self.tasks = BackgroundTasks(self)
        self.icons = IconCache(icon_dir, offline=self.offline, stopping=self.tasks.stopping)
        self._icon_paths = {}
        self._icon_retry = {}
        self._icon_pending = set()
        self._icon_generation = 0
        self._warmup_attempted = set()
        self._icon_warmup_timer = QTimer(self, interval=4000, singleShot=True)
        self._icon_warmup_timer.timeout.connect(self._warm_augment_icons)
        self.sync_service = SyncService(self.repo.cache_dir, session=requests.Session(), timeout=8,
                                        stopping=self.tasks.stopping)
        self.sync_silent = False
        self.updater = AppUpdater(timeout=8)
        self.available_update: ReleaseInfo | None = None
        self._pending_update: ReleaseInfo | None = None
        self._notified_versions: set[str] = set()
        self.phase_changed.connect(self._notify_pending_update)
        self.update_busy = False
        self._launching_update = False
        self.update_status = ""
        self._startup_timer = QTimer(self, interval=3000, singleShot=True)
        self._startup_timer.timeout.connect(self._startup_checks)
        self._update_timer = QTimer(self)
        self._update_timer.timeout.connect(self._auto_check_update)
        self.hotkeys = GlobalHotkeys(self.request_ocr, self.toggle_overlay.emit, self.hide_all_requested.emit)
        self.hotkey_error = ""
        self.main_window_hidden = False
        self.hud_paused = False
        self._ocr_overlay_pending = self._ocr_manual = False
        self.in_game = False
        self._disconnected_polls = 0
        self._auto_hidden = False
        self._started = self.closed = self._poll_busy = self.sync_busy = self.ocr_busy = False
        self._mode_generation = self._candidate_generation = self._pick_generation = 0
        self._poll_timer = QTimer(self, interval=1700)
        self._poll_timer.timeout.connect(self._poll)
        self._auto_timer = QTimer(self, interval=5100)
        self._auto_timer.timeout.connect(self._auto_ocr)
        self.hero_id = self.repo.list_heroes()[0].hero_id
        self.phase = "Disconnected"
        self.is_loading = self.client_window_detected = self.lcu_connected = False
        self.identity_unconfirmed = self.live_stale = False
        self._match_id = ""
        self.diagnostics_busy = False
        self.summoner_name = ""
        self._game_generation = 0
        self.game_mode = ""
        self.is_other_mode = False
        self.champ_select = self.live_match = self.last_record = None
        self.champ_advice = self.build_advice = None
        self._pinned_route: BuildRoute | None = None
        self.picked_ids = ()
        self._consumed_offer = frozenset()
        self._store_offer((), None)
        self.recommendations = []
        self._real_picks = ()
        self._real_hero = self.hero_id
        self.calibrating = False
        self.demo = bool(demo)
        if self.demo:
            self.demo_select()
        QCoreApplication.instance().aboutToQuit.connect(self.shutdown)

    @property
    def matcher(self):
        return self.repo.snapshot.matcher

    @property
    def connection_text(self):
        if self.demo:
            return "演练模式中（已暂停真实游戏监控）"
        if self.is_loading or self.phase == "GameStart":
            state = "检测到游戏窗口，正在加载对局…" if not self.lcu_connected else "正在加载对局…"
        elif self.identity_unconfirmed:
            state = "本机玩家身份未确认，已暂停推荐"
        elif self.live_stale:
            state = "局内数据暂时中断，沿用本局英雄"
        elif self.phase == "InProgress":
            state = "已进入对局" if self.live_match else "正在读取局内战况…"
        elif self.lcu_connected or self.phase != "Disconnected":
            state = "已连接英雄联盟"
        elif self.client_window_detected:
            return "检测到客户端启动中…"
        else:
            return "等待 LOL 客户端"
        return f"{state} · {self.summoner_name}" if self.summoner_name else state

    @property
    def recording_disabled(self):
        if self.store is None:
            return "战绩库不可用，已停用个人战绩"
        if self.is_other_mode:
            return f"{self.game_mode} · 非大乱斗，不自动记录"
        return ""

    def start(self, *, register_hotkeys=True):
        if self._started or self.closed:
            return
        self._started = True
        self.hotkeys.enabled = register_hotkeys
        if register_hotkeys:
            s = self.settings
            error = self._reload_hotkeys(s.ocr_hotkey, s.overlay_hotkey, s.hide_hotkey)
            if error:
                self.notice.emit(error)
            # 快速启动/关闭测试不注册全局热键，也不发起额外的网络请求。
            if not self.offline:
                self._icon_warmup_timer.start()
        if not self.demo:
            self._start_monitoring()

    def _start_monitoring(self):
        self._start_polling()
        if not self.offline:
            self._startup_timer.start()
            self._schedule_update_checks()

    def _startup_checks(self):
        if self.closed or self.offline or self.demo:
            return
        if self.settings.auto_sync_data and self._sync_due():
            self._data_job("同步", silent=True)
        self._auto_check_update()

    def _auto_update_enabled(self):
        return (not self.closed and not self.offline and not self.demo
                and self.settings.auto_check_app_update and bool(self.settings.update_source))

    def _schedule_update_checks(self):
        if self._started and self._auto_update_enabled():
            self._update_timer.start(self.settings.app_update_check_minutes * 60_000)
        else:
            self._update_timer.stop()

    def _auto_check_update(self):
        if self._auto_update_enabled():
            self.check_app_update(silent=True)

    def _sync_due(self):
        if self.repo.using_fallback:
            return True
        try:
            last = datetime.fromisoformat(self.settings.last_data_sync_at).astimezone(timezone.utc)
        except (ValueError, TypeError, OverflowError, OSError):
            return True
        elapsed = datetime.now(timezone.utc) - last
        return elapsed < timedelta(0) or elapsed >= timedelta(hours=self.settings.auto_sync_interval_hours)

    def _start_polling(self):
        self._poll_timer.start()
        self._auto_timer.start()
        self._poll()

    def refresh_diagnostics(self):
        if self.closed or self.diagnostics_busy:
            return
        self.diagnostics_busy = True
        checks = diagnostic_checks(self.repo, self.ocr)
        rows = {}

        def done(key, result, error):
            rows[key] = (False, "检测失败，请重试") if error else result
            # 窗口与接口的完成顺序不固定。看到对应窗口后，未连接应提示排查。
            game = rows.get("game", (None,))[0]
            if game and "live" in rows and rows["live"][0] is None:
                rows["live"] = False, "尚未就绪，可能正在加载"
            if (game or rows.get("client", (None,))[0]) and "lcu" in rows and rows["lcu"][0] is None:
                rows["lcu"] = False, rows["lcu"][1]
            if len(rows) == len(checks):
                self.diagnostics_busy = False
                self.diagnostics_ready.emit(rows)
            else:
                self.diagnostics_progress.emit(rows.copy())

        for key, check in checks.items():
            self.tasks.submit("diagnostics", check, lambda result, error, k=key: done(k, result, error))

    def _poll(self):
        if self.closed or self.demo or self._poll_busy or self._launching_update:
            return
        self._poll_busy = True
        mode, picks = self._mode_generation, self._pick_generation

        def done(snapshot, error):
            self._poll_busy = False
            # 更新脚本就绪前暂停写库，不能把此时返回的占位快照当成断线。
            if self._launching_update:
                return
            if mode != self._mode_generation:
                if not self.demo:
                    self._poll()
                return
            if error:
                self.notice.emit(f"读取对局失败，稍后重试。{error}")
                return
            # 接口读取或结果排队期间，用户可能已更正结算。取同步提交后的选择和记录。
            if picks != self._pick_generation and snapshot.game_generation == self._game_generation:
                snapshot = self.orchestrator.reconcile_picks(snapshot)
            self._apply_snapshot(snapshot)

        self.tasks.submit("poll", self.orchestrator.poll_once, done)

    def _apply_snapshot(self, snapshot: MatchSnapshot):
        phase, selection, live = snapshot.phase, snapshot.champ_select, snapshot.live_match
        old_connection = self.connection_text
        phase_changed = self.phase != phase
        loading_changed = (self.is_loading != snapshot.is_loading
                           or self.identity_unconfirmed != snapshot.identity_unconfirmed)
        self.is_loading = snapshot.is_loading
        self.identity_unconfirmed = snapshot.identity_unconfirmed
        self.live_stale = snapshot.live_stale
        self._match_id = ""
        if phase == "EndOfGame":
            self._match_id = snapshot.record.match_id if snapshot.record else snapshot.match_id
        elif phase in ("InProgress", "Disconnected"):
            self._match_id = snapshot.match_id or (live.game_id if live else "")
        if self.identity_unconfirmed:
            live = None
        self.client_window_detected = snapshot.client_window_detected
        self.lcu_connected = snapshot.lcu_connected
        self.summoner_name = snapshot.summoner_name
        mode = snapshot.game_mode or (live.game_mode if live else "")
        mode_changed = self.game_mode != mode
        self.game_mode = mode
        self.is_other_mode = snapshot.is_other_mode
        new_game = not self.demo and snapshot.game_generation != self._game_generation
        if live and self.live_match:
            old = self.live_match
            new_game = (new_game or live.player.hero_id != old.player.hero_id
                        or live.elapsed_seconds + 2 < old.elapsed_seconds
                        or (live.game_id and old.game_id and live.game_id != old.game_id))
        if not self.demo:
            self._game_generation = snapshot.game_generation
        if loading_changed:
            self._candidate_generation += 1
        if new_game or (phase_changed and phase in ("Lobby", "ChampSelect", "EndOfGame")):
            self._pinned_route = None
            self._consumed_offer = frozenset()
            self.set_candidates(())
        elif loading_changed and self.candidate_origin not in (None, "manual"):
            self._store_offer((), None)
        previous = self.last_record
        self.phase, self.last_record = phase, snapshot.record if phase == "EndOfGame" else None
        old_hero = (self.champ_select.hero_id if self.champ_select else
                    self.live_match.player.hero_id if self.live_match else None)
        select_changed = selection != self.champ_select
        live_changed = live != self.live_match
        self.champ_select, self.live_match = selection, live
        hero_id = selection.hero_id if selection else live.player.hero_id if live else None
        if hero_id and (self.demo or hero_id != old_hero or phase_changed):
            self.set_hero(hero_id)
        picks = snapshot.picked_augment_ids
        if live and live.player.augment_ids:
            picks = tuple(dict.fromkeys((*picks, *live.player.augment_ids)))
        changed = self._set_picks(picks)
        if loading_changed and not changed:
            self._rank()
        if select_changed or phase_changed:
            self._refresh_select()
        if not changed and (new_game or live_changed or phase_changed or loading_changed
                            or mode_changed or previous != self.last_record):
            self._refresh_live()
        if live and live.offered_augments and self.candidate_origin != "manual":
            offer = self._matches_for_ids(live.offered_augments)
            if (any(m.recognized for m in offer) and offer != self.candidate_slots
                    and not self.offer_was_consumed(offer)):
                self.set_candidate_matches(offer, origin="live")
        if phase_changed or mode_changed or loading_changed:
            self.phase_changed.emit()
        elif old_connection != self.connection_text:
            self.connection_changed.emit()
        if not self.demo:
            self._update_game_visibility()
        if not self.demo and self.last_record and previous != self.last_record:
            self.history_changed.emit()
            self.notice.emit("对局已结算，战绩已记录")

    def _update_game_visibility(self):
        # 开局与局内属于同一场游戏。短暂断线时保留状态，避免重连后再次隐藏。
        self._disconnected_polls = self._disconnected_polls + 1 if self.phase == "Disconnected" else 0
        if self.phase == "Disconnected" and self._disconnected_polls < 2:
            return
        if self.phase in ("GameStart", "InProgress"):
            if self.in_game:
                return
            self.in_game = True
            # 入局前已手动隐藏时仍需收起浮窗，结算时保留主窗原有的隐藏状态。
            self._auto_hidden = self.settings.hide_main_on_game_start and not self.main_window_hidden
            if self.settings.hide_main_on_game_start:
                self.game_visibility_changed.emit(True)
            if self.settings.show_overlay_on_game_start:
                self.show_overlay_requested.emit()
        elif self.phase in ("EndOfGame", "ChampSelect", "Lobby", "Disconnected"):
            self.in_game = False
            restore = self._auto_hidden and (self.phase == "Disconnected" or self.settings.restore_main_on_game_end)
            self._auto_hidden = False
            if restore:
                self.game_visibility_changed.emit(False)

    def _refresh_select(self):
        self.champ_advice = (self.recommender.recommend_champ_select(self.champ_select)
                             if self.champ_select else None)
        self.select_changed.emit()

    @property
    def selected_build_index(self) -> int | None:
        return self._pinned_route.index if self._pinned_route else None

    def recommend_current_build(self) -> BuildAdvice:
        """按本局固定方案或自动推荐出装，尚无实战快照时预览当前英雄。"""
        match = self.live_match or LiveMatchState(LivePlayerState(self.hero_id, augment_ids=self.picked_ids))
        return self.recommender.recommend_live_build(match, route_index=self.selected_build_index)

    def _refresh_live(self):
        if self.live_match and self.live_match.player.augment_ids != self.picked_ids:
            player = replace(self.live_match.player, augment_ids=self.picked_ids)
            self.live_match = replace(self.live_match, player=player)
        pinned = self._pinned_route
        advice = self.recommend_current_build() if self.live_match or pinned else None
        if pinned and advice:
            # 同步或导入可能重排方案。按引擎过滤后的装备序列找回原方案，失效则恢复自动推荐。
            self._pinned_route = next((r for r in advice.routes if r.items == pinned.items), None)
            if self.live_match and self.selected_build_index != pinned.index:
                advice = self.recommend_current_build()
        self.build_advice = advice if self.live_match else None
        self.live_changed.emit()

    def set_build_route(self, index: int | None):
        """仅在本局固定选择。传入 None 恢复随装备及海克斯自动匹配。"""
        route = None
        if type(index) is int:
            advice = self.build_advice or self.recommend_current_build()
            route = next((r for r in advice.routes if r.index == index), None)
        if self._pinned_route != route:
            self._pinned_route = route
            self._refresh_live()

    def _rank(self):
        if self.identity_unconfirmed or self.is_loading or not self.candidate_ids:
            self.recommendations = []
        else:
            self.recommendations = self.recommender.recommend_augments(
                self.hero_id, self.candidate_ids, self.picked_ids, strategy=self.settings.strategy,
                expected_count=len(self.candidate_slots),
            )
        self.recommendations_changed.emit()

    def _refresh_advice(self):
        self._refresh_select()
        self._refresh_live()
        self._rank()

    def set_band(self, band):
        if band != self.repo.band:
            self.repo.set_band(band)
            self.settings.band = band
            self._save()
            self.band_changed.emit()
            self._refresh_advice()

    def set_hero(self, hero_id):
        if hero_id and self.hero_id != hero_id:
            self.hero_id = hero_id
            self._pinned_route = None
            self._consumed_offer = frozenset()
            self.set_candidates(())
            self.hero_changed.emit()

    @property
    def has_offer(self):
        return any(slot.recognized for slot in self.candidate_slots)

    @property
    def hud_owned(self):
        return self.candidate_origin in ("hud", "legacy", "f8")

    def _matches_for_ids(self, ids):
        ids = tuple(ids)[:4]
        slots = [AugmentMatch()] * max(3, len(ids))
        for i, aid in enumerate(ids):
            if aid and (meta := self.repo.get_augment(aid)):
                slots[i] = AugmentMatch(meta, 1., matched_name=meta.name)
            elif type(aid) is int and aid > 0:
                # 新卡 ID 先保留为无统计的占位名称，不能确认写入本局记录。
                slots[i] = AugmentMatch(None, 1., True, f"海克斯 {aid}")
        return tuple(slots)

    def set_candidates(self, ids, *, automatic=False):
        matches = self._matches_for_ids(ids)
        if automatic and (self.candidate_origin in ("manual", "live") or self.offer_was_consumed(matches)):
            return
        self.set_candidate_matches(matches, origin="hud" if automatic else "manual")

    def _store_offer(self, matches, origin: CandidateOrigin | None, texts=()):
        # 保留漏读和补充卡的位置。清空候选后恢复默认的三个输入框。
        slots = tuple(matches)[:4]
        texts = tuple(texts or ())[:4]
        if not any(m.recognized for m in slots) and not any(texts):
            slots, texts = (), ()
        self.candidate_slots = slots + (AugmentMatch(),) * max(0, 3 - len(slots))
        self.card_slots = tuple(slot.augment_id for slot in self.candidate_slots)
        self.candidate_ids = tuple(dict.fromkeys(i for i in self.card_slots if i))
        self.candidate_texts = tuple(texts[i] if i < len(texts) else slot.name
                                     for i, slot in enumerate(self.candidate_slots))
        self.candidate_origin = origin if self.has_offer or any(self.candidate_texts) else None

    def set_candidate_matches(self, matches, *, origin: CandidateOrigin, texts=()):
        """手动编辑（包括尚未补全的词）、清空、F8 和接口换卡使排队中的旧帧失效。"""
        if origin in ("manual", "f8", "live"):
            self._candidate_generation += 1
        self._store_offer(matches, origin, texts)
        self._rank()

    @staticmethod
    def _offer_keys(slots):
        return frozenset(m.augment_id or m.name for m in slots if m.recognized and not m.low_confidence)

    def offer_was_consumed(self, slots):
        # 选择动画中，已选卡可能先消失，剩余卡片仍然会被扫描器认作一组。
        keys = self._offer_keys(slots)
        return bool(keys and (keys.intersection(self.picked_ids) or keys <= self._consumed_offer))

    def scanned_offer_gone(self):
        # 标题确实消失后，下一轮可以再次出现未选中的卡。
        self._consumed_offer = frozenset()
        if self.hud_owned:
            self.set_candidates((), automatic=True)

    def _set_picks(self, ids, *, manual=False):
        if ids == self.picked_ids or self.closed or (manual and self.identity_unconfirmed):
            return False
        if manual and not self.demo and self._match_id:
            if self._launching_update:
                self.notice.emit("正在启动更新程序，暂时无法更正本局记录")
                return False
            try:
                accepted, record = self.orchestrator.try_replace_augments(
                    ids, game_generation=self._game_generation, match_id=self._match_id)
            except (DatabaseError, ValueError, OSError) as exc:
                self.notice.emit(f"无法更新本局记录。{exc}")
                return False
            if not accepted:
                if self.last_record:
                    self.notice.emit("该局已不可更正，请在战绩页核对")
                return False
            if record:
                if self.last_record and record.match_id == self.last_record.match_id:
                    self.last_record = record
                self.history_changed.emit()
        added = set(ids).difference(self.picked_ids)
        if self._consumed_offer.intersection(self.picked_ids).difference(ids):
            self._consumed_offer = frozenset()
        self.picked_ids = tuple(ids)
        self._pick_generation += 1
        picked = added.intersection(self.candidate_ids)
        if picked and (manual or self.candidate_origin != "manual"):
            # 先整体撤下这轮候选，再通知任何视图，避免短暂发布剩余卡片的推荐。
            self._consumed_offer = self._offer_keys(self.candidate_slots) | picked
            self._candidate_generation += 1
            self._store_offer((), None)
            self.recommendations = []
            self.offer_consumed.emit()
        self.picks_changed.emit()
        self._rank()
        self._refresh_live()
        return True

    def confirm_pick(self, aid):
        if (aid in self.candidate_ids and aid not in self.picked_ids
                and self._set_picks((*self.picked_ids, aid), manual=True)):
            self.notice.emit(f"拿下啦！本局已选「{self.repo.get_augment(aid).name}」~")

    def remove_pick(self, aid):
        self._set_picks(tuple(i for i in self.picked_ids if i != aid), manual=True)

    def clear_picks(self):
        self._set_picks((), manual=True)

    def set_demo(self, enabled):
        if enabled == self.demo:
            return
        self._mode_generation += 1
        self._pinned_route = None
        self.in_game = self._auto_hidden = False
        self.demo = enabled
        self._poll_timer.stop()
        self._auto_timer.stop()
        if enabled:
            self._startup_timer.stop()
            self._update_timer.stop()
            self._real_picks, self._real_hero = self.picked_ids, self.hero_id
            self.demo_select()
        else:
            self.set_candidates(())
            self.set_hero(self._real_hero)
            self._apply_snapshot(MatchSnapshot("Disconnected", picked_augment_ids=self._real_picks,
                                               game_generation=self._game_generation))
            if self._started:
                self._start_monitoring()
        self.mode_changed.emit()

    def demo_select(self, scenario="mage"):
        if not self.demo:
            return
        try:
            state = self.simulator.champ_select(scenario)
        except ValueError as exc:
            self.notice.emit(str(exc))
            return
        self.set_candidates(())
        self._apply_snapshot(MatchSnapshot("ChampSelect", champ_select=state))

    def demo_draw(self, rarity=None):
        if not self.demo:
            return
        try:
            ids = self.simulator.augment_choices(self.hero_id, rarity, excluded=self.picked_ids)
        except ValueError as exc:
            self.notice.emit(str(exc))
            return
        self.phase, self.last_record = "Augment", None
        self.phase_changed.emit()
        self.set_candidates(ids)

    def demo_live(self, scenario="mixed"):
        if not self.demo:
            return
        try:
            match = self.simulator.live_match(self.hero_id, scenario, self.picked_ids)
        except ValueError as exc:
            self.notice.emit(str(exc))
            return
        self.set_candidates(())
        self._pinned_route = None
        self._apply_snapshot(MatchSnapshot("InProgress", live_match=match,
                                           picked_augment_ids=match.player.augment_ids))

    def demo_end(self):
        if not self.demo:
            return
        if not self.live_match:
            self.demo_live()
        if self.live_match:
            record = self.simulator.end_of_game(self.live_match)
            self._apply_snapshot(MatchSnapshot("EndOfGame", record=record,
                                               picked_augment_ids=self.picked_ids))
            self.notice.emit("模拟结算完成，前往个人战绩可手动写入")

    def save_demo_record(self):
        if not self.demo:
            return
        if self.store is None:
            self.notice.emit(self.store_error)
            return
        record = self.last_record
        if not record:
            try:
                match = self.live_match or self.simulator.live_match(self.hero_id, augment_ids=self.picked_ids)
                record = self.simulator.end_of_game(match)
            except ValueError as exc:
                self.notice.emit(str(exc))
                return
        try:
            if not self.store.insert_if_absent(record):
                self.notice.emit("这场模拟对局已经写入")
                return
        except DatabaseError as exc:
            self.notice.emit(f"写入模拟对局失败。{exc}")
            return
        self.history_changed.emit()
        self.notice.emit("已写入模拟战绩")

    def _legacy_ocr_enabled(self):
        # 标题扫描无需隐藏助手。两种自动模式不能轮流占用同一个 OCR 队列。
        return self.settings.auto_ocr and not self.settings.hud_auto_scan and not self.hud_paused

    def _can_refresh_legacy_offer(self):
        # 全是补充卡时没有确认按钮，允许旧版定时识别继续刷新自己的候选。
        return self.candidate_origin is None or (self.candidate_origin == "legacy" and not self.candidate_ids)

    def _auto_ocr(self):
        if (self._legacy_ocr_enabled() and not self.demo and not self.is_other_mode
                and not self.identity_unconfirmed and self.phase == "InProgress" and not self.is_loading
                and self._can_refresh_legacy_offer() and not self.ocr_busy and not QGuiApplication.focusWindow()):
            self.request_ocr(automatic=True)

    def dismiss_ocr_overlay(self):
        """用户主动隐藏时，保留本次识别结果，但不再弹出浮窗。"""
        self._ocr_overlay_pending = False

    def request_ocr(self, path=None, *, automatic=False):
        if self.closed or self.calibrating:
            return
        if self.ocr_busy:
            # 自动识别尚未完成时也响应 F8，复用同一帧，避免排队重复截图。
            if not automatic:
                self._ocr_manual = True
                self._ocr_overlay_pending = True
            return
        game_hwnd = manual_window = None
        if path is None:
            if automatic and (not self._legacy_ocr_enabled() or self.identity_unconfirmed):
                return
            window = find_lol_game_window()
            if automatic:
                if not is_game_foreground(window):
                    return
                game_hwnd = window[0]
            elif is_usable_game_window(window) and (
                    window[2] or QGuiApplication.focusWindow() is not None or is_assistant_foreground()):
                manual_window = window
        # 以识别结束时的主窗状态决定是否弹出。用户中途主动收起时撤销请求。
        self._ocr_overlay_pending = not automatic
        self._ocr_manual = not automatic
        self.ocr_busy = True
        self.ocr_busy_changed.emit()
        regions, matcher = tuple(self.settings.ocr_regions), self.matcher

        def context():
            return (self._candidate_generation, self._mode_generation, self._game_generation,
                    self.hero_id, self.phase)

        generation = context()

        def done(matches, error):
            show_overlay, manual = self._ocr_overlay_pending, self._ocr_manual
            self._ocr_overlay_pending = False
            self.ocr_busy = False
            self.ocr_busy_changed.emit()
            if game_hwnd is not None and not manual and not self._legacy_ocr_enabled():
                return
            if error or (manual and matches is None):
                # 手工候选可能已更改，但本局旧贴片仍需撤销。其它对局的失败不能影响当前结果。
                if not self.closed and generation[1:] == context()[1:]:
                    if manual and self.candidate_origin == "f8" and generation == context():
                        self.set_candidates(())
                    self.ocr_failed.emit()
                    message = "咦，识图卡住啦，试试手动快搜~"
                    if manual:
                        self.ocr_error.emit(message)
                        if show_overlay and self.main_window_hidden:
                            self.show_overlay_requested.emit()
                    self.notice.emit(f"{message}\n{error or '游戏窗口已切换'}")
                return
            if self.closed or matches is None or generation != context():
                return
            if matcher is not self.matcher:
                matches = rematch_cards(matches, self.matcher)
            if self.offer_was_consumed(matches):
                if manual:
                    self.notice.emit("这轮已经拿下啦，等下一轮再瞅瞅~")
                return
            if manual:
                self.set_candidate_matches(matches, origin="f8")
            else:
                if (not self.settings.auto_ocr or self.phase != "InProgress" or self.is_other_mode
                        or self.is_loading or self.identity_unconfirmed or not self._can_refresh_legacy_offer()
                        or len(matches) not in (3, 4) or any(not m.recognized or m.low_confidence for m in matches)):
                    return
                if tuple(matches) == self.candidate_slots:
                    return
                # 旧版定时识别先命中时，也允许标题扫描器接管刷新和消失确认。
                self.set_candidate_matches(matches, origin="legacy")
            self.ocr_finished.emit(matches)
            if show_overlay and self.main_window_hidden:
                self.show_overlay_requested.emit()
            self.notice.emit(recognition_feedback(matches))

        def submit():
            def work():
                if game_hwnd is not None and (generation != context() or self.identity_unconfirmed
                                              or self.is_loading or self.is_other_mode or self.calibrating
                                              or (not self._ocr_manual and not self._legacy_ocr_enabled())):
                    self.capturing.emit(False)
                    return None
                return recognize_cards(self.ocr, matcher, regions, Path(path) if path else None,
                                       self.tasks.stopping, lambda: self.capturing.emit(False),
                                       game_hwnd, manual_window)

            self.tasks.submit("ocr", work, done)

        if path:
            submit()
        else:
            # 给桌面合成器留一帧以上的时间移除助手，抓到图就恢复，不等待识别。
            self.capturing.emit(True)
            QTimer.singleShot(120, self, submit)

    @staticmethod
    def _icon_stamp(path):
        try:
            stat = Path(path).stat()
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            return None

    def cached_icon(self, kind, ident):
        """隐藏控件也可立即使用已有缓存，不发起下载。"""
        return self._load_icon(kind, ident, allow_download=False)

    def request_icon(self, kind, ident):
        return self._load_icon(kind, ident, allow_download=True)

    def _warm_augment_icons(self):
        """与首页热门榜同序。前台图标请求优先，空闲时每次只补一枚。"""
        if self.closed or self.offline or self.tasks.stopping.is_set():
            return
        if not self._icon_pending:
            for row in self.recommender.list_global_augments()[:16]:
                if row.augment_id not in self._warmup_attempted:
                    self._warmup_attempted.add(row.augment_id)
                    self._load_icon("augment", row.augment_id, allow_download=True, warmup=True)
                    break
            else:
                return
        self._icon_warmup_timer.start(250)

    def _load_icon(self, kind, ident, *, allow_download, warmup=False):
        key = (kind, ident)
        if self.closed:
            return
        if key in self._icon_paths:
            path, stamp = self._icon_paths[key]
            if stamp and stamp == self._icon_stamp(path):
                return path
            del self._icon_paths[key]
        bundle = self.repo.bundle
        if kind == "hero":
            hero = bundle.bands["all"].heroes.get(ident)
            info = hero or bundle.champions.get(ident)
        elif kind == "item":
            info = bundle.items.get(ident)
        elif kind == "augment":
            info = bundle.augments.get(ident)
        else:
            return
        if info is None:
            return
        if not warmup and (path := self.icons.cached_icon(kind, ident, info)):
            self._icon_paths[key] = str(path), self._icon_stamp(path)
            return str(path)
        # 下载可能已经落盘，但完成信号仍在主线程队列中。
        if (not allow_download or self.offline or key in self._icon_pending
                or monotonic() < self._icon_retry.get(key, 0)):
            return
        self._icon_pending.add(key)
        generation = self._icon_generation

        def fetch():
            # 预热连磁盘读和大图回退缓存校验也放在工作线程。
            if warmup and (path := self.icons.cached_icon(kind, ident, info)):
                return path
            if kind == "hero":
                return self.icons.get_hero_icon(hero) if hero else self.icons.get_champion_icon(ident, info)
            if kind == "item":
                return self.icons.get_item_icon(info)
            path = self.icons.get_augment_icon(info)
            if (not path and info.small_icon_url and info.large_icon_url
                    and info.large_icon_url != info.small_icon_url and not self.tasks.stopping.is_set()):
                return self.icons.get_augment_icon(info, large=True)
            return path

        def done(path, error):
            if generation == self._icon_generation:
                self._icon_pending.discard(key)
                if path:
                    self._icon_paths[key] = str(path), self._icon_stamp(path)
                    self._icon_retry.pop(key, None)
                    self.icon_ready.emit(kind, ident, str(path))
                elif not warmup:
                    self._icon_retry[key] = monotonic() + 30

        self.tasks.submit("icons", fetch, done)

    def _data_job(self, action, path=None, *, silent=False):
        if self.sync_busy or self.closed:
            return
        self.sync_silent = silent
        self.sync_busy = True
        self.sync_busy_changed.emit()
        self.sync_service.mirror = self.settings.data_mirror
        self.sync_service.custom_data_base_url = self.settings.custom_data_base_url

        def progress(step, total, message):
            if self.tasks.stopping.is_set():
                raise InterruptedError()
            if not silent:
                self.sync_progress.emit(step, total, message)

        def run():
            if action == "导出":
                self.sync_service.export_bundle(Path(path))
                return None, None
            if action == "导入":
                self.sync_service.import_bundle(Path(path))
                return self.sync_service.last_snapshot, None
            result = self.sync_service.sync(progress)
            return self.sync_service.last_snapshot, result

        def done(payload, error):
            self.sync_busy = self.sync_silent = False
            self.sync_busy_changed.emit()
            if error:
                if silent:
                    self.notice.emit(f"自动同步暂未完成，继续使用当前数据。{error}")
                else:
                    self.notice.emit(f"{action}失败。{error}")
                return
            snapshot, result = payload
            if result is not None:
                self.settings.last_data_sync_at = result.synced_at
                self._save()
            if (silent and result.all_cached and snapshot is not None
                    and snapshot.bundle.meta == self.repo.meta):
                return
            if snapshot is not None:
                self._publish_snapshot(snapshot)
            if not silent:
                self.notice.emit(f"数据{action}完成")
            elif not result.all_cached:
                self.notice.emit(f"已自动同步最新数据（{result.patch}，来源：{result.source_used}）")

        self.tasks.submit("data", run, done)

    def _publish_snapshot(self, snapshot):
        # 只切换已在后台校验过的快照。玩家在同步期间选中的卡片仍然有效时予以保留。
        self.repo.snapshot = snapshot
        self.repo.cache_error = None
        self._icon_generation += 1
        self._warmup_attempted.clear()
        self._icon_pending.clear()
        self._icon_paths.clear()
        self._icon_retry.clear()
        slots = []
        for match in self.candidate_slots:
            if match.matched:
                meta = self.repo.get_augment(match.augment_id)
                match = AugmentMatch(meta, match.score, matched_name=meta.name) if meta else AugmentMatch()
            elif match.known_untracked:
                updated = self.matcher.match(match.name)
                if updated.name == match.name:
                    match = replace(updated, score=match.score)
            slots.append(match)
        self._store_offer(slots, self.candidate_origin,
                          self.candidate_texts if self.candidate_origin == "manual" else ())
        self.data_changed.emit()
        self._refresh_advice()

    def sync_data(self):
        if not self.offline:
            self._data_job("同步")

    def import_bundle(self, path):
        self._data_job("导入", path)

    def export_bundle(self, path):
        self._data_job("导出", path)

    def set_sync_preferences(self, enabled: bool, hours: int, mirror: DataMirror, url: str):
        s = self.settings
        s.auto_sync_data = enabled
        s.auto_sync_interval_hours = hours
        s.data_mirror = mirror
        s.custom_data_base_url = normalize_data_url(url)
        self._save()

    def set_update_preferences(self, enabled: bool, source: str, minutes: int | None = None):
        source = normalize_update_source(source)
        if minutes is not None:
            low, high = UPDATE_CHECK_MINUTES_RANGE
            if type(minutes) is not int or not low <= minutes <= high:
                raise ValueError(f"自动检查间隔应为 {low} 至 {high} 分钟")
            self.settings.app_update_check_minutes = minutes
        self.settings.auto_check_app_update = enabled
        self.settings.update_source_disabled = not source
        if not enabled and self._pending_update:
            self._pending_update = None
            self._update_state("", busy=self.update_busy)
        if source != self.settings.update_source:
            self.settings.update_source = source
            self.settings.ignored_update_version = ""
            self._set_release(None)
            self._update_state("", busy=self.update_busy)
        self._schedule_update_checks()
        self._save()

    def _update_state(self, status, *, busy=False):
        self.update_status = status
        if self.update_busy != busy:
            self.update_busy = busy
            self.update_busy_changed.emit()
        self.update_status_changed.emit(status)

    def _set_release(self, release):
        if release is None:
            self._pending_update = None
        elif self.phase == "InProgress":
            self._pending_update = release
            return
        if release == self.available_update:
            return
        self.available_update = release
        if release:
            self._notified_versions.add(release.version)
        self.update_available.emit(release)

    def _notify_pending_update(self):
        if self.phase != "InProgress" and self._pending_update:
            release, self._pending_update = self._pending_update, None
            self._set_release(release)
            if not self.update_busy:
                self._update_state(f"发现新版本 v{release.version}，可在顶部查看说明")

    def check_app_update(self, *, silent=False):
        if self.closed or self.update_busy:
            return
        source = self.settings.update_source
        if self.offline or not source:
            if not silent:
                self._update_state("离线模式下无法检查更新" if self.offline else "请先填写可信的更新发布源")
            return
        self._update_state("正在检查程序更新…", busy=True)

        def done(release, error):
            if source != self.settings.update_source or (silent and not self._auto_update_enabled()):
                self._update_state("")
            elif error:
                self._update_state(f"暂时无法检查更新。{error}")
            else:
                self._show_update_result(release, silent)

        self.tasks.submit("update", lambda: self.updater.check_for_update(source), done)

    def _show_update_result(self, release: ReleaseInfo | None, silent: bool):
        # 自动复查可能命中较旧的缓存，保留已经提示或等待提示的最新版本。
        known = self._pending_update or self.available_update
        if silent and known and (not release or not is_newer_version(release.version, known.version)):
            release = known
        elif release is None:
            self._set_release(None)
            self._update_state("当前已是最新版本")
            return
        elif silent and release.version == self.settings.ignored_update_version:
            self._update_state(f"已跳过 v{release.version}")
            return
        elif silent and release.version in self._notified_versions:
            self._update_state(f"已提醒过 v{release.version}，可手动重新检查")
            return
        else:
            self._set_release(release)
        tip = "对局结束后提示" if self._pending_update else "可在顶部查看说明"
        self._update_state(f"发现新版本 v{release.version}，{tip}")

    def ignore_update(self, release: ReleaseInfo):
        if self.update_busy:
            return
        self.settings.ignored_update_version = release.version
        self._save()
        self.available_update = None
        self.update_available.emit(None)
        self._update_state(f"已跳过 v{release.version}，可手动重新检查")

    def download_update(self, release: ReleaseInfo):
        """用户点击并确认后调用，网络、校验、解压均由同一后台队列执行。"""
        if self.closed or self.offline or self.update_busy:
            return
        self._update_state("正在下载更新包…", busy=True)
        self.update_progress.emit(0, 0, "准备下载")

        def download():
            return self.updater.download_update(
                release, progress_cb=self.update_progress.emit, stopping=self.tasks.stopping)

        self._prepare_update(download, release.sha256)

    def install_local_update(self, zip_path: Path, *, confirm_unverified=None):
        if self.closed or self.update_busy:
            return
        if not FROZEN:
            message = "本地包更新仅适用于绿色便携版，源码运行版请手动更新。"
            self._update_state(message)
            self.notice.emit(message)
            return
        try:
            expected = local_update_checksum(zip_path)
        except (OSError, ValueError, UpdateError) as exc:
            self._update_state(f"无法读取校验文件。{exc}")
            self.notice.emit(self.update_status)
            return
        if not expected and (confirm_unverified is None or not confirm_unverified(zip_path)):
            self._update_state("未附带校验文件，已取消本地更新")
            return
        if self.closed or self.update_busy:
            return
        self._update_state("正在校验本地更新包…", busy=True)
        # 固定用户选择时读到的摘要，防止异步校验前校验文件消失。
        self._prepare_update(lambda: self.updater.verify_local_update_zip(zip_path), expected)

    def _prepare_update(self, get_archive, expected_sha256=""):
        def run():
            archive = get_archive()
            if not FROZEN or self.tasks.stopping.is_set():
                return archive
            self.update_progress.emit(0, 0, "正在准备安装…")
            return self.updater.stage_and_apply_portable_update(
                archive, APP_DIR, os.getpid(), expected_sha256=expected_sha256,
                stopping=self.tasks.stopping)

        def failed(error):
            message = f"更新未完成。{error}"
            self._update_state(message)
            self.notice.emit(message)

        def launched(_, error):
            if error:
                self.orchestrator.resume_writes()
                self._launching_update = False
                failed(error)
                return
            self._update_state("正在退出并安装更新…", busy=True)
            self.quit_requested.emit()
            if not self.closed:
                QCoreApplication.quit()

        def done(path, error):
            if error:
                failed(error)
            elif not FROZEN:
                self._update_state(f"更新包已下载到 {path}")
                self.update_downloaded.emit(path)
            else:
                self._launching_update = True
                self._update_state("正在启动更新程序…", busy=True)

                def launch():
                    self.orchestrator.flush_writes()
                    launch_updater_script(path)

                self.tasks.submit("update", launch, launched)

        self.tasks.submit("update", run, done)

    def _save(self):
        try:
            self.settings.save(self.settings_path)
        except OSError as exc:
            self.notice.emit(f"无法保存设置，本次运行仍然生效。{exc}")
        self.settings_changed.emit()

    def _reload_hotkeys(self, ocr, overlay, hide):
        error = self.hotkeys.reload(ocr, overlay, hide)
        if self.hotkey_error != error:
            self.hotkey_error = error
            self.hotkey_error_changed.emit(error)
        return error

    def set_hotkeys(self, ocr, overlay, hide=None):
        hide = self.settings.hide_hotkey if hide is None else hide
        error = self._reload_hotkeys(ocr, overlay, hide)
        if not error:
            self.settings.ocr_hotkey = ocr.strip()
            self.settings.overlay_hotkey = overlay.strip()
            self.settings.hide_hotkey = hide.strip()
            self.settings.resolve_peek_hotkey()
            self._save()
        return error

    def set_close_action(self, action: CloseAction):
        if action not in get_args(CloseAction):
            raise ValueError(f"未知的关闭方式：{action}")
        self.settings.close_action = action
        self.settings.close_to_tray = action == "tray"
        self._save()

    def set_visibility_preference(self, name: str, enabled: bool):
        if name == "close_to_tray":
            self.set_close_action("tray" if enabled else "exit")
            return
        if name not in VISIBILITY_SETTINGS:
            raise ValueError(f"未知的窗口设置：{name}")
        if getattr(self.settings, name) != bool(enabled):
            setattr(self.settings, name, bool(enabled))
            self._save()

    def set_hud_preference(self, name: str, value) -> str:
        if name == "peek_hotkey":
            if value != "" and peek_key_code(value) is None:
                return "按住查看仅支持 F1 至 F11 或禁用"
            value = value.strip().upper()
            trial = replace(self.settings, peek_hotkey=value)
            trial.resolve_peek_hotkey()
            if value and not trial.peek_hotkey:
                return f"{value} 已用于全局热键，请换一个按键"
        elif name in HUD_SWITCHES:
            if type(value) is not bool:
                return "请设置开启或关闭"
        elif name not in HUD_CHOICES or value not in HUD_CHOICES[name]:
            return "未知的局内辅助选项"
        if getattr(self.settings, name) != value:
            setattr(self.settings, name, value)
            self._save()
            if name == "strategy":
                self._rank()
                self.strategy_changed.emit()
        return ""

    def set_opacity(self, value):
        self.settings.overlay_opacity = min(1., max(.3, value))
        self._save()

    def set_auto_ocr(self, value):
        self.settings.auto_ocr = bool(value)
        self._save()

    def set_regions(self, regions):
        self.settings.ocr_regions = list(regions)
        self._save()

    def set_title_regions(self, regions):
        self.settings.card_title_regions = list(regions)
        self._save()

    def reset_regions(self):
        self.settings.card_title_regions = list(DEFAULT_CARD_TITLE_REGIONS)
        self.set_regions(DEFAULT_OCR_REGIONS)
        self.notice.emit("已恢复默认区域，自动适配三卡和四卡")

    def shutdown(self):
        if self.closed:
            return
        self.closed = True
        self.orchestrator.flush_writes()
        self._icon_warmup_timer.stop()
        self._startup_timer.stop()
        self._update_timer.stop()
        self._poll_timer.stop()
        self._auto_timer.stop()
        self.hotkeys.close()
        self.tasks.stop(self.ocr.close)
        self.icons.close()
        for client in (self.orchestrator.lcu, self.orchestrator.live, self.sync_service):
            client.session.close()
        if self.store is not None:
            self.store.close()
