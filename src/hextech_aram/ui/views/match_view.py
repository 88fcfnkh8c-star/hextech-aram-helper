"""对局页按当前阶段切换内容，保留搜索、已选及各面板自己的滚动位置。"""

from PySide6.QtCore import QStringListModel, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QCompleter, QHBoxLayout, QLineEdit, QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from ...engine.recommender import hero_tier
from ..theme import (
    BAND_NAMES, CYAN, GOLD, MUTED, RARITY_COLORS, RARITY_NAMES, TEXT, TIER_COLORS,
    IconLabel, brand_icon, button, card, clear_layout, display_hero, label,
)
from .champ_select_view import ChampSelectView
from .live_match_view import LiveMatchView


class _Core(QWidget):
    """高分屏上按设备像素比绘制纹章，两侧淡出到卡片背景。"""

    def __init__(self):
        super().__init__()
        self.setFixedSize(220, 58)
        self.mark = brand_icon("hextech_emblem.png")

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            p.translate(self.rect().center())
            glow = QRadialGradient(0, 0, 45)
            glow.setColorAt(0, QColor(38, 224, 233, 115))
            glow.setColorAt(1, QColor(38, 224, 233, 0))
            p.fillRect(-45, -29, 90, 58, glow)
            self.mark.paint(p, -23, -23, 46, 46)
            trim = QLinearGradient(30, 0, 108, 0)
            trim.setColorAt(0, QColor(GOLD))
            trim.setColorAt(1, QColor(224, 172, 71, 0))
            p.setPen(QPen(trim, 1))
            for _ in range(2):
                p.drawLine(36, 0, 108, 0)
                p.save()
                p.translate(31, 0)
                p.rotate(45)
                p.drawRect(-2, -2, 4, 4)
                p.restore()
                p.rotate(180)


def _link(text):
    action = button(text)
    action.setStyleSheet(
        f"QPushButton {{border:none; background:transparent; color:{CYAN};"
        "padding:0 6px; font-size:12px; min-height:21px;}"
        f"QPushButton:hover {{color:{GOLD};}}"
    )
    return action


def _target(text, height, action):
    """图标与文字构成同一个可键盘激活的点击区域。"""
    target = button("")
    target.setAccessibleName(text)
    target.setToolTip(text)
    target.setStyleSheet(
        f"QPushButton {{min-height:{height}px; padding:0; border:0; background:transparent; border-radius:7px;}}"
        "QPushButton:hover, QPushButton:focus {background:#1A3551;}"
    )
    target.clicked.connect(action)
    return target


class MatchView(QStackedWidget):
    hero_requested = Signal(int)
    augment_requested = Signal(int)
    preview_requested = Signal()

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.idle = QWidget()
        self._standby()
        self.champ_view = ChampSelectView(controller)
        self.live_view = LiveMatchView(controller)
        self.picker_view = self.live_view.picker_view
        self._last_slots = ()
        for page in (self.idle, self.champ_view, self.live_view):
            scroll = QScrollArea()
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self.addWidget(scroll)
        controller.band_changed.connect(self._leaders)
        controller.data_changed.connect(self._leaders)
        controller.recommendations_changed.connect(self._stage)
        controller.phase_changed.connect(self._stage)
        self._stage()

    def set_wide(self, wide):
        self.picker_view.set_wide(wide)
        self.live_view.set_wide(wide)

    def _stage(self):
        c = self.controller
        # 手动识图也可在大厅与选人界面触发，识别成功后优先显示结果。
        if c.has_offer or c.phase in ("GameStart", "InProgress", "Augment", "EndOfGame"):
            index = 2
        elif c.phase == "ChampSelect":
            index = 1
        else:
            index = 0
        # 只在切换阶段或一组新候选出现时回顶，保留轮询、分段与策略更新时的阅读位置。
        slots = tuple((m.augment_id, m.name) for m in c.candidate_slots)
        new_cards = c.has_offer and self._last_slots != slots
        self._last_slots = slots
        if self.currentIndex() != index or new_cards:
            self.setCurrentIndex(index)
            self.currentWidget().verticalScrollBar().setValue(0)

    def _standby(self):
        root = QVBoxLayout(self.idle)
        root.setSpacing(6)
        root.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索英雄或海克斯，即时查胜率与搭配…")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedHeight(34)
        self.options = QStringListModel(self)
        self._targets = {}
        completer = QCompleter(self.options, self)
        completer.setCompletionMode(QCompleter.UnfilteredPopupCompletion)
        self.search.setCompleter(completer)
        self.search.textChanged.connect(self._suggest)
        completer.activated.connect(self._open_result)
        self.search.returnPressed.connect(self._open_result)
        root.addWidget(self.search)

        status = card()
        status.setStyleSheet(
            "QFrame#card {border:1px solid #2A4861; border-radius:12px;"
            "background:qradialgradient(cx:0.5,cy:0.15,radius:0.72,fx:0.5,fy:0.15,"
            "stop:0 #193F56,stop:0.47 #102A42,stop:1 #0E2037);}"
        )
        box = QVBoxLayout(status)
        box.setContentsMargins(4, 4, 4, 6)
        box.setSpacing(3)
        box.addStretch()
        box.addWidget(_Core(), 0, Qt.AlignCenter)
        box.addWidget(label("等待进入海克斯大乱斗", 16, TEXT, True), 0, Qt.AlignCenter)
        self.hint = label("", 12, MUTED)
        box.addWidget(self.hint, 0, Qt.AlignCenter)
        self.controller.settings_changed.connect(self._status)
        self._status()
        links = QHBoxLayout()
        links.addStretch()
        self.demo_button = _link("演练预览")
        self.demo_button.clicked.connect(lambda: self.controller.set_demo(True))
        links.addWidget(self.demo_button)
        links.addWidget(label("·", 13, MUTED, True))
        self.preview_button = _link("HUD 预览")
        self.preview_button.clicked.connect(self.preview_requested)
        links.addWidget(self.preview_button)
        links.addStretch()
        box.addLayout(links)
        box.addStretch()
        root.addWidget(status, 1)

        heroes = card()
        self.heroes = QVBoxLayout(heroes)
        self.heroes.setContentsMargins(7, 7, 7, 7)
        self.heroes.setSpacing(5)
        root.addWidget(heroes)
        augments = card()
        self.augments = QVBoxLayout(augments)
        self.augments.setContentsMargins(7, 7, 7, 7)
        self.augments.setSpacing(2)
        root.addWidget(augments)
        self._leaders()

    def _status(self):
        settings = self.controller.settings
        main = "进游戏自动隐藏主窗" if settings.hide_main_on_game_start else "进游戏保留主窗"
        hud = ("弹窗出现自动直贴推荐" if settings.hud_auto_scan else "后台扫卡已关闭")
        self.hint.setText(f"{main} · {hud if settings.hud_overlay_enabled else '直贴 HUD 已关闭'}")

    def _suggest(self, text):
        # 选中补全项时 Qt 先写入显示文字，再发出 activated。保留对应的 ID。
        if text in self._targets:
            return
        c = self.controller
        query = text.strip().casefold()
        self._targets = {}
        if query:
            roster = dict.fromkeys([h.hero_id for h in c.repo.list_heroes()] + list(c.repo.list_champions()))
            for hid in roster:
                h = display_hero(c.repo, hid)
                if query in f"{h.name} {h.title} {h.en_key} {hid}".casefold():
                    self._targets[f"英雄    {h.name} · {h.title}"] = self.hero_requested, hid
            for a in c.matcher.search(query):
                self._targets[f"{RARITY_NAMES[a.rarity]}    {a.name}"] = self.augment_requested, a.augment_id
        self.options.setStringList(list(self._targets))

    def _open_result(self, text=""):
        query = (text or self.search.text()).strip()
        if query and self._targets:
            signal, ident = self._targets.get(query, next(iter(self._targets.values())))
            self.search.clear()
            signal.emit(ident)

    def _heading(self, text, hint):
        row = QHBoxLayout()
        row.setContentsMargins(5, 0, 5, 0)
        row.addWidget(label(text, 13, GOLD, True))
        row.addStretch()
        row.addWidget(label(hint, 11, MUTED))
        return row

    def _leaders(self):
        c = self.controller
        self._suggest(self.search.text())
        clear_layout(self.heroes)
        clear_layout(self.augments)
        band = BAND_NAMES[c.repo.band]
        leaders = sorted(c.repo.list_heroes(), key=lambda h: h.win_rate, reverse=True)[:5]
        top_tier = all(hero_tier(h.win_rate) == "S+" for h in leaders)
        heading = "S+ 必选英雄" if top_tier else "高胜率英雄"
        self.heroes.addLayout(self._heading(heading, f"{band}  ·  TOP 5"))
        row = QHBoxLayout()
        row.setSpacing(2)
        for h in leaders:
            target = _target(f"{h.name} · 查看攻略", 79, lambda checked, hid=h.hero_id: self.hero_requested.emit(hid))
            col = QVBoxLayout(target)
            col.setContentsMargins(0, 2, 0, 2)
            col.setSpacing(1)
            color = TIER_COLORS[hero_tier(h.win_rate)]
            icon = IconLabel(c, "hero", h.hero_id, 38, border_color=color)
            for part in (icon, label(h.name, 12, TEXT, True, True), label(f"{h.win_rate:.1%}", 12, CYAN, True)):
                part.setAttribute(Qt.WA_TransparentForMouseEvents)
                part.setAlignment(Qt.AlignCenter)
                col.addWidget(part, 0, Qt.AlignCenter)
            row.addWidget(target, 1)
        self.heroes.addLayout(row)

        self.augments.addLayout(self._heading("热门海克斯", f"{band}  ·  TOP 5"))
        for a in c.recommender.list_global_augments()[:5]:
            target = _target(f"{a.name} · 查看适配英雄", 31,
                             lambda checked, aid=a.augment_id: self.augment_requested.emit(aid))
            line = QHBoxLayout(target)
            line.setContentsMargins(5, 3, 5, 3)
            line.setSpacing(8)
            color = RARITY_COLORS[a.rarity]
            rate = f"{a.weighted_win_rate:.1%}" if a.total_games else "—"
            for i, part in enumerate((
                IconLabel(c, "augment", a.augment_id, 25, border_color=color),
                label(a.name, 13, TEXT, True), label(f"●  {RARITY_NAMES[a.rarity]}", 11, color),
                label(rate, 14, CYAN, True), label("›", 15, MUTED),
            )):
                part.setAttribute(Qt.WA_TransparentForMouseEvents)
                line.addWidget(part, int(i == 1))
            self.augments.addWidget(target)
