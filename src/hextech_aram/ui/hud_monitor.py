"""在游戏前台轮询只读输入，将抓图和识别串行交给已有的 OCR 工作线程。"""

from dataclasses import replace
from time import monotonic

from PySide6.QtCore import QObject, QTimer

from ..engine import DemoSimulator
from ..models import DetectedHudCard, LiveMatchState, LivePlayerState
from ..monitor import window_tracker as tracker
from ..ocr import GameAugmentScanner
from ..ocr.augment_matcher import HIGH_CONFIDENCE, AugmentMatch
from ..ocr.game_scanner import resize_title_region, title_regions_for
from .game_hud import GameHud, _screen_for


def _in_corner(rect, position, cursor):
    if cursor is None:
        return False
    x, y = cursor
    distance = x - rect.left if position == "top_left" else rect.left + rect.width - 1 - x
    if not (0 <= distance < rect.width and 0 <= y - rect.top < rect.height):
        return False
    corner_x = rect.left if position == "top_left" else rect.left + rect.width - 1
    # 光标和客户区为物理坐标。跨屏时以热区所在屏幕为准，角落出屏时回退到游戏屏幕。
    screen = _screen_for(tracker.WindowRect(corner_x, rect.top, 1, 1)) or _screen_for(rect)
    side = round(48 * screen.devicePixelRatio()) if screen else 48
    return distance < side and y - rect.top < side


def _merge_f8(cards, slots, previous):
    # 只有布局相同、F8 各槽都可靠且本帧没有换卡证据时，才补齐漏读的标题。
    if len(previous) != len(slots):
        return cards, slots
    for old, new in zip(previous, slots, strict=True):
        if not old.recognized or old.low_confidence:
            return cards, slots
        if new.recognized and (new.augment_id or new.name) != (old.augment_id or old.name):
            return cards, slots

    merged = []
    for card in cards:
        if not slots[card.slot_index].recognized:
            match = previous[card.slot_index]
            card = replace(card, augment_id=match.augment_id, raw_text=match.name, confidence=match.score)
        merged.append(card)
    return tuple(merged), previous


class HudMonitor(QObject):
    def __init__(self, controller, main_window):
        super().__init__(main_window)
        self.controller = c = controller
        self.hud = GameHud(c, main_window)
        self._closed = self._foreground = self.busy = False
        self._auto_scan = c.settings.hud_auto_scan
        self._scanner = self._context = None
        self._last_cards = ()
        self._last_layout = None
        self._unconfirmed_miss = False
        self._manual_position = None
        self._rendered = None
        self._retry_at = 0
        self._corner_until = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        # 按键松开时不等下一帧 OCR。只有游戏在前台时才启用快速轮询。
        self.peek_timer = QTimer(self, interval=40)
        self.peek_timer.timeout.connect(self._peek_tick)
        self.topmost_timer = QTimer(self, singleShot=True, interval=300)
        self.topmost_timer.timeout.connect(self._recheck_topmost)
        self.preview_timer = QTimer(self, singleShot=True, interval=5000)
        self.preview_timer.timeout.connect(self.stop_preview)
        self._preview_rect = None
        c.phase_changed.connect(self._schedule)
        c.mode_changed.connect(self._schedule)
        c.settings_changed.connect(self._settings_changed)
        c.capturing.connect(self._capture)
        c.ocr_failed.connect(self._ocr_failed)
        c.ocr_finished.connect(self._forget_frame)
        c.offer_consumed.connect(self._forget_frame)
        self._schedule()

    def preview_hud(self, rect=None):
        """再点一次提前收起。预览不切换演练模式，也不提交模拟候选或已选记录。"""
        if self._preview_rect is not None:
            self.stop_preview()
            return
        c = self.controller
        if self._closed or c.closed or c.calibrating or c.ocr_busy:
            return
        if rect is None:
            screen = self.hud.main_window.screen()
            area = screen.geometry()
            size = area.size() * screen.devicePixelRatio()
            rect = tracker.WindowRect(area.x(), area.y(), size.width(), size.height())
        self.timer.stop()
        self._suspend()
        self._preview_rect = rect
        self._draw_preview()
        self.preview_timer.start()

    def _draw_preview(self):
        c = self.controller
        # 从当前分段的真实样本中选高、中、低三张。独立种子不消耗演练的随机序列。
        hero = c.repo.list_heroes()[0].hero_id
        stats = c.repo.get_normal_hero_augments(hero)
        pool = c.recommender.recommend_augments(
            hero, (s.augment_id for s in stats), strategy=c.settings.strategy)
        sample = pool
        if len(pool) >= 3:
            middle = min(pool[1:-1], key=lambda r: (r.action_label != "可选", bool(r.linked_items),
                                                    abs(r.delta_win_rate - .015)))
            sample = (pool[0], middle, pool[-1])
        ids = [rec.augment_id for rec in sample]
        rect = self._preview_rect
        regions = title_regions_for(rect.width, rect.height, c.settings.card_title_regions)
        cards = tuple(DetectedHudCard(i, ids[i] if i < len(ids) else None, "", 1, region)
                      for i, region in enumerate(regions))
        linked = tuple(r.augment_id for r in pool if r.linked_items and r.augment_id not in ids)[:1]
        try:
            match = DemoSimulator(c.repo, seed=1).live_match(hero, augment_ids=linked)
        except ValueError:
            match = LiveMatchState(LivePlayerState(hero, augment_ids=linked))
        self.hud.update_cards(self._preview_rect, cards, pool, preview=True)
        self.hud.peek(self._preview_rect, True, preview_match=match)

    def stop_preview(self):
        if self._preview_rect is not None:
            self._schedule()

    def _settings_changed(self):
        if self._closed:
            return
        enabled = self.controller.settings.hud_auto_scan
        if self._auto_scan and not enabled:
            # 即使处于暂停或预览，关闭功能也要撤销旧帧及其拥有的候选。
            self._reset()
        self._auto_scan = enabled
        if self._preview_rect is not None:
            self._draw_preview()
        else:
            self._schedule()

    def _schedule(self):
        if self._closed:
            return
        c = self.controller
        if c.demo or not c.settings.dock_to_client or c.phase not in ("Lobby", "ChampSelect"):
            self.hud.undock()
        if self._manual_position and (c.phase != self._manual_position[0] or not c.settings.dock_to_client):
            self._manual_position = None
        if self._preview_rect is not None:
            self._preview_rect = None
            self.preview_timer.stop()
            self.hud.hide()
        self.timer.stop()
        if c.closed or c.demo or c.identity_unconfirmed or c.is_loading:
            self._reset()
        elif c.is_other_mode or c.phase in ("Lobby", "ChampSelect", "EndOfGame"):
            self._reset()
            if not self.paused and c.settings.dock_to_client and c.phase in ("Lobby", "ChampSelect"):
                self.timer.start(1000)
        elif self.paused or c.phase != "InProgress":
            self._suspend()
        else:
            # 即使只用迷你浮窗，也要在它显示期间检测游戏切回前台。
            self.timer.start(200)

    def _capture(self, active):
        if active and not self._closed:
            self.stop_preview()
            self._suspend()

    def _clear_candidates(self):
        c = self.controller
        # 关闭扫描器、切换设置不代表 F8 识别的卡已经消失。
        if c.candidate_origin in ("hud", "legacy") and not c.closed:
            c.set_candidates((), automatic=True)
        self._last_cards = ()
        self._unconfirmed_miss = False

    def _forget_frame(self):
        # 丢弃整个扫描器，不与仍在识别该帧的工作线程并发修改其缓存。
        self._scanner = self._rendered = self._last_layout = None
        self._last_cards = ()
        self._unconfirmed_miss = False
        if self._preview_rect is None:
            self.hud.hide()

    def _suspend(self):
        # 失焦或数据重载会使排队中的帧失效，但不代表标题消失。保留候选及其所有权。
        self._foreground = False
        self.topmost_timer.stop()
        self.peek_timer.stop()
        self._corner_until = 0
        self._scanner = self._rendered = None
        self.hud.hide()

    def _reset(self):
        self._suspend()
        self._context = None
        self._retry_at = 0
        self._clear_candidates()

    def _ocr_failed(self):
        if self._closed:
            return
        # 独立的预览不使用实机帧，故无需收起预览。
        if self._preview_rect is None:
            self._reset()
        else:
            self._clear_candidates()

    def mark_manual_position(self):
        c = self.controller
        self.hud.undock()
        if c.settings.dock_to_client and c.phase in ("Lobby", "ChampSelect"):
            client = tracker.find_lol_client_window()
            self._manual_position = (c.phase, client[1] if client else None)

    def redock_after_resize(self):
        # 点击宽窄切换会把前台焦点交给助手，左侧吸附不能等客户端重新获焦。
        if self.timer.isActive() and self.controller.phase in ("Lobby", "ChampSelect"):
            self._dock(require_foreground=False)

    def _dock(self, *, require_foreground=True):
        bar = getattr(self.hud.main_window, "bar", None)
        if bar is not None and bar.dragging:
            return
        client = tracker.find_lol_client_window()
        if not client:
            self.hud.undock()
            return
        if require_foreground and not client[2]:
            return
        rect = client[1]
        if self._manual_position:
            phase, anchor = self._manual_position
            if phase == self.controller.phase:
                if anchor is None:
                    self._manual_position = (phase, rect)
                    return
                # 以拖动结束时的位置为基准，忽略窗口边框抖动但识别累计移动和调整大小。
                if max(abs(rect.left - anchor.left), abs(rect.top - anchor.top),
                       abs(rect.width - anchor.width), abs(rect.height - anchor.height)) < 12:
                    return
            self._manual_position = None
        self.hud.dock(rect)

    @property
    def paused(self):
        return self.controller.hud_paused

    def pause(self, value):
        self.controller.hud_paused = value
        self._schedule()

    def _scan_context(self, window):
        c = self.controller
        return ((c._game_generation, c.hero_id), window, c.matcher, tuple(c.settings.card_title_regions))

    def _visible_overlay(self):
        overlay = getattr(self.hud.main_window, "overlay", None)
        return overlay if overlay is not None and overlay.isVisible() else None

    def _ensure_topmost(self):
        overlay = self._visible_overlay()
        if overlay is not None:
            overlay.ensure_topmost()
        self.hud.ensure_topmost()

    def _foreground_rect(self):
        # 两次主轮询之间，快速轮询或延时复查也可能先发现失焦。
        if not self._foreground:
            return None
        c = self.controller
        if c.closed or c.calibrating or self.paused:
            self._suspend()
            return None
        window = tracker.find_lol_game_window()
        if not tracker.is_game_foreground(window) or self._scan_context(window) != self._context:
            self._suspend()
            return None
        return window[1]

    def _recheck_topmost(self):
        if self._foreground_rect() is not None:
            self._ensure_topmost()

    def _peek_tick(self):
        rect = self._foreground_rect()
        if rect is not None and not self.controller.ocr_busy:
            self._peek(rect)

    def _peek(self, rect):
        s = self.controller.settings
        key = tracker.peek_key_code(s.peek_hotkey)
        held = key is not None and tracker.is_virtual_key_pressed(key)
        now = monotonic()
        if not s.corner_trigger_enabled:
            self._corner_until = 0
        elif _in_corner(rect, s.corner_position, tracker.get_cursor_pos()):
            self._corner_until = now + 1.8
        self.hud.peek(rect, held or now < self._corner_until)

    def tick(self):
        c = self.controller
        s = c.settings
        if self._closed or self._preview_rect is not None:
            return
        if c.identity_unconfirmed or c.is_loading:
            self._reset()
            return
        if not s.hud_auto_scan and (self._last_cards or self._scanner):
            self._reset()
        if c.closed or c.demo or self.paused or c.calibrating:
            self._suspend()
            return
        if c.phase in ("Lobby", "ChampSelect") and s.dock_to_client:
            self._dock()
            return
        if c.phase != "InProgress" or c.is_other_mode:
            self._suspend()
            return
        if not (s.hud_auto_scan or s.peek_hotkey or s.corner_trigger_enabled or self._visible_overlay()):
            if self._foreground:
                self._suspend()
            return
        window = tracker.find_lol_game_window()
        if not tracker.is_game_foreground(window):
            self._suspend()
            return
        rect = window[1]
        context = self._scan_context(window)
        if self._context != context:
            if self._context and self._context[0] != context[0]:
                self._reset()
            else:
                self._suspend()
            self._context = context
        self.hud.avoid_overlay(rect)
        if not c.ocr_busy:
            if self._last_cards and self._rendered is None and s.hud_auto_scan:
                # 切回前台时马上恢复画面。只重画贴片，不能覆盖失焦期间玩家的输入。
                cards = self._last_cards
                if self._last_layout != (rect.width, rect.height, tuple(s.card_title_regions)):
                    cards = self._resized_cards(rect)
                self._render(rect, cards)
            self._peek(rect)
            if not s.peek_hotkey and not s.corner_trigger_enabled:
                self.peek_timer.stop()
            elif not self.peek_timer.isActive():
                self.peek_timer.start()
        if not self._foreground:
            self._foreground = True
            self._ensure_topmost()
            # 无边框全屏切回时，桌面合成器可能稍后才把游戏提到前面。
            self.topmost_timer.start()

        if c.ocr_busy or not s.hud_auto_scan or self.busy or monotonic() < self._retry_at:
            return
        self._retry_at = 0
        if self._scanner is None:
            self._scanner = GameAugmentScanner(c.ocr, c.matcher, s.card_title_regions)
        scanner = self._scanner
        generation = c._candidate_generation
        # 只在 GUI 线程读取 Qt 窗口状态，工作线程使用不可变的物理屏幕矩形。
        excluded = self.hud.visible_rects()
        self.busy = True

        def scan():
            # 排队期间若已切出游戏，不截取别的程序。
            if self._scanner is not scanner or tracker.find_lol_game_window() != window:
                return None
            try:
                return scanner.scan_frame(rect, exclude_rects=excluded)
            except Exception:
                # 只在异常发生当下确认窗口已变时取消。交付时才失焦的真实错误仍须上报。
                if tracker.find_lol_game_window() != window:
                    return None
                raise

        def done(result, error):
            self.busy = False
            if self._closed or c.closed:
                return
            if error and self._context and context[0] == (c._game_generation, c.hero_id):
                # 失焦或窗口移动后才返回的异常同样使本局旧卡失效。
                self._ocr_failed()
                self._retry_at = monotonic() + 15
                c.notice.emit(f"自动识图卡住啦，稍后再试~\n{error}")
                return
            if self._scanner is not scanner:
                return
            if not s.hud_auto_scan or c.identity_unconfirmed or c.is_loading:
                self._reset()
                return
            if (result is None or c.calibrating
                    or self._scan_context(tracker.find_lol_game_window()) != context):
                self._suspend()
                return
            if not c.ocr_busy and c._candidate_generation == generation:
                self._display(rect, result)

        c.tasks.submit("ocr", scan, done)

    def _resized_cards(self, rect):
        cards = self._last_cards
        if any(card.slot_index == 3 for card in cards):
            # 在新一帧返回之前保留实测的四卡间距，按居中画幅变换横坐标。
            old, new = self._last_layout[:2], (rect.width, rect.height)
            return tuple(replace(card, rect_ratio=resize_title_region(card.rect_ratio, old, new))
                         for card in cards)
        regions = title_regions_for(rect.width, rect.height, self.controller.settings.card_title_regions)
        return tuple(replace(card, rect_ratio=regions[card.slot_index]) for card in cards)

    def _display(self, rect, result):
        c = self.controller
        if not result.active:
            if self._last_cards or c.hud_owned or c._consumed_offer:
                # 新扫描器没有此前的命中记录，需补做两帧确认。正常扫描器已在 cleared 时确认。
                if not result.cleared and not self._unconfirmed_miss:
                    self._unconfirmed_miss = True
                    return
                c.scanned_offer_gone()
                self._last_cards = ()
                self._unconfirmed_miss = False
                self.hud.update_cards(rect, (), [])
                self._rendered = None
            return
        cards = result.cards
        slots = self._slots(cards)
        if c.candidate_origin == "f8":
            cards, slots = _merge_f8(cards, slots, c.candidate_slots)
        self._unconfirmed_miss = False
        if c.offer_was_consumed(slots):
            # 选择动画未结束时，即使是新扫描器的高置信度结果也不能重新挂上贴片。
            if self._last_cards:
                self._forget_frame()
            return
        self._last_cards = cards
        self._last_layout = (rect.width, rect.height, tuple(c.settings.card_title_regions))
        if (c.candidate_origin is None or c.hud_owned) and slots != c.candidate_slots:
            c.set_candidate_matches(slots, origin="hud")
        self._render(rect, cards)

    def _slots(self, cards):
        count = 4 if any(card.slot_index == 3 for card in cards) else 3
        slots = [AugmentMatch()] * count
        for card in cards:
            if card.confidence < HIGH_CONFIDENCE:
                continue
            if card.augment_id and (meta := self.controller.repo.get_augment(card.augment_id)):
                slots[card.slot_index] = AugmentMatch(meta, card.confidence, matched_name=meta.name)
            elif card.raw_text or card.augment_id:
                name = card.raw_text or f"海克斯 {card.augment_id}"
                slots[card.slot_index] = AugmentMatch(None, card.confidence, True, name)
        return tuple(slots)

    def _render(self, rect, cards):
        c = self.controller
        s = c.settings
        ids = tuple(card.augment_id if card.confidence >= HIGH_CONFIDENCE else None for card in cards)
        state = (cards, c._candidate_generation, c.picked_ids, c.repo.band, s.strategy,
                 s.hud_overlay_enabled, s.hud_label_position, s.hud_background_mode)
        if state == self._rendered:
            return
        # 保持手工候选不变，贴片始终按画面槽位和当前分段、策略显示。
        ranked = c.recommendations if ids == c.card_slots else c.recommender.recommend_augments(
            c.hero_id, [aid for aid in ids if aid], c.picked_ids, strategy=s.strategy, expected_count=len(cards),
        )
        # 切屏时原生样式可能暂时设置失败。未显示的贴片需要在相同帧上重试。
        self._rendered = state if self.hud.update_cards(rect, cards, ranked) else None

    def close(self):
        self._closed = True
        self.timer.stop()
        self._suspend()
        self.preview_timer.stop()
        self._preview_rect = None
        self.hud.close()
