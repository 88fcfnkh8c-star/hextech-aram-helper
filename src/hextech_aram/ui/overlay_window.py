"""独立的可拖动游戏浮窗，推荐顺序与主窗口共用同一份结果。"""

from PySide6.QtCore import QRectF, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLayout, QSlider, QVBoxLayout, QWidget

from ..engine import hero_tier
from .theme import (
    AMBER, CYAN, GOLD, MUTED, RED, TEXT, TIER_COLORS, IconLabel, badge, button, card,
    clear_layout, display_hero, emblem, label, swap_badge,
)


class _TitleBar(QWidget):
    def __init__(self):
        super().__init__()
        self.offset = None
        self.setCursor(Qt.SizeAllCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.offset = event.globalPosition().toPoint() - self.window().pos()

    def mouseMoveEvent(self, event):
        if self.offset is not None:
            self.window().move(event.globalPosition().toPoint() - self.offset)

    def mouseReleaseEvent(self, event):
        self.offset = None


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
        self.setStyleSheet("QPushButton {min-height:18px; padding:2px 6px; font-size:12px;}")
        self.collapsed = False
        layout = QVBoxLayout(self)
        layout.setSizeConstraints(QLayout.SetNoConstraint, QLayout.SetFixedSize)
        layout.setContentsMargins(8, 4, 8, 5)
        layout.setSpacing(4)
        self.bar = _TitleBar()
        self.bar.setFixedHeight(27)
        title = QHBoxLayout(self.bar)
        title.setContentsMargins(0, 0, 0, 0)
        title.setSpacing(5)
        title.addWidget(emblem(20))
        self.heading = label("", 13, GOLD, True)
        title.addWidget(self.heading, 1)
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
        line.setFixedHeight(2)
        line.setStyleSheet("border:none; background:qlineargradient(x1:0,y1:0,x2:1,y2:0,"
                           "stop:0 #604B31,stop:0.4 #FFD88D,stop:0.72 #BB8C49,stop:1 #443C33);")
        box.addWidget(line)
        self.ocr_feedback = label("", 12, AMBER, wrap=True)
        self.ocr_feedback.hide()
        box.addWidget(self.ocr_feedback)
        controller.ocr_finished.connect(self._ocr_result)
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
        layout.addWidget(self.body)
        self.confirm_buttons = []
        self._last_content = None
        self._refresh_timer = QTimer(self, singleShot=True, interval=0)
        self._refresh_timer.timeout.connect(self.refresh)
        for signal in (controller.mode_changed, controller.phase_changed, controller.live_changed,
                       controller.select_changed, controller.recommendations_changed):
            signal.connect(self._refresh_timer.start)
        controller.settings_changed.connect(self._settings)
        controller.ocr_busy_changed.connect(self._settings)
        self._settings()
        self.refresh()
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.move(area.right() - self.width() - 20, area.top() + 60)

    def _settings(self):
        c = self.controller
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
        count = sum(m.matched for m in matches)
        if not count:
            self.ocr_feedback.setText("未识别到海克斯，请重试或打开主窗口校准。")
        else:
            self.ocr_feedback.setText(f"已识别 {count} / 3 张，请对照游戏核对名称。")
        self.ocr_feedback.setVisible(count < 3 or any(m.low_confidence for m in matches))

    def paintEvent(self, event):
        # 透明顶层窗口由绘制器负责圆角、底色和细边，避免透出下层游戏画面。
        rect = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        surface = QLinearGradient(rect.topLeft(), rect.bottomRight())
        edge = QLinearGradient(rect.topLeft(), rect.topRight())
        for offset, fill, border in ((0., "#122942", "#765437"), (.4, "#0B192C", "#FFDA91"),
                                     (1., "#071121", "#8A6E48")):
            surface.setColorAt(offset, QColor(fill))
            edge.setColorAt(offset, QColor(border))
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setBrush(surface)
            painter.setPen(QPen(edge, 1))
            painter.drawRoundedRect(rect, 9, 9)

    def showEvent(self, event):
        self.refresh()
        super().showEvent(event)
        self.visibility_changed.emit(True)

    def hideEvent(self, event):
        super().hideEvent(event)
        self.visibility_changed.emit(False)

    def toggle_collapsed(self):
        self.collapsed = not self.collapsed
        self.body.setVisible(not self.collapsed)
        self.collapse_button.setText("展开" if self.collapsed else "收起")
        self.adjustSize()

    def refresh(self):
        c = self.controller
        # 局内时间和选人倒计时不改变浮窗内容，避免轮询打断用户正在点击的按钮。
        key = (c.phase, c.game_mode, c.demo, c.hero_id, c.repo.band, id(c.repo.bundle), c.recommendations,
               c.champ_select.hero_id if c.champ_select else None, c.champ_advice,
               c.build_advice, c.picked_ids, c.last_record)
        if self._last_content == key:
            return
        self._last_content = key
        clear_layout(self.content)
        self.confirm_buttons.clear()
        self.demo_button.setText("退出演练" if c.demo else "演练模式")
        if c.recording_disabled:
            self.content.addWidget(label(c.recording_disabled, 13, AMBER, wrap=True))
        if c.recommendations:
            title = "海克斯推荐"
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
            self.content.addWidget(label(f"本局已选 {len(c.picked_ids)} 张，可继续抽取或进入混战", 13, MUTED))
            play = button("进入局内混战")
            play.clicked.connect(lambda: c.demo_live())
            self.content.addWidget(play)
        else:
            title = "助手待机"
            text = {"Lobby": "客户端已连接，等待英雄选择", "InProgress": "正在读取局内战况",
                    "ChampSelect": "等待选人数据"}.get(c.phase, "等待 LOL 客户端")
            self.content.addWidget(label(text, 14, MUTED))
        self.heading.setText(f"{'演练 · ' if c.demo else ''}{title}")
        self.adjustSize()

    def _augments(self):
        c = self.controller
        for i, rec in enumerate(c.recommendations):
            meta = c.repo.get_augment(rec.augment_id)
            panel = card(rec.is_best)
            box = QVBoxLayout(panel)
            box.setContentsMargins(7, 5, 7, 5)
            box.setSpacing(4)
            top = QHBoxLayout()
            top.setSpacing(4)
            top.addWidget(IconLabel(c, "augment", rec.augment_id, 24, GOLD if rec.is_best else None))
            top.addWidget(label(meta.name if meta else str(rec.augment_id), 13, TEXT, True, True), 1)
            position = f"第 {i+1} 名" if rec.games else "未评级"
            top.addWidget(badge("TOP PICK" if rec.is_best else position, GOLD if rec.is_best else MUTED))
            if rec.tier:
                top.addWidget(badge(rec.tier, TIER_COLORS[rec.tier]))
            box.addLayout(top)
            row = QHBoxLayout()
            if rec.games:
                rate = label(f"{rec.smoothed_win_rate:.1%}", 16, GOLD if rec.is_best else TEXT, True)
                rate.setToolTip("平滑胜率")
                row.addWidget(rate)
                delta = label(f"{rec.delta_win_rate:+.1%}", 12, RED if rec.delta_win_rate < 0 else CYAN)
                delta.setToolTip("相对英雄基准胜率的变化")
                row.addWidget(delta)
                if rec.low_sample:
                    row.addWidget(label("低样本", 12, AMBER))
            else:
                row.addWidget(label("暂无分段样本", 12, MUTED))
            row.addStretch()
            pick = button("确认已选", "primary" if rec.is_best else "")
            pick.clicked.connect(lambda checked=False, aid=rec.augment_id: c.confirm_pick(aid))
            row.addWidget(pick)
            self.confirm_buttons.append(pick)
            box.addLayout(row)
            self.content.addWidget(panel)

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
        self.content.addWidget(label(advice.threat_summary, 13, AMBER, True, True))
        self.content.addWidget(label(advice.reasons[1], 13, CYAN, wrap=True))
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
            self.content.addLayout(row)
        for reason in advice.reasons[2:5]:
            self.content.addWidget(label(reason, 12, MUTED, wrap=True))
