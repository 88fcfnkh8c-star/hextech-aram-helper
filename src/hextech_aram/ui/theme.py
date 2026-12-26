"""跨窗口的颜色、字号、控件和异步图标。"""

import ctypes
import os
import sys
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPainter, QPainterPath, QPalette, QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QFrame, QLabel, QPushButton, QSizePolicy

from ..config import ASSETS_DIR, BUNDLE_DIR
from ..models import ChampSwapRecommendation

BG, PANEL, CARD, BORDER = "#060E1B", "#0B192D", "#0F1E36", "#263D5B"
GOLD, CYAN, PURPLE, AMBER, RED = "#EDC47F", "#48DFD3", "#CD90FF", "#F6B958", "#FF7589"
TEXT, MUTED = "#F1F5FC", "#A1B6D1"
TIER_COLORS = {"S+": PURPLE, "S": "#FFCB70", "A": CYAN, "B": "#7CB7FF",
               "C": "#B0BDCF", "D": "#FF7489"}
RARITY_NAMES = {"prismatic": "棱彩", "gold": "黄金", "silver": "白银"}
RARITY_COLORS = {"prismatic": PURPLE, "gold": "#F3C56E", "silver": "#C9DCF0"}
ROLES = {"Fighter": "战士", "Tank": "坦克", "Mage": "法师", "Assassin": "刺客",
         "Marksman": "射手", "Support": "辅助"}
BAND_NAMES = {"all": "全体", "casual": "娱乐", "mid": "中分", "high": "前 5%"}
CORE_BUILD_SOURCE = "AramHex 首套 · 优先前 5%，样本不足时用全体"
PHASES = {"Disconnected": "待机", "Lobby": "游戏大厅", "ChampSelect": "英雄选择",
          "Augment": "海克斯三选一", "GameStart": "进入对局", "InProgress": "局内混战", "EndOfGame": "对局结算"}

QSS = f"""
* {{ font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"; font-size: 13px;
     color: {TEXT}; selection-background-color: #215775; selection-color: white; }}
QMainWindow, QDialog, QMessageBox, QWidget#shell {{
    background: qlineargradient(x1:0,y1:0,x2:0.9,y2:1,stop:0 {BG},stop:1 #0A1629); }}
QScrollArea, QStackedWidget, QLabel {{ border: none; }}
QLabel, QStackedWidget, QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget > QWidget {{
    background: transparent; }}
QFrame#rail {{ border-right: 1px solid #233552;
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #0D1E34,stop:0.55 #091527,stop:1 #0B1D30); }}
QFrame#mast {{ border-bottom: 1px solid #2D4259;
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0.4,stop:0 #102840,stop:0.45 #0C1C31,stop:1 #0A1728); }}
QFrame#footer {{ border-top: 1px solid #203551; background: #081323; }}
QFrame#card, QFrame#highlight, QFrame#overlay {{
    background: qlineargradient(x1:0,y1:0,x2:0.4,y2:1,stop:0 #12253E,stop:0.6 {CARD},stop:1 #0D1C32);
    border: 1px solid {BORDER}; border-top-color:#36516E; border-radius:10px;
}}
QFrame#highlight {{ border-color: #856F48; border-top-color:#E0BB7B;
    background: qlineargradient(x1:0,y1:0,x2:0.78,y2:1,stop:0 #33313A,stop:0.45 #17283E,stop:1 #102039); }}
QFrame#overlay {{ border-color:#93764D; border-radius:9px;
    background: qlineargradient(x1:0,y1:0,x2:0.3,y2:1,stop:0 #11253C,stop:0.36 #0B192C,stop:1 #071121); }}
QPushButton, QToolButton, QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox, QDateTimeEdit,
QTextEdit, QPlainTextEdit, QTabBar::tab {{
    border: 1px solid #314966; border-radius: 6px; background-color: #80182D47;
    padding: 3px 8px; min-height: 20px;
}}
QPushButton, QToolButton {{ font-weight: 600; }}
QPushButton:hover, QToolButton:hover, QTabBar::tab:hover, QComboBox:hover {{
    border-color: {GOLD}; color: #FDE6B9; background: #1B3657;
}}
QPushButton:checked, QPushButton:pressed, QTabBar::tab:selected {{
    color: {CYAN}; background: #123B4C; border-color: #16888D; }}
QPushButton[kind="primary"] {{ color: #171F2E; border-color:#F4D89D;
    background: qlineargradient(x1:0,y1:0,x2:0.2,y2:1,stop:0 #F9DF9F,stop:1 #D6A35B); }}
QPushButton[kind="primary"]:hover {{ background: #F4D69C; }}
QPushButton[kind="accent"] {{ color: #052335; border-color: #69EBDE;
    background: qlineargradient(x1:0,y1:0,x2:0.2,y2:1,stop:0 #73F4DD,stop:1 #26BAAD); }}
QPushButton[kind="accent"]:hover {{ background: #65E8DD; }}
QPushButton[kind="danger"] {{ color: #FF8191; border-color: #854358; }}
QPushButton:disabled, QComboBox:disabled, QToolButton:disabled, QPushButton[kind]:disabled {{
    color: #778EA9; background: #15243B; border-color: #243958; }}
QPushButton#nav {{ text-align:left; font-size:13px; padding:6px 7px; border:none;
    border-left:3px solid transparent; color:{MUTED}; background: transparent; }}
QPushButton#nav:hover {{ background: {CARD}; color: white; }}
QPushButton#nav:checked {{ color:#FFE0A6; border-left:3px solid #FFDB91;
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #745736,stop:0.09 #423A36,stop:1 #18283B); }}
QLineEdit, QSpinBox, QDoubleSpinBox, QDateTimeEdit, QTextEdit, QPlainTextEdit {{ background: #0A1830; }}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {{ border-color: {CYAN}; }}
QComboBox {{ padding-right: 20px; }}
QComboBox QLineEdit {{ padding: 0; border: none; background: transparent; }}
QAbstractItemView, QMenu {{ background-color: {PANEL}; alternate-background-color: #11243F;
    border:1px solid {BORDER}; gridline-color:#203856; outline:none; }}
QMenu {{ padding:4px; }}
QMenu::item {{ padding:6px 16px 6px 24px; border-radius:4px; }}
QMenu::item:selected {{ color:#FFE1A1; background:#223752; }}
QMenu::separator {{ height:1px; background:{BORDER}; margin:4px 7px; }}
QAbstractItemView::item {{ padding: 2px; }}
QAbstractItemView::item:hover {{ background: #19375A; }}
QAbstractItemView::item:selected {{ background: #164560; }}
QHeaderView, QHeaderView::section, QTableCornerButton::section {{
    color: #E6C88D; background: #192E4A; border: none; padding: 4px 2px; font-weight:600; }}
QHeaderView {{ padding:0; }}
QTabWidget::pane {{ border:none; top: 7px; }}
QTabBar::tab {{ margin-right:6px; }}
QScrollBar {{ background: transparent; border: none; }}
QScrollBar:vertical {{ width: 9px; }}
QScrollBar:horizontal {{ height: 9px; }}
QScrollBar::handle {{ background: #314C70; border-radius:4px; min-width:25px; min-height:25px; }}
QScrollBar::handle:hover {{ background: #4F7099; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width:0; height:0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QSlider::groove:horizontal {{ background: #2B4567; height: 5px; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {CYAN}; border-radius:2px; }}
QSlider::handle:horizontal {{ background: #FFF1CA; width: 13px; border-radius:6px; margin:-4px 0; }}
QProgressBar {{ background: #1E3556; border:none; border-radius:4px; text-align:center; }}
QProgressBar::chunk {{ background: {CYAN}; border-radius:4px; }}
QCheckBox {{ spacing:7px; }}
QCheckBox::indicator {{ width:15px; height:15px; border-radius:4px;
    background: {BG}; border:1px solid #627EA0; }}
QCheckBox::indicator:checked {{ background: {CYAN}; border:3px solid #21616A; width:11px; height:11px; }}
QToolTip {{ color:{TEXT}; background:{CARD}; border:1px solid {GOLD}; padding:5px; }}
"""


def brand_icon(name="hextech_icon.ico"):
    """允许便携目录单独覆盖某一个品牌资源。"""
    path = ASSETS_DIR / name
    if not path.is_file():
        path = BUNDLE_DIR / "assets" / name
    return QIcon(str(path)) if path.is_file() else QIcon()


def emblem(size):
    mark = QLabel()
    mark.setFixedSize(size, size)
    mark.setPixmap(brand_icon("hextech_emblem.png").pixmap(mark.size(), mark.devicePixelRatioF()))
    return mark


def apply_windows_dark_titlebar(widget):
    """使用原生窗口边框。旧系统不支持的属性由 DWM 忽略。"""
    if sys.platform != "win32" or QApplication.platformName() != "windows":
        return
    try:
        set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
        hwnd = ctypes.c_void_p(int(widget.winId()))
        # COLORREF 按蓝、绿、红顺序编码。
        for attribute, value in ((20, 1), (35, 0x211107), (34, 0x21333D)):
            color = ctypes.c_uint32(value)
            set_attribute(hwnd, attribute, ctypes.byref(color), ctypes.sizeof(color))
    except (OSError, AttributeError, RuntimeError, TypeError, ValueError):
        pass


class _DialogTheme(QObject):
    def eventFilter(self, widget, event):
        if event.type() == QEvent.Show and isinstance(widget, QDialog) and widget.isWindow():
            apply_windows_dark_titlebar(widget)
        return False


def apply_theme(app):
    if app.platformName() == "offscreen" and not QFontDatabase.families():
        for face in ("msyh.ttc", "msyhbd.ttc", "simhei.ttf"):
            QFontDatabase.addApplicationFont(str(Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts" / face))
    app.setStyle("Fusion")
    palette = app.palette()
    for role, color in ((QPalette.Window, BG), (QPalette.Base, PANEL), (QPalette.Button, CARD),
                        (QPalette.ButtonText, TEXT), (QPalette.Text, TEXT), (QPalette.WindowText, TEXT),
                        (QPalette.PlaceholderText, MUTED), (QPalette.Highlight, "#215775")):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setStyleSheet(QSS)
    if not hasattr(app, "_dialog_theme"):
        app._dialog_theme = _DialogTheme(app)
        app.installEventFilter(app._dialog_theme)


def label(text, size=13, color=TEXT, bold=False, wrap=False):
    widget = QLabel(str(text))
    widget.setTextFormat(Qt.PlainText)
    widget.setWordWrap(wrap)
    weight = 700 if bold else 400
    widget.setStyleSheet(f"font-size:{size}px; color:{color}; font-weight:{weight};")
    return widget


def badge(text, color=GOLD):
    widget = label(text)
    widget.setAlignment(Qt.AlignCenter)
    widget.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    widget.setStyleSheet(
        f"color:{color}; background:#20{color[1:]}; border:1px solid #76{color[1:]};"
        "border-radius:9px; padding:1px 6px; font-size:12px; font-weight:700;"
    )
    return widget


def swap_badge(rec: ChampSwapRecommendation) -> QLabel:
    """主窗口与浮窗使用相同的分级与颜色。"""
    if rec.score_delta <= 0 or rec.delta_win_rate is None:
        result = badge("保持当前", MUTED)
    elif rec.delta_win_rate < 0:
        result = badge("可补短板", AMBER)
    else:
        result = badge("强烈推荐", CYAN)
    result.setToolTip("\n".join(rec.reasons))
    return result


class _Button(QPushButton):
    """悬停时渐亮，只为实际交互的按钮创建动画。"""

    _glow = None

    def enterEvent(self, event):
        super().enterEvent(event)
        if self._glow is None:
            self._glow = QVariantAnimation(self, duration=140, startValue=0, endValue=25)
            self._glow.valueChanged.connect(lambda _: self.update())
        self._glow.setDirection(QVariantAnimation.Forward)
        self._glow.start()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self._glow:
            self._glow.setDirection(QVariantAnimation.Backward)
            self._glow.start()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._glow and self.isEnabled() and (alpha := self._glow.currentValue()):
            with QPainter(self) as painter:
                painter.setRenderHint(QPainter.Antialiasing)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(255, 245, 211, alpha))
                painter.drawRoundedRect(self.rect(), 6, 6)


def button(text, kind=""):
    widget = _Button(text)
    if kind:
        widget.setProperty("kind", kind)
    widget.setCursor(Qt.PointingHandCursor)
    return widget


def card(highlight=False):
    widget = QFrame()
    widget.setObjectName("highlight" if highlight else "card")
    return widget


def clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        if widget := item.widget():
            widget.hide()
            widget.deleteLater()
        elif child := item.layout():
            clear_layout(child)
            child.deleteLater()


def display_hero(repo, ident):
    """静态名册的中文名和称号字段顺序与统计记录相反。"""
    if stat := repo.get_hero(ident):
        return stat
    if info := repo.get_champion(ident):
        return replace(info, name=info.title or info.name, title=info.name)


class IconLabel(QLabel):
    """可见时才请求。离线或缺图时以同尺寸的名字缩写占位。"""

    def __init__(self, controller, kind, ident, size=36, border_color=None):
        super().__init__()
        self.controller, self.kind = controller, kind
        self.setFixedSize(size, size)
        self.setAlignment(Qt.AlignCenter)
        self.setTextFormat(Qt.PlainText)
        self.set_border_color(border_color)
        controller.icon_ready.connect(self._ready)
        self.ident = None
        self.set_icon(ident)

    def set_border_color(self, color=None):
        size = self.width()
        self.setStyleSheet(
            f"background:#1B3250; border:1px solid {color or '#486484'};"
            f"border-radius:{min(10, size // 4)}px; color:{GOLD};"
            f"font-size:{max(10, size // 3)}px; font-weight:700;"
        )

    def set_icon(self, ident):
        self.ident = ident
        repo = self.controller.repo
        info = None
        if ident:
            if self.kind == "hero":
                info = display_hero(repo, ident)
            elif self.kind == "augment":
                info = repo.get_augment(ident)
            else:
                info = repo.get_item(ident)
        name = info.name if info else ""
        self.setToolTip(name)
        self.setText(name[:1] or "◇")
        if self.isVisible():
            self._load()

    def showEvent(self, event):
        super().showEvent(event)
        self._load()

    def _load(self):
        if self.ident:
            path = self.controller.request_icon(self.kind, self.ident)
            if path:
                self._ready(self.kind, self.ident, path)

    def _ready(self, kind, ident, path):
        if (kind, ident) != (self.kind, self.ident):
            return
        pixmap = QPixmap(str(path))
        if not pixmap.isNull():
            size = self.width() - 2
            radius = min(10, self.width() // 4) - 1
            side = min(pixmap.width(), pixmap.height())
            crop = QRectF((pixmap.width() - side) / 2, (pixmap.height() - side) / 2, side, side)
            rounded = QPixmap(size * 2, size * 2)
            rounded.setDevicePixelRatio(2)
            rounded.fill(Qt.transparent)
            with QPainter(rounded) as painter:
                painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                rect = QRectF(0, 0, size, size)
                clip = QPainterPath()
                clip.addRoundedRect(rect, radius, radius)
                painter.setClipPath(clip)
                painter.drawPixmap(rect, pixmap, crop)
            self.setPixmap(rounded)
