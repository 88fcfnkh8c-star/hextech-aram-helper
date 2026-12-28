"""独立的可拖动游戏浮窗，推荐顺序与主窗口共用同一份结果。"""

from PySide6.QtCore import QEvent, QRect, QRectF, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLayout, QScrollArea, QSlider, QVBoxLayout, QWidget

from ..config import DEFAULT_CARD_TITLE_REGIONS, DEFAULT_FOUR_CARD_TITLE_REGIONS
from ..engine import hero_tier
from ..engine.recommender import all_reroll
from ..monitor import window_tracker as tracker
from ..ocr.game_scanner import probe_regions_for
from .augment_copy import (
    NO_SAMPLE, action_icon, action_key, card_stats, confirm_text, recognition_feedback, slot_label, tier_text,
)
from .cute_icons import cute_icon_label
from .build_routes import route_switcher
from .game_hud import (
    _REROLL_BOTTOM, _REROLL_TOP, _free_regions, _logical_box, _physical_box, _title_rect, ensure_topmost, threat_tags,
)
from .theme import (
    AMBER, BAND_NAMES, CYAN, GOLD, MUTED, RED, TEXT, TIER_COLORS, IconLabel, TitleBar, badge, button, card,
    augment_badge, augment_comment, clear_layout, display_hero, emblem, label, mystery_card, reroll_banner, swap_badge,
)


class OverlayWindow(QFrame):
    visibility_changed = Signal(bool)

    def __init__(self, controller):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.controller = controller
        self.setWindowTitle("海克斯助手 · 游戏浮窗")
        self.setObjectName("overlay")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedWidth(304)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet("""
            QFrame#overlay { background: transparent; border: 1px solid transparent; border-radius: 14px; }
            QPushButton { min-height:18px; padding:2px 6px; font-size:12px; border-radius:9px; }
            QScrollBar:vertical { width:5px; }
            QScrollBar::handle:vertical { background:#496486; border-radius:2px; }
        """)
        self.collapsed = False
        self._dragged = self._placing = False
        self._game_rect, self._detected = None, ()
        self._placement_timer = QTimer(self, singleShot=True, interval=0)
        self._placement_timer.timeout.connect(self._avoid_game)
        layout = QVBoxLayout(self)
        layout.setSizeConstraints(QLayout.SetNoConstraint, QLayout.SetFixedSize)
        layout.setContentsMargins(8, 4, 8, 5)
        layout.setSpacing(4)
        self.bar = TitleBar()
        self.bar.drag_finished.connect(self._mark_dragged)
        self.bar.setCursor(Qt.SizeAllCursor)
        self.bar.setFixedHeight(27)
        title = QHBoxLayout(self.bar)
        title.setContentsMargins(0, 0, 0, 0)
        title.setSpacing(5)
        title.addWidget(emblem(20))
        self.heading = label("", 13, GOLD, True)
        title.addWidget(self.heading, 1)
        self.profile = label("", 11, MUTED)
        title.addWidget(self.profile)
        self.collapse_button = button("收起")
        self.collapse_button.clicked.connect(self.toggle_collapsed)
        title.addWidget(self.collapse_button)
        close = button("隐")
        close.setToolTip("隐藏浮窗")
        close.clicked.connect(controller.dismiss_ocr_overlay)
        close.clicked.connect(self.hide)
        title.addWidget(close)
        layout.addWidget(self.bar)
        self.body = QWidget()
        box = QVBoxLayout(self.body)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(6)
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet("border:none; background:qlineargradient(x1:0,y1:0,x2:1,y2:0,"
                           "stop:0 #193750,stop:0.36 #51CBCB,stop:0.66 #AD9568,stop:1 #24334B);")
        box.addWidget(line)
        self.ocr_feedback = label("", 12, AMBER, wrap=True)
        self.ocr_feedback.hide()
        box.addWidget(self.ocr_feedback)
        controller.ocr_finished.connect(self._ocr_result)
        controller.ocr_error.connect(self._ocr_error)
        controller.recommendations_changed.connect(self.ocr_feedback.hide)
        controller.phase_changed.connect(self.ocr_feedback.hide)
        self.content = QVBoxLayout()
        self.content.setSpacing(5)
        box.addLayout(self.content)
        tools = QHBoxLayout()
        self.ocr_button = button("", "accent")
        self.ocr_button.clicked.connect(lambda: controller.request_ocr())
        self.main_button = button("主窗口")
        self.main_button.clicked.connect(controller.open_main.emit)
        self.demo_button = button("")
        self.demo_button.clicked.connect(lambda: controller.set_demo(not controller.demo))
        for widget in (self.ocr_button, self.main_button, self.demo_button):
            tools.addWidget(widget, 1)
        box.addLayout(tools)
        opacity = QHBoxLayout()
        opacity.addWidget(label("透明度", 12, MUTED))
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(30, 100)
        self.slider.valueChanged.connect(lambda n: controller.set_opacity(n / 100))
        opacity.addWidget(self.slider)
        self.percent = label("", 12, MUTED)
        opacity.addWidget(self.percent)
        box.addLayout(opacity)
        # 避让标题时只压缩可滚动的正文，保留拖动条、识别反馈和每张卡的操作入口。
        self._scroll = QScrollArea()
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setWidget(self.body)
        self.body.installEventFilter(self)
        self._body_height = 0
        layout.addWidget(self._scroll)
        self.confirm_buttons = []
        self._last_content = None
        self._refresh_timer = QTimer(self, singleShot=True, interval=0)
        self._refresh_timer.timeout.connect(self.refresh)
        for signal in (controller.mode_changed, controller.phase_changed, controller.connection_changed,
                       controller.live_changed,
                       controller.select_changed, controller.recommendations_changed):
            signal.connect(self._refresh_timer.start)
        controller.settings_changed.connect(self._settings)
        controller.ocr_busy_changed.connect(self._settings)
        self._settings()
        self.refresh()
        self._fit_content()
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.move(area.right() - self.width() - 20, area.top() + 60)

    def _settings(self):
        c = self.controller
        strategy = "追胡" if c.settings.strategy == "highroll" else "稳健"
        self.profile.setText(f"{BAND_NAMES[c.settings.band]} · {strategy}")
        with QSignalBlocker(self.slider):
            self.slider.setValue(round(c.settings.overlay_opacity * 100))
        self.percent.setText(f"{self.slider.value()}%")
        self.setWindowOpacity(c.settings.overlay_opacity)
        hotkey = c.settings.ocr_hotkey
        text = f"识别 {hotkey}" if len(hotkey) < 8 else "识别海克斯"
        self.ocr_button.setText("识别中…" if c.ocr_busy else text)
        self.ocr_button.setToolTip(f"截屏识别海克斯  {c.settings.ocr_hotkey}")
        self.ocr_button.setEnabled(not c.ocr_busy)

    def _ocr_result(self, matches):
        feedback = recognition_feedback(matches, overlay=True)
        self.ocr_feedback.setText(feedback)
        self.ocr_feedback.setVisible(bool(feedback))
        self._scroll.verticalScrollBar().setValue(0)

    def _ocr_error(self, message):
        self.refresh()
        self.ocr_feedback.setText(message)
        self.ocr_feedback.show()
        if self.collapsed:
            self.toggle_collapsed()
        self._scroll.verticalScrollBar().setValue(0)

    def eventFilter(self, obj, event):
        if obj is self.body and event.type() == QEvent.LayoutRequest:
            # 新插入的卡片在 Qt 投递布局事件时才可见，此时才能量出折行后的高度。
            self._fit_content()
        return super().eventFilter(obj, event)

    def _fit_content(self):
        self.body.layout().activate()
        width = self.contentsRect().marginsRemoved(self.layout().contentsMargins()).width()
        height = max(self.body.heightForWidth(width), self.body.sizeHint().height(),
                     self.body.minimumSizeHint().height())
        if self._body_height != height:
            self._body_height = height
            self._set_scroll_height(height)
            if self.isVisible():
                self._avoid_game()

    def _set_scroll_height(self, height):
        policy = Qt.ScrollBarAsNeeded if height < self._body_height else Qt.ScrollBarAlwaysOff
        self._scroll.setVerticalScrollBarPolicy(policy)
        self._scroll.setFixedHeight(height)
        self.layout().activate()

    def paintEvent(self, event):
        # 透明顶层窗口由绘制器负责圆角、底色和细边，避免透出下层游戏画面。
        rect = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        surface = QLinearGradient(rect.topLeft(), rect.bottomRight())
        edge = QLinearGradient(rect.topLeft(), rect.topRight())
        for offset, fill, border in ((0., "#102B42", "#634C31"), (.4, "#07101E", "#B99B66"),
                                     (1., "#0C1A30", "#5E4D37")):
            surface.setColorAt(offset, QColor(fill))
            edge.setColorAt(offset, QColor(border))
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setBrush(surface)
            painter.setPen(QPen(edge, 1))
            painter.drawRoundedRect(rect, 14, 14)

    def showEvent(self, event):
        self.refresh()
        super().showEvent(event)
        self._avoid_game()
        self.ensure_topmost()
        self.visibility_changed.emit(True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.isVisible() and not self._placing:
            self._placement_timer.start()

    def _mark_dragged(self):
        self._dragged = True

    def _avoid_game(self):
        self._placement_timer.stop()
        if self._dragged or self.bar.dragging or not self.isVisible():
            return
        window = tracker.find_lol_game_window()
        if tracker.is_usable_game_window(window):
            rect = window[1]
            self.avoid_cards(rect, self._detected if rect == self._game_rect else ())
        elif self._scroll.height() < self._body_height:
            self._set_scroll_height(self._body_height)

    def avoid_cards(self, rect, detected):
        """浮窗和扫描器在同一物理坐标系内避让校准标题和实测卡位。"""
        if self._dragged or self.bar.dragging or self._placing:
            return
        self._game_rect, self._detected = rect, tuple(detected)
        game = QRect(rect.left, rect.top, rect.width, rect.height)
        calibrated = self.controller.settings.card_title_regions
        regions = probe_regions_for(rect.width, rect.height, calibrated)
        if tuple(calibrated) == DEFAULT_CARD_TITLE_REGIONS:
            # 识别前也给四卡的两侧留出空间，否则右上角浮窗可能挡住最后一张。
            regions += probe_regions_for(rect.width, rect.height, DEFAULT_FOUR_CARD_TITLE_REGIONS)
        columns = [_title_rect(game, region) for region in regions] + list(self._detected)
        # 重随骰子和卡片同列，在校准框和实测卡位下方都留出点击区域。
        top = game.top() + round(_REROLL_TOP * game.height())
        bottom = game.top() + round(_REROLL_BOTTOM * game.height())
        blocked = columns + [QRect(box.left(), top, box.width(), bottom - top + 1) for box in columns]
        screen = self.screen()
        area = _physical_box(screen.availableGeometry(), screen)
        current = _physical_box(self.frameGeometry(), screen)
        if (area.contains(current) and not any(current.intersects(box) for box in blocked)
                and (self.collapsed or self._scroll.height() == self._body_height)):
            return
        # 优先完整保留正文，其次尽量靠右上。为分数缩放的像素取整留出余量。
        dpr = screen.devicePixelRatio()
        chrome = self.layout().totalSizeHint().height() - (0 if self.collapsed else self._scroll.minimumHeight())
        desired = chrome + (0 if self.collapsed else self._body_height)
        best, target = (0, 0), None
        for free in _free_regions(area, blocked):
            free.adjust(3, 3, -3, -3)
            height = min(desired, int(free.height() / dpr))
            score = (height, free.right() - area.right() + area.top() - free.top())
            if free.width() < current.width() or height < chrome or score <= best:
                continue
            best = score
            target = QRect(free.right() + 1 - current.width(), free.top(), current.width(), round(height * dpr))
        if target is None:
            return
        self._placing = True
        try:
            if not self.collapsed:
                self._set_scroll_height(best[0] - chrome)
            self.move(_logical_box(target, screen.geometry().topLeft(), dpr).topLeft())
        finally:
            self._placing = False

    def ensure_topmost(self):
        if self.isVisible():
            ensure_topmost(self)

    def hideEvent(self, event):
        super().hideEvent(event)
        self.visibility_changed.emit(False)

    def toggle_collapsed(self):
        self.collapsed = not self.collapsed
        self._scroll.setVisible(not self.collapsed)
        self.collapse_button.setText("展开" if self.collapsed else "收起")
        self.adjustSize()

    def refresh(self):
        c = self.controller
        # 局内时间和选人倒计时不改变浮窗内容，避免轮询打断用户正在点击的按钮。
        key = (c.phase, c.game_mode, c.connection_text, c.hero_id, c.repo.band, id(c.repo.bundle), c.recommendations,
               c.candidate_slots, c.identity_unconfirmed, c.is_loading,
               c.champ_select.hero_id if c.champ_select else None, c.champ_advice,
               c.build_advice, c.selected_build_index, c.picked_ids, c.last_record)
        if self._last_content == key:
            return
        self._last_content = key
        clear_layout(self.content)
        self.confirm_buttons.clear()
        self.demo_button.setText("退出演练" if c.demo else "演练模式")
        if c.recording_disabled:
            self.content.addWidget(label(c.recording_disabled, 13, AMBER, wrap=True))
        if (not c.identity_unconfirmed and not c.is_loading
                and (c.recommendations or any(slot.known_untracked for slot in c.candidate_slots))):
            title = "海克斯小军师"
            self._augments()
        elif c.phase == "EndOfGame":
            title = "模拟结算" if c.demo else "对局结算"
            record = c.last_record
            if record:
                player = record.player
                result = "胜利" if record.won else "失败"
                self.content.addWidget(label(
                    f"{result}    {player.kills} / {player.deaths} / {player.assists}",
                    18, CYAN if record.won else RED, True))
                if not c.recording_disabled:
                    self.content.addWidget(label("模拟对局可在战绩页写入" if c.demo else "已记录个人战绩", 13, MUTED))
            elif not c.recording_disabled:
                self.content.addWidget(label("正在等待结算数据", 13, MUTED))
        elif c.live_match and c.build_advice:
            title = "局内混战"
            self._live()
        elif c.phase == "ChampSelect" and c.champ_advice:
            title = "选人监控"
            self._selection()
        elif c.demo:
            title = "海克斯三选一"
            self.content.addWidget(label(f"本局拿下 {len(c.picked_ids)} 张啦！再抽一轮还是上桥开团？", 13, MUTED, wrap=True))
            play = button("进入局内混战")
            play.clicked.connect(lambda: c.demo_live())
            self.content.addWidget(play)
        else:
            title = "对局加载中" if c.is_loading else "助手待机"
            text = "等待选人数据" if c.phase == "ChampSelect" else c.connection_text
            self.content.addWidget(label(text, 14, MUTED, wrap=True))
        self.heading.setText(f"{'演练 · ' if c.demo else ''}{title}")
        self._scroll.verticalScrollBar().setValue(0)

    def _augments(self):
        c = self.controller
        total = len(c.candidate_slots)
        if len(c.recommendations) == total and all_reroll(c.recommendations):
            self.content.addWidget(reroll_banner(total))
        for rec in c.recommendations:
            meta = c.repo.get_augment(rec.augment_id)
            preferred = action_key(rec) == "首选"
            panel = card(preferred)
            panel.setToolTip("\n".join(rec.reasons))
            box = QVBoxLayout(panel)
            box.setContentsMargins(7, 5, 7, 5)
            box.setSpacing(2)
            top = QHBoxLayout()
            top.setSpacing(4)
            top.addWidget(IconLabel(c, "augment", rec.augment_id, 24, GOLD if preferred else None))
            top.addWidget(label(slot_label(c.card_slots.index(rec.augment_id), total), 12, MUTED, True))
            top.addWidget(label(meta.name if meta else str(rec.augment_id), 13, TEXT, True, True), 1)
            top.addWidget(cute_icon_label(action_icon(rec)))
            top.addWidget(augment_badge(rec))
            stats = card_stats(rec)
            if stats and stats.tier:
                top.addWidget(badge(tier_text(rec), TIER_COLORS[stats.tier]))
            box.addLayout(top)
            row = QHBoxLayout()
            if stats:
                rate = label(stats.rate_text, 18, GOLD if preferred else TEXT, True)
                rate.setToolTip(stats.rate_hint)
                row.addWidget(rate)
                delta = label(stats.delta_text, 12, RED if stats.delta is not None and stats.delta < 0 else CYAN)
                delta.setToolTip(stats.delta_hint)
                row.addWidget(delta)
            else:
                row.addWidget(label(NO_SAMPLE, 12, MUTED))
            row.addStretch()
            pick = button(confirm_text(rec, overlay=True), "primary" if preferred else "")
            pick.clicked.connect(lambda checked=False, aid=rec.augment_id: c.confirm_pick(aid))
            row.addWidget(pick)
            self.confirm_buttons.append(pick)
            box.addLayout(row)
            box.addLayout(augment_comment(c, rec))
            self.content.addWidget(panel)
        for i, slot in enumerate(c.candidate_slots):
            if slot.known_untracked:
                self.content.addWidget(mystery_card(slot_label(i, total), slot.name))

    def _selection(self):
        c = self.controller
        advice = c.champ_advice

        def hero_row(ident, rec=None):
            current = rec is None
            hero = c.repo.get_hero(ident)
            info = hero or display_hero(c.repo, ident)
            row = QHBoxLayout()
            row.addWidget(IconLabel(c, "hero", ident, 32 if current else 25))
            name = info.name if info else "待选"
            row.addWidget(label(name, 15 if current else 13, TEXT, current, wrap=True), 1)
            if hero:
                tier = hero_tier(hero.win_rate)
                row.addWidget(label(f"{hero.win_rate:.2%}", 14, CYAN))
                row.addWidget(badge(tier, TIER_COLORS[tier]))
            if rec:
                row.addWidget(swap_badge(rec))
            self.content.addLayout(row)

        hero_row(c.champ_select.hero_id or 0)
        self.content.addWidget(label(" · ".join(advice.weaknesses) or "阵容较均衡", 13, AMBER, wrap=True))
        self.content.addWidget(label("候补池推荐" if advice.bench else "暂无候补英雄", 12, MUTED))
        for rec in advice.bench[:3]:
            hero_row(rec.target_hero_id, rec)

    def _live(self):
        c = self.controller
        advice = c.build_advice
        hero = display_hero(c.repo, advice.hero_id)
        row = QHBoxLayout()
        row.addWidget(IconLabel(c, "hero", advice.hero_id, 34, CYAN))
        title = QVBoxLayout()
        title.setSpacing(1)
        title.addWidget(label(hero.name if hero else str(advice.hero_id), 14, TEXT, True))
        threats = label(threat_tags(advice.threats), 12, CYAN, True, True)
        threats.setToolTip(advice.threat_summary)
        title.addWidget(threats)
        row.addLayout(title, 1)
        self.content.addLayout(row)
        if len(advice.routes) > 1:
            self.content.addWidget(route_switcher(c, advice, compact=True))
        if not advice.core_items:
            self.content.addWidget(label("暂无核心出装数据", 12, MUTED))
        for ident in advice.core_items:
            row = QHBoxLayout()
            color = GOLD if ident == advice.next_item else CYAN if ident in advice.completed_items else None
            row.addWidget(IconLabel(c, "item", ident, 24, color))
            item = c.repo.get_item(ident)
            row.addWidget(label(item.name if item else str(ident), 13), 1)
            if ident == advice.next_item:
                row.addWidget(badge("下一件"))
            elif ident in advice.completed_items:
                row.addWidget(badge("已完成", CYAN))
            elif ident in advice.blocked_items:
                row.addWidget(badge("与已购互斥", RED))
            self.content.addLayout(row)
        if advice.optional_items:
            row = QHBoxLayout()
            row.addWidget(badge("备选", CYAN))
            for ident in advice.optional_items[:5]:
                row.addWidget(IconLabel(c, "item", ident, 26))
            row.addStretch()
            self.content.addLayout(row)
        if advice.reasons[2:]:
            note = label(advice.reasons[2], 12, MUTED, wrap=True)
            note.setToolTip("\n".join(advice.reasons[2:]))
            self.content.addWidget(note)
