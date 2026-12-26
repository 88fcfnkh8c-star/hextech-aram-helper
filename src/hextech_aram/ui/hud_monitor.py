"""在游戏前台轮询只读输入，将抓图和识别串行交给已有的 OCR 工作线程。"""

from time import monotonic

from PySide6.QtCore import QObject, QTimer

from ..engine import DemoSimulator
from ..models import DetectedHudCard, LiveMatchState, LivePlayerState
from ..monitor import window_tracker as tracker
from ..ocr import GameAugmentScanner
from ..ocr.augment_matcher import HIGH_CONFIDENCE
from .game_hud import GameHud, _screen_for


def _in_corner(rect, position, cursor):
    if cursor is None:
        return False
    x, y = cursor
    distance = x - rect.left if position == "top_left" else rect.left + rect.width - 1 - x
    corner_x = rect.left if position == "top_left" else rect.left + rect.width - 1
    screen = _screen_for(tracker.WindowRect(corner_x, rect.top, 1, 1))
    side = round(48 * screen.devicePixelRatio()) if screen else 48
    return 0 <= distance < min(side, rect.width) and 0 <= y - rect.top < min(side, rect.height)


class HudMonitor(QObject):
    def __init__(self, controller, main_window):
        super().__init__(main_window)
        self.controller = c = controller
        self.hud = GameHud(c, main_window)
        self.paused = self.busy = False
        self._scanner = self._context = self._owned_input = None
        self._rendered = None
        self._retry_at = 0
        self._corner_until = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        # 按键松开时不等下一帧 OCR。只有游戏在前台时才启用快速轮询。
        self.peek_timer = QTimer(self, interval=40)
        self.peek_timer.timeout.connect(self._peek_tick)
        self.preview_timer = QTimer(self, singleShot=True, interval=5000)
        self.preview_timer.timeout.connect(self.stop_preview)
        self._preview_rect = None
        c.phase_changed.connect(self._schedule)
        c.mode_changed.connect(self._schedule)
        c.settings_changed.connect(self._settings_changed)
        c.capturing.connect(self._capture)
        self._schedule()

    def preview_hud(self, rect=None):
        """再点一次提前收起。预览不切换演练模式，也不提交模拟候选或已选记录。"""
        if self._preview_rect is not None:
            self.stop_preview()
            return
        c = self.controller
        if c.closed or c.calibrating or c.ocr_busy:
            return
        if rect is None:
            screen = self.hud.main_window.screen()
            area = screen.geometry()
            size = area.size() * screen.devicePixelRatio()
            rect = tracker.WindowRect(area.x(), area.y(), size.width(), size.height())
        self.timer.stop()
        self.peek_timer.stop()
        self._scanner = self._rendered = None
        self._preview_rect = rect
        self._draw_preview()
        self.preview_timer.start()

    def _draw_preview(self):
        c = self.controller
        # 从当前分段的真实样本中选高、中、低三张。独立种子不消耗演练的随机序列。
        hero = c.repo.list_heroes()[0].hero_id
        pool = c.recommender.recommend_augments(
            hero, [row.augment_id for row in c.repo.get_hero_augments(hero)], strategy=c.settings.strategy)
        sample = pool
        if len(pool) >= 3:
            middle = min(pool[1:-1], key=lambda r: (r.action_label != "可选", bool(r.linked_items),
                                                    abs(r.delta_win_rate - .015)))
            sample = (pool[0], middle, pool[-1])
        ids = [rec.augment_id for rec in sample]
        cards = tuple(DetectedHudCard(i, ids[i] if i < len(ids) else None, "", 1, region)
                      for i, region in enumerate(c.settings.card_title_regions))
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
        if self._preview_rect is not None:
            self._draw_preview()
        else:
            self._schedule()

    def _schedule(self):
        c = self.controller
        if self._preview_rect is not None:
            self._preview_rect = None
            self.preview_timer.stop()
            self.hud.hide()
        self.timer.stop()
        if self.paused or c.closed or c.demo:
            self._reset()
        elif c.phase != "InProgress" or c.is_other_mode:
            self._reset()
            if c.settings.dock_to_client and c.phase in ("Lobby", "ChampSelect"):
                self.timer.start(1000)
        else:
            if not c.settings.hud_auto_scan:
                self._reset()
                if not c.settings.peek_hotkey and not c.settings.corner_trigger_enabled:
                    return
            self.timer.start(200)

    def _capture(self, active):
        if active:
            self.stop_preview()
            self._rendered = None
            self.hud.hide()

    def _clear_candidates(self):
        c = self.controller
        # 手工搜索、F8 或局内接口已经接管候选时，不清空玩家正在核对的结果。
        if self._owned_input == c._input_generation and not c.closed:
            c.set_candidates(())
        self._owned_input = None

    def _reset(self):
        # 失焦时可能仍在识别，丢弃扫描器，旧回调依靠实例身份失效。
        self.peek_timer.stop()
        self._corner_until = 0
        self._scanner = self._context = self._rendered = None
        self._clear_candidates()
        self.hud.hide()

    def pause(self, value):
        self.paused = value
        self._schedule()

    def _scan_context(self, window):
        c = self.controller
        return (window, c._game_generation, c.hero_id, c.matcher, tuple(c.settings.card_title_regions))

    def _peek_tick(self):
        c = self.controller
        window = tracker.find_lol_game_window()
        if c.closed or c.calibrating or not window or not window[2] or self._scan_context(window) != self._context:
            self._reset()
        elif not c.ocr_busy:
            self._peek(window[1])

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
        if self._preview_rect is not None:
            return
        if c.closed or c.demo or self.paused or c.calibrating:
            self._reset()
            return
        if c.phase in ("Lobby", "ChampSelect") and s.dock_to_client:
            client = tracker.find_lol_client_window()
            if client and client[2]:
                self.hud.dock(client[1])
            return
        if c.phase != "InProgress" or c.is_other_mode:
            self._reset()
            return
        window = tracker.find_lol_game_window()
        if not window or not window[2]:
            self._reset()
            return
        rect = window[1]
        context = self._scan_context(window)
        if self._context != context:
            self._reset()
            self._context = context
        if c.ocr_busy:
            return

        self._peek(rect)
        if s.peek_hotkey or s.corner_trigger_enabled:
            self.peek_timer.start()
        else:
            self.peek_timer.stop()
        if not s.hud_auto_scan or self.busy or monotonic() < self._retry_at:
            return
        if self._scanner is None:
            self._scanner = GameAugmentScanner(c.ocr, c.matcher, s.card_title_regions)
        scanner = self._scanner
        generation = c._input_generation
        self.busy = True

        def scan():
            # 排队期间若已切出游戏，不截取别的程序。
            if self._scanner is scanner and tracker.find_lol_game_window() == window:
                return scanner.scan_frame(rect)

        def done(result, error):
            self.busy = False
            if self._scanner is not scanner:
                return
            if (not s.hud_auto_scan or c.closed or c.calibrating
                    or self._scan_context(tracker.find_lol_game_window()) != context):
                self._reset()
                return
            if error:
                self._retry_at = monotonic() + 15
                self._reset()
                c.notice.emit(f"自动识别暂不可用，稍后重试。{error}")
                return
            if result is None:
                self._reset()
                return
            if not c.ocr_busy and c._input_generation == generation:
                self._display(rect, result)

        c.tasks.submit("ocr", scan, done)

    def _display(self, rect, result):
        c = self.controller
        s = c.settings
        if not result.active:
            if self._rendered is not None or self._owned_input is not None:
                self._clear_candidates()
                self.hud.update_cards(rect, (), [])
                self._rendered = None
            return
        ids = tuple(card.augment_id if card.confidence >= HIGH_CONFIDENCE else None for card in result.cards)
        if ids != c.card_slots and (not c.candidate_ids or self._owned_input == c._input_generation):
            c.set_candidates(ids)
            self._owned_input = c._input_generation
        state = (result.cards, c._input_generation, c.picked_ids, c.repo.band, s.strategy,
                 s.hud_overlay_enabled, s.hud_label_position, s.hud_background_mode)
        if state == self._rendered:
            return
        # 保持手工候选不变，贴片始终按画面槽位和当前分段、策略显示。
        ranked = c.recommendations if ids == c.card_slots else c.recommender.recommend_augments(
            c.hero_id, [aid for aid in ids if aid], c.picked_ids, strategy=s.strategy)
        self.hud.update_cards(rect, result.cards, ranked)
        self._rendered = state

    def close(self):
        self.timer.stop()
        self.peek_timer.stop()
        self.preview_timer.stop()
        self._preview_rect = None
        self._scanner = None
        self.hud.close()
