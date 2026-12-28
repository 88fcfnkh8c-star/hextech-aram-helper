"""在 GUI 线程绘制局内贴片和出装抽屉。只读取控制器状态，不监听或转发输入。"""

import ctypes
import sys
from ctypes import wintypes
from functools import cache
from statistics import median

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor, QFontMetrics, QGuiApplication, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRegion,
)
from PySide6.QtWidgets import QWidget

from ..config import (
    DEFAULT_CARD_TITLE_REGIONS, DEFAULT_FOUR_CARD_OCR_REGIONS, DEFAULT_FOUR_CARD_TITLE_REGIONS,
    DEFAULT_OCR_REGIONS, OcrRegion,
)
from ..models import AugmentRecommendation, DetectedHudCard
from ..monitor.window_tracker import WindowRect
from ..ocr.augment_matcher import HIGH_CONFIDENCE
from ..ocr.game_scanner import card_regions_for, probe_regions_for, title_regions_for
from .augment_copy import (
    MYSTERY_BADGE, action_icon, action_key, action_text, card_stats, games_text, hud_mood, hud_placeholder, tier_text,
)
from .build_routes import route_items
from .cute_icons import paint_cute_icon
from .theme import BAND_NAMES, CYAN, GOLD, MUTED, PURPLE, RED, TEXT, TIER_COLORS, display_hero

_DOCK_GAP = 2
_TAG_HEIGHT, _TAG_GAP = 68, 6
_DRAWER_WIDTH, _DRAWER_INSET = 308, 12
_TITLE_CENTER_Y = .400  # 1440p 标题实际中心 576px，略低于默认裁框中心。
_REROLL_TOP, _REROLL_BOTTOM = .675, .713


def _screen_for(rect: WindowRect):
    """Windows 各屏原点保留物理坐标，按客户区重叠面积确定所在屏幕。"""
    physical = QRect(rect.left, rect.top, rect.width, rect.height)
    largest, selected = 0, None
    for screen in QGuiApplication.screens():
        area = screen.geometry()
        overlap = physical.intersected(QRect(area.topLeft(), area.size() * screen.devicePixelRatio()))
        if overlap.width() * overlap.height() > largest:
            largest, selected = overlap.width() * overlap.height(), screen
    return selected


def _logical_box(physical: QRect, origin: QPoint, dpr: float) -> QRect:
    return QRect(origin + (physical.topLeft() - origin) / dpr, physical.size() / dpr)


def _physical_box(logical: QRect, screen) -> QRect:
    origin, dpr = screen.geometry().topLeft(), screen.devicePixelRatio()
    return QRect(origin + (logical.topLeft() - origin) * dpr, logical.size() * dpr)


def _free_regions(bounds: QRect, blocked: list[QRect]):
    """以遮挡物的左右边为界，合并每个候选宽度内的遮挡行，留下连续可用的矩形。"""
    boxes = [box.intersected(bounds) for box in blocked if box.intersects(bounds)]
    boxes.sort(key=QRect.top)
    for left in sorted({bounds.left(), *(box.right() + 1 for box in boxes)}):
        for right in sorted({bounds.right(), *(box.left() - 1 for box in boxes)}, reverse=True):
            if right < left:
                continue
            top = bounds.top()
            for box in boxes:
                if box.right() < left or box.left() > right:
                    continue
                if top < box.top():
                    yield QRect(left, top, right - left + 1, box.top() - top)
                top = max(top, box.bottom() + 1)
            if top <= bounds.bottom():
                yield QRect(left, top, right - left + 1, bounds.bottom() - top + 1)


def _anchor_screen(rect: WindowRect, x: int, y: int, dx: float = 0, dy: float = 0) -> tuple[QPoint, float]:
    # 物理锚点到小窗中心的距离以逻辑像素给出。锚点靠近拼接边时，中心可能落在另一屏。
    def at_center(dpr):
        return _screen_for(WindowRect(x + round(dx * dpr), y + round(dy * dpr), 1, 1))

    screen = at_center(1) or _screen_for(rect)
    if screen is None:
        return QPoint(), 1.
    if (dx or dy) and screen.devicePixelRatio() != 1:
        screen = at_center(screen.devicePixelRatio()) or screen
    return screen.geometry().topLeft(), screen.devicePixelRatio()


def _footer_box(rect: WindowRect, center: int, footer: int, max_width: int, max_height: int, gap: int):
    """卡底没有外间距。按安全区裁切后，用贴片的实际物理中心选屏。"""
    def fit(dpr):
        available = min(max_width, gap - round(_TAG_GAP * dpr))
        width = round(min(232, int(available / dpr)) * dpr)
        height = min(round(_TAG_HEIGHT * dpr), max_height)
        box = QRect(0, 0, width, height)
        box.moveCenter(QPoint(center, 0))
        box.moveBottom(footer)
        return box

    box = fit(1.)
    point = box.center()
    origin, dpr = _anchor_screen(rect, point.x(), point.y())
    if dpr != 1:
        box = fit(dpr)
        if box.center() != point:
            origin, dpr = _anchor_screen(rect, box.center().x(), box.center().y())
    return box, origin, dpr


def _desktop_area(rect: WindowRect) -> tuple[QRect, QRect]:
    screen = _screen_for(rect)
    if screen is None:
        return QRect(), QRect()
    physical = QRect(rect.left, rect.top, rect.width, rect.height)
    box = _logical_box(physical, screen.geometry().topLeft(), screen.devicePixelRatio())
    return box, screen.availableGeometry()


def _title_rect(game: QRect, region: OcrRegion) -> QRect:
    x, y, w, h = region
    return QRect(game.x() + round(x * game.width()), game.y() + round(y * game.height()),
                 round(w * game.width()), round(h * game.height()))


def _frame_shift(region: OcrRegion, band: OcrRegion) -> float:
    # OCR 字框比固定标题带窄得多，按行中心的偏移量同步移动整卡上下沿。
    _, line_y, _, line_h = region
    _, band_y, _, band_h = band
    reference = band_y + band_h / 2 if line_h == band_h else _TITLE_CENTER_Y
    return line_y + line_h / 2 - reference


def _windows_backend():
    return sys.platform == "win32" and QGuiApplication.platformName() == "windows"


@cache
def _user32():
    # HWND 是指针大小，GWL_EXSTYLE 在 x64 下仍是 32 位 LONG。
    user32 = ctypes.WinDLL("user32")
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    user32.SetWindowLongW.restype = wintypes.LONG
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SetWindowPos.restype = wintypes.BOOL
    return user32


def _set_topmost(hwnd, frame_changed):
    HWND_TOPMOST = -1
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x01, 0x02, 0x10, 0x20
    flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
    if frame_changed:
        flags |= SWP_FRAMECHANGED
    return bool(_user32().SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags))


def ensure_topmost(widget, frame_changed=False):
    """即便仍有 TOPMOST 样式，也重排助手窗口，不隐藏窗口或激活它。"""
    if not _windows_backend():
        return True
    try:
        return _set_topmost(int(widget.winId()), frame_changed)
    except OSError:
        return False


def _native_passthrough(hwnd):
    """只改助手贴片自己的 HWND，保留 Qt 管理的其余扩展样式。"""
    if not _windows_backend():
        return True
    GWL_EXSTYLE = -20
    WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x08, 0x20, 0x80000, 0x08000000
    flags = WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOPMOST
    try:
        user32 = _user32()
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | flags)
        return (_set_topmost(hwnd, frame_changed=True)
                and user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & flags == flags)
    except OSError:
        return False


def _tint(color, alpha):
    value = QColor(color)
    value.setAlpha(alpha)
    return value


class _Panel(QWidget):
    """独立小窗只占实际绘制面积，贴片与出装抽屉各自处理透明档的文字。"""

    frosted = False

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus
                         | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_QuitOnClose, False)
        self.setFocusPolicy(Qt.NoFocus)
        self.rows = ()
        self.mode = ""
        self.accent = CYAN

    def present(self, area, mode):
        self.mode = mode
        if self.geometry() != area:
            self.setGeometry(area)
        self.setAccessibleName("  ".join(text for text, _ in self.rows))
        self.update()
        if not self.isVisible():
            # 先创建并检查原生窗口。样式设置失败时不显示，避免拦截游戏输入。
            if _windows_backend() and not _native_passthrough(int(self.winId())):
                return False
            self.show()
        return ensure_topmost(self)

    def _text(self, p, rect, text, size, color, *, bold=True, align=Qt.AlignLeft, backdrop=True):
        font = p.font()
        font.setPixelSize(size)
        font.setBold(bold)
        p.setFont(font)
        text = p.fontMetrics().elidedText(text, Qt.ElideRight, rect.width())
        flags = align | Qt.AlignVCenter
        if backdrop and self.mode == "transparent":
            # 抽屉仅在文字后铺底，保留其余透明区。贴片已有整块雾面底衬。
            if not self.frosted:
                bounds = p.fontMetrics().boundingRect(rect, flags, text)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(6, 17, 33, 188))
                p.drawRoundedRect(QRectF(bounds).adjusted(-3, -1, 3, 1), 5, 5)
            p.setPen(QColor(1, 7, 17, 190))
            p.drawText(rect.translated(0, 1), flags, text)
        p.setPen(QColor(color))
        p.drawText(rect, flags, text)

    def _pill(self, p, rect, text, color, size=12):
        if self.mode != "transparent" or self.frosted:
            p.setPen(QPen(_tint(color, 118), 1))
            p.setBrush(_tint(color, 35))
            p.drawRoundedRect(QRectF(rect).adjusted(.5, .5, -.5, -.5), 9, 9)
        self._text(p, rect, text, size, color, align=Qt.AlignHCenter)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            frame = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            if self.mode != "transparent":
                opacity = round(255 * (.98 if self.mode == "solid" else .86))
                surface = QLinearGradient(frame.topLeft(), frame.bottomRight())
                surface.setColorAt(0, _tint("#132942", opacity))
                surface.setColorAt(.58, _tint("#071123", opacity))
                surface.setColorAt(1, _tint("#0C1A30", opacity))
                p.setBrush(surface)
                p.setPen(QPen(_tint(self.accent, 120), 1))
                p.drawRoundedRect(frame, 10, 10)
            elif self.frosted:
                # 与流光共用圆角边界，先画雾面再覆盖顶部 3px，避免边沿留缝。
                p.setPen(QPen(_tint(self.accent, 102), 1))
                p.setBrush(QColor(6, 17, 33, 188))
                p.drawRoundedRect(frame, 10, 10)

            edge = QLinearGradient(frame.topLeft(), frame.topRight())
            color = QColor(self.accent)
            edge.setColorAt(0, color.darker(165))
            edge.setColorAt(.18, color)
            edge.setColorAt(.35, color.lighter(165))
            edge.setColorAt(.55, color)
            edge.setColorAt(1, color.darker(175))
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(self.rect()), 10, 10)
            p.setClipPath(clip)
            p.fillRect(0, 0, self.width(), 3, edge)
            self._paint_content(p)


_ACTION_COLORS = {"best": "#FFD581", "pick": CYAN, "reroll": "#FF789B", "mystery": "#D8BDFF"}
_MYSTERY_HINT = "暂无统计 · 先当盲盒瞅瞅~"


class _CardTagPanel(_Panel):
    frosted = True

    def set_card(self, rec, name, *, known_untracked=False):
        self.name = name if rec or known_untracked else ""
        self.rec = rec
        self.stats = stats = card_stats(rec) if rec else None
        action = MYSTERY_BADGE if known_untracked else action_key(rec)
        self.action = MYSTERY_BADGE if known_untracked else action_text(rec)
        self.icon_kind = action_icon(rec)
        self.accent = _ACTION_COLORS[self.icon_kind] if rec or known_untracked else MUTED
        item = rec.linked_items[0].name if rec and rec.linked_items else ""
        self.link = f"联动·{item.strip()}" if isinstance(item, str) and item.strip() else ""
        if stats:
            self.tier = tier_text(rec)
            self.rate = stats.rate_text
            self.delta = "0.0%" if stats.delta is not None and abs(stats.delta) < .0005 else stats.delta_text
            if stats.source:
                self.context = f"· {stats.source_label} {games_text(stats.games)}"
                self.rows = ((f"{self.action} {self.tier}", self.accent),
                             (f"{self.rate} {self.delta} {hud_mood(rec)}", TEXT), (f"{name} {self.context}", MUTED))
            else:
                self.rows = ((f"{action} {self.tier} {self.rate} {self.delta} {name}", self.accent),)
                self.context = self.link or f"· {games_text(stats.games)}"
        else:
            self.rows = ((action, MUTED),)
            if self.name:
                self.rows += ((self.name, TEXT), (_MYSTERY_HINT, MUTED))
        if self.link:
            self.rows += ((self.link, GOLD),)

    def _paint_content(self, p):
        # 高缩放小屏的卡底不足 68 逻辑像素。整组等比缩放，保持数字和图标的比例。
        # 参考行需同时留出短卡名、样本来源和场次的宽度。
        min_width = 136 if self.stats and self.stats.source else 110
        scale = min(1., self.height() / _TAG_HEIGHT, self.width() / min_width)
        p.translate(0, (self.height() - _TAG_HEIGHT * scale) / 2)
        p.scale(scale, scale)
        w, rec = int(self.width() / scale), self.rec
        margin = 9 if w >= 185 else 5 if w >= 128 else 4
        available = w - 2 * margin
        if not self.name and not self.stats:
            self._text(p, QRect(0, 0, w, _TAG_HEIGHT), hud_placeholder(rec), 12, MUTED, align=Qt.AlignHCenter)
            return

        stats = self.stats
        icon_size = 18 if w >= 128 else 16
        pill_width = 48 if w >= 128 else 42
        left = margin if stats else (w - icon_size - 3 - pill_width) // 2
        paint_cute_icon(p, QRect(left, 6, icon_size, icon_size), self.icon_kind)
        self._pill(p, QRect(left + icon_size + 3, 6, pill_width, 18), self.action, self.accent, 11)
        if not stats:
            self._text(p, QRect(margin, 25, available, 22), self.name, 12, TEXT, align=Qt.AlignHCenter)
            self._text(p, QRect(margin, 47, available, 18), _MYSTERY_HINT, 11 if w >= 148 else 10,
                       MUTED, bold=False, align=Qt.AlignHCenter)
            return

        tier_width = 44 if w >= 128 else 36
        self._pill(p, QRect(w - margin - tier_width, 6, tier_width, 18),
                   self.tier, TIER_COLORS.get(stats.tier, TEXT), 11)

        def advance(text, size, bold=True):
            font = p.font()
            font.setBold(bold)
            font.setPixelSize(size)
            return QFontMetrics(font, p.device()).horizontalAdvance(text) + 2

        rate_size = 15 if w >= 150 else 14 if w >= 128 else 13
        delta_size = 12 if w >= 128 else 11
        rate_width = advance(self.rate, rate_size)
        delta_width = advance(self.delta, delta_size)
        gap = 6 if w >= 185 else 4 if w >= 128 else 3
        mood = hud_mood(rec)
        mood_width = advance(mood, 11, False)
        content = rate_width + gap + delta_width
        show_mood = content + gap + mood_width <= available
        if show_mood:
            content += gap + mood_width
        x = (w - content) // 2
        self._text(p, QRect(x, 25, rate_width, 22), self.rate, rate_size, TEXT)
        x += rate_width + gap
        self._text(p, QRect(x, 25, delta_width, 22), self.delta, delta_size,
                   RED if stats.delta is not None and stats.delta < 0 else CYAN)
        if show_mood:
            self._text(p, QRect(x + delta_width + gap, 25, mood_width, 22), mood, 11, TEXT, bold=False)

        # 第三行先保留卡名。长联动装备省略尾部，避免出现只有“联动·”的提示。
        name_width = min(available, advance(self.name, 11, False))
        ideal = advance(self.context, 11, False)
        if stats.source:
            # 小屏先保留参考来源与场次，第二行放不下来源时也能看清样本范围。
            name_width = min(name_width, max(0, available - ideal - 4))
            x = (w - name_width - 4 - ideal) // 2
            if name_width:
                self._text(p, QRect(x, 47, name_width, 18), self.name, 11, TEXT, bold=False)
            self._text(p, QRect(x + name_width + 4, 47, ideal, 18), self.context, 11, MUTED, bold=False)
            return
        context_width = min(available - name_width - 4, ideal)
        if context_width < (min(48, ideal) if self.link else ideal):
            self._text(p, QRect(margin, 47, available, 18), self.name, 11, TEXT, bold=False, align=Qt.AlignHCenter)
            return
        x = (w - name_width - 4 - context_width) // 2
        self._text(p, QRect(x, 47, name_width, 18), self.name, 11, TEXT, bold=False)
        self._text(p, QRect(x + name_width + 4, 47, context_width, 18), self.context, 11,
                   GOLD if self.link else MUTED, bold=False)


def threat_tags(threats):
    tags = []
    if threats.magic >= 2:
        tags.append("重 AP · 补魔抗" if threats.magic >= 3 else "补魔抗")
    if threats.physical >= 2:
        tags.append("重 AD · 补护甲" if threats.physical >= 3 else "补护甲")
    if threats.frontline >= 2:
        tags.append("补穿透")
    if threats.healing:
        tags.append("补重伤")
    return " · ".join(tags) or "按核心路线出装"


class _BuildPeekPanel(_Panel):
    compact_height = 120  # 保留英雄、威胁和核心三件（含下一件标记）。

    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.compact = False
        self.pixmaps = {}
        self.names = {}
        self._state = None
        controller.icon_ready.connect(self._icon_ready)
        controller.data_changed.connect(self._reload_icons)

    def _reload_icons(self):
        if self.isVisible():
            self._load_icons()

    def _load_icons(self):
        for kind, ident in self.names:
            path = self.controller.request_icon(kind, ident)
            if path:
                self._icon_ready(kind, ident, path)

    def _icon_ready(self, kind, ident, path):
        key = (kind, ident)
        if key in self.names:
            image = QPixmap(str(path))
            if not image.isNull():
                self.pixmaps[key] = image
                self.update()

    def set_build(self, advice, picked, preview):
        c, repo = self.controller, self.controller.repo
        state = (advice, picked, preview, c.settings.band, c.settings.strategy, id(repo.bundle))
        if state == self._state and self.isVisible():
            return False
        self._state = state
        self.advice = advice
        self.compact = False
        self.names.clear()
        self.pixmaps.clear()
        self.rows = [("暂无核心出装数据", MUTED)]
        self.route_text = ""
        self.panel_height = 58
        if not advice:
            return True
        hid = advice.hero_id
        hero = display_hero(repo, hid)
        self.names["hero", hid] = hero.name if hero else str(hid)
        self.core = advice.core_items[:3]
        linked = dict.fromkeys(ref.item_id for aid in picked for ref in repo.get_augment_items(hid, aid))
        self.linked = tuple(linked)[:5]
        self.counters = tuple(i for i in advice.optional_items if i not in linked)[:5]
        for ident in (*self.core, *self.counters, *self.linked):
            item = repo.get_item(ident)
            self.names["item", ident] = item.name if item else str(ident)

        # 控制器优先读本地 IconCache，缺图由已有工作线程异步补齐。
        self._load_icons()

        def name(ident):
            return self.names.get(("item", ident), str(ident))

        strategy = "追胡" if c.settings.strategy == "highroll" else "稳健"
        self.profile = ("预览 · " if preview else "") + f"{strategy} · {BAND_NAMES[c.settings.band]}"
        self.threats = threat_tags(advice.threats)
        self.note = next((r for r in advice.reasons[2:] if "可" in r),
                         "按敌方威胁调整后续装备" if not advice.next_item else "下一件  " + name(advice.next_item))
        self.rows = [(self.names["hero", hid] + "  " + self.profile, TEXT), (self.threats, CYAN)]
        route = advice.routes[advice.selected_route_index] if advice.routes else None
        if route:
            self.route_text = f"方案 {route.index + 1}/{len(advice.routes)} · {route.label}"
            if route.win_rate is not None:
                self.route_text += f" {route.win_rate:.1%}"
            self.rows.append((self.route_text, GOLD))
        if self.core:
            core_names = route_items(repo, route) if route else " → ".join(map(name, self.core))
            self.rows.append(("核心  " + core_names, TEXT))
            if advice.blocked_items:
                self.rows.append(("与已购互斥  " + " / ".join(map(name, advice.blocked_items)), RED))
            if advice.next_item:
                self.rows.append(("下一件  " + name(advice.next_item), GOLD))
            elif not advice.blocked_items:
                self.rows.append(("核心装备已完成", GOLD))
        else:
            self.rows.append(("暂无核心出装数据", MUTED))
        self._core_rows = self.rows.copy()
        self.extra_rows = []
        for title, items, color in (("备选", self.counters, CYAN), ("联动", self.linked, PURPLE)):
            if items:
                self.extra_rows.append((title, items, color))
                self.rows.append((title + "  " + " / ".join(map(name, items)), color))
        self.rows.append((self.note, MUTED))
        self._full_rows = self.rows
        self.panel_height = 146 + 36 * len(self.extra_rows)
        return True

    def present_build(self, box, mode, changed, *, compact=False):
        if self.compact != compact:
            self.compact = compact
            self.rows = self._core_rows if compact else self._full_rows
            changed = True
        if changed or self.geometry() != box or self.mode != mode:
            self.present(box, mode)

    def _icon(self, p, kind, ident, rect, color):
        image = self.pixmaps.get((kind, ident))
        frame = QRectF(rect)
        radius = 8 if image else frame.width() / 2
        if color:
            p.setPen(QPen(_tint(color, 60), 5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(frame, radius, radius)
        if image:
            clip = QPainterPath()
            clip.addRoundedRect(frame, radius, radius)
            p.save()
            p.setClipPath(clip, Qt.IntersectClip)
            p.drawPixmap(rect, image)
            p.restore()
        else:
            p.setBrush(QColor("#172E48"))
            p.setPen(Qt.NoPen)
            p.drawEllipse(frame)
            self._text(p, rect, self.names[kind, ident][:1], rect.width() // 2, color or GOLD,
                       align=Qt.AlignHCenter, backdrop=False)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(color or "#496789"), 1.5))
        p.drawRoundedRect(frame, radius, radius)

    def _paint_content(self, p):
        if not self.advice:
            self._text(p, self.rect(), "暂无核心出装数据", 14, MUTED, align=Qt.AlignHCenter)
            return
        height = self.compact_height if self.compact else self.panel_height
        p.scale(self.width() / _DRAWER_WIDTH, self.height() / height)
        hero = self.advice.hero_id
        self._icon(p, "hero", hero, QRect(12, 11, 34, 34), CYAN)
        self._text(p, QRect(56, 7, 122, 21), self.names["hero", hero], 15, TEXT)
        self._pill(p, QRect(179, 8, 117, 19), self.profile, GOLD, 11)
        self._text(p, QRect(56, 27, 242, 19), self.threats, 11, CYAN)
        # 方案与核心三件共用原有高度，720p 紧凑模式同样保留方案和下一件标记。
        if self.route_text:
            self._text(p, QRect(12, 45, 284, 17), self.route_text, 12, GOLD, align=Qt.AlignHCenter)
        if not self.core:
            self._text(p, QRect(12, 54, 284, 54), "暂无核心出装数据", 13, MUTED, align=Qt.AlignHCenter)
        for index, ident in enumerate(self.core):
            x = 58 + index * 96
            completed = ident in self.advice.completed_items
            upcoming = ident == self.advice.next_item
            blocked = ident in self.advice.blocked_items
            color = CYAN if completed else GOLD if upcoming else RED if blocked else None
            icon = QRect(x - 16, 64, 32, 32) if self.route_text else QRect(x - 19, 56, 38, 38)
            self._icon(p, "item", ident, icon, color)
            self._text(p, QRect(x - 46, 97, 92, 19), self.names["item", ident], 11, color or TEXT,
                       align=Qt.AlignHCenter)
            if completed or upcoming or blocked:
                rect = QRect(x + 9, 78, 16, 16) if completed else QRect(x - 5, 79, 42, 16)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(color))
                p.drawRoundedRect(rect, 7, 7)
                if completed:
                    p.setPen(QPen(QColor("#07101E"), 2, Qt.SolidLine, Qt.RoundCap))
                    p.drawPolyline([QPointF(x + 13, 86), QPointF(x + 16, 89), QPointF(x + 21, 83)])
                else:
                    self._text(p, rect, "互斥" if blocked else "下一件", 10, "#07101E",
                               align=Qt.AlignHCenter, backdrop=False)
        if self.compact:
            return
        for row, (title, items, color) in enumerate(self.extra_rows):
            y = 120 + 36 * row
            self._pill(p, QRect(12, y + 4, 42, 20), title, color)
            for index, ident in enumerate(items):
                self._icon(p, "item", ident, QRect(64 + index * 35, y, 28, 28), color)
            x = 65 + len(items) * 35
            self._text(p, QRect(x, y, 296 - x, 28), self.names["item", items[0]], 12, color)
        self._text(p, QRect(12, self.panel_height - 25, 284, 19), self.note, 12, TEXT, bold=False)


class GameHud:
    def __init__(self, controller, main_window):
        self.controller = controller
        self.main_window = main_window
        self.labels = tuple(_CardTagPanel() for _ in range(4))
        self.drawer = _BuildPeekPanel(controller)
        self._client_edge = None
        self._reserved_boxes = []
        self._peek_rect = None
        controller.live_changed.connect(self._refresh_peek)

    def _refresh_peek(self):
        if self._peek_rect is not None and self.drawer.isVisible() and self.controller.build_advice:
            self.peek(self._peek_rect, True)

    def visible_rects(self) -> tuple[WindowRect, ...]:
        """在 GUI 线程获取可盖住游戏的助手窗口，传给扫描线程的只有物理像素坐标。"""
        rects = []
        overlay = getattr(self.main_window, "overlay", None)
        for panel in (*self.labels, self.drawer, overlay, self.main_window):
            if not isinstance(panel, QWidget) or not panel.isVisible() or panel.isMinimized():
                continue
            # 游戏在前台时，普通主窗即便被游戏完全覆盖，Qt 也仍认为它可见。
            if panel is self.main_window and not panel.windowFlags() & Qt.WindowStaysOnTopHint:
                continue
            box = _physical_box(panel.frameGeometry(), panel.screen())
            rects.append(WindowRect(*box.getRect()))
        return tuple(rects)

    def avoid_overlay(self, rect: WindowRect):
        overlay = getattr(self.main_window, "overlay", None)
        if overlay is not None and overlay.isVisible() and hasattr(overlay, "avoid_cards"):
            overlay.avoid_cards(rect, self._reserved_boxes)

    def update_cards(self, rect: WindowRect, cards: tuple[DetectedHudCard, ...],
                     recommendations: list[AugmentRecommendation], *, preview=False) -> bool:
        settings = self.controller.settings
        # 用同一套物理坐标判断边界和遮挡，选定位置后才转换为各小窗的 Qt 坐标。
        game = QRect(rect.left, rect.top, rect.width, rect.height)
        slots = {card.slot_index: card for card in cards} if preview or settings.hud_overlay_enabled else {}
        titles = {card.slot_index: _title_rect(game, card.rect_ratio) for card in cards}
        self._reserved_boxes = list(titles.values())
        four = 3 in titles
        defaults = DEFAULT_FOUR_CARD_OCR_REGIONS if four else DEFAULT_OCR_REGIONS
        bands = DEFAULT_FOUR_CARD_TITLE_REGIONS if four else DEFAULT_CARD_TITLE_REGIONS
        frames = card_regions_for(rect.width, rect.height, defaults)
        probes = probe_regions_for(rect.width, rect.height, bands if four else settings.card_title_regions)
        # 城邦四卡共用上下沿。技能名挤偏其中一个标题时，仍让四张贴片落在同一行。
        shifts = {i: _frame_shift(card.rect_ratio, bands[i]) for i, card in slots.items()}
        row_shift = median(shifts.values()) if four and shifts else None
        by_id = {rec.augment_id: rec for rec in recommendations}
        presented = True
        for i, label in enumerate(self.labels):
            if i not in slots:
                label.hide()
                continue
            title = titles[i]
            _, top, card_width, height = frames[i]
            shift = shifts[i] if row_shift is None else row_shift
            y = game.top() + round((top + shift) * game.height())
            bottom = game.top() + round((top + height + shift) * game.height())
            # 标题可能只框了两三个字。用相邻卡片中心限制宽度，不按 OCR 字框压缩胜率。
            center = title.center().x()
            gap = min((abs(t.center().x() - center) for j, t in titles.items() if i != j), default=game.width())
            limit = 2 * min(center - game.left() + 1, game.right() - center)
            footer = game.top() + round((top + height - .014 + shift) * game.height())
            positions = {"inside_bottom": (footer, True), "above": (y, True),
                         "inside_top": (y, False), "below": (bottom, False)}
            if settings.hud_label_position == "below":
                # 常见分辨率下，卡底与重随骰子之间放不下整张贴片。
                _, dpr = _anchor_screen(rect, center, bottom, 0, _TAG_GAP + _TAG_HEIGHT / 2)
                if (_REROLL_TOP - top - height) * game.height() < (_TAG_HEIGHT + _TAG_GAP) * dpr:
                    positions["below"] = (game.top() + round((_REROLL_BOTTOM + shift) * game.height()), False)
            # 卡底模式只使用卡内安全区。其他模式可在自定义标题带靠近窗口边缘时回退。
            in_footer = settings.hud_label_position == "inside_bottom"
            candidates = [positions[settings.hud_label_position]]
            if not in_footer:
                candidates.extend(((title.top(), True), (title.bottom() + 1, False)))
            dy = _TAG_GAP + _TAG_HEIGHT / 2
            for edge, above in candidates:
                if in_footer:
                    # 卡底安全区随游戏缩放，独立于桌面 DPI。按 16:9 画幅约束超宽屏的内边距。
                    inner = round(card_width * (1 - .018 / defaults[i][2]) * game.width())
                    # 对标题实测偏移和宽带探测都留出空间，另留两像素供 Qt 分数缩放取整。
                    start = max(game.top() + round((.525 + shift) * game.height()),
                                _title_rect(game, probes[i]).bottom())
                    box, origin, dpr = _footer_box(rect, center, footer, min(inner, limit), footer - start - 2, gap)
                else:
                    origin, dpr = _anchor_screen(rect, center, edge, 0, -dy if above else dy)
                    pad = round(_TAG_GAP * dpr)
                    width = min(round(240 * dpr), max(title.width(), round(208 * dpr)), gap - pad, limit)
                    tag_height = round(_TAG_HEIGHT * dpr)
                    if four and settings.hud_label_position == "inside_top":
                        width = min(width, round(card_width * game.width()) - pad)
                    if four and above:
                        # 小屏高缩放时上沿空间略窄，缩小贴片，避免退到技能图标上。
                        tag_height = min(tag_height, edge - game.top() - pad)
                    box = QRect(0, 0, width, tag_height)
                    box.moveCenter(title.center())
                    box.moveTop(edge - box.height() - pad if above else edge + pad)
                if box.height() < 32 or box.width() < round(90 * box.height() / _TAG_HEIGHT):
                    continue
                if game.contains(box) and not any(box.intersects(t) for t in titles.values()):
                    break
            else:
                label.hide()
                continue
            card = slots[i]
            rec = by_id.get(card.augment_id)
            meta = self.controller.repo.get_augment(rec.augment_id) if rec else None
            known_untracked = card.augment_id is None and card.confidence >= HIGH_CONFIDENCE and bool(card.raw_text)
            name = meta.name if meta else card.raw_text
            if not name and rec:
                name = f"海克斯 {rec.augment_id}"
            label.set_card(rec, name, known_untracked=known_untracked)
            if not label.present(_logical_box(box, origin, dpr), settings.hud_background_mode):
                presented = False
            if label.isVisible():
                self._reserved_boxes.append(box)
        if not preview:
            self.avoid_overlay(rect)
        return presented

    def peek(self, rect: WindowRect, visible: bool, *, preview_match=None):
        panel = self.drawer
        self._peek_rect = rect if visible and preview_match is None else None
        if not visible:
            panel.hide()
            return
        c = self.controller
        game = QRect(rect.left, rect.top, rect.width, rect.height)
        if preview_match is None:
            changed = panel.set_build(c.build_advice, c.picked_ids, False)
        else:
            advice = c.recommender.recommend_live_build(preview_match)
            changed = panel.set_build(advice, preview_match.player.augment_ids, True)
        regions = title_regions_for(rect.width, rect.height, c.settings.card_title_regions)
        if tuple(c.settings.card_title_regions) == DEFAULT_CARD_TITLE_REGIONS:
            regions += title_regions_for(rect.width, rect.height, DEFAULT_FOUR_CARD_TITLE_REGIONS)
        blocked = [_title_rect(game, region) for region in regions]
        blocked.extend(self._reserved_boxes)
        overlay = getattr(self.main_window, "overlay", None)
        if isinstance(overlay, QWidget) and overlay.isVisible() and not overlay.isMinimized():
            blocked.append(_physical_box(overlay.frameGeometry(), overlay.screen()))
        right = c.settings.corner_position == "top_right"
        x = game.right() if right else game.left()
        # 小屏或高缩放下，先换上下角，再等比收窄，避免盖住 OCR 标题或直贴推荐。
        for scale in (1., .9, .8, .75):
            dx = _DRAWER_INSET + _DRAWER_WIDTH * scale / 2
            dy = _DRAWER_INSET + panel.panel_height * scale / 2
            for bottom in (False, True):
                origin, dpr = _anchor_screen(rect, x, game.bottom() if bottom else game.top(),
                                             -dx if right else dx, -dy if bottom else dy)
                inset = round(_DRAWER_INSET * dpr)
                box = QRect(game.left() + inset, game.top() + inset,
                            round(_DRAWER_WIDTH * scale * dpr), round(panel.panel_height * scale * dpr))
                if right:
                    box.moveRight(game.right() - inset)
                if bottom:
                    box.moveBottom(game.bottom() - inset)
                if game.contains(box) and not any(box.intersects(other) for other in blocked):
                    panel.present_build(_logical_box(box, origin, dpr), c.settings.hud_background_mode, changed)
                    return

        # 720p 高缩放时，标题和贴片之间可能只剩一条横带。优先保住字号和核心出装。
        height = panel.compact_height if panel.advice else panel.panel_height
        best, placement = (0., 0), None
        for area in _free_regions(game, blocked):
            # 留出物理像素余量，避免 Qt 分数缩放取整后压到贴片或标题。
            area.adjust(3, 3, -3, -3)
            if area.isEmpty():
                continue
            edge = area.right() if right else area.left()
            origin, dpr = _anchor_screen(rect, edge, area.top(),
                                         (-1 if right else 1) * _DRAWER_WIDTH / 2, height / 2)
            scale = min(dpr, area.width() / _DRAWER_WIDTH, area.height() / height)
            rank = (scale / dpr, -abs(x - edge) - (area.top() - game.top()))
            if scale < min(.75 * dpr, 1.) or rank <= best:
                continue
            best = rank
            box = QRect(area.left(), area.top(), round(_DRAWER_WIDTH * scale), round(height * scale))
            if right:
                box.moveRight(edge)
            placement = _logical_box(box, origin, dpr)
        if placement is None:
            panel.hide()
        else:
            panel.present_build(placement, c.settings.hud_background_mode, changed, compact=bool(panel.advice))

    def undock(self):
        if self._client_edge:
            self.main_window.clearMask()
            self._client_edge = None

    def refresh_dock_mask(self):
        # 裁掉朝向客户端的一侧投影和输入区域，保证可见面板外的 2px 完全透空。
        if not self._client_edge:
            return
        window = self.main_window
        frame = window.frameGeometry()
        frame.moveTo(0, 0)
        panel = frame.marginsRemoved(window.contentsMargins())
        if self._client_edge == "left":
            frame.setLeft(panel.left())
        else:
            frame.setRight(panel.right())
        mask = QRegion(frame)
        if window.mask() != mask:
            window.setMask(mask)

    def dock(self, rect: WindowRect):
        window = self.main_window
        if (not self.controller.settings.dock_to_client or not window.isVisible()
                or window.isMinimized() or window.isMaximized() or window.isFullScreen()):
            return
        client, available = _desktop_area(rect)
        # 客户区已经换算为 Qt 逻辑像素。只约束圆角面板，投影可以延伸到屏幕边缘。
        margins = window.contentsMargins()
        panel = window.frameGeometry().marginsRemoved(margins)
        top = max(available.top(), min(client.top(), available.bottom() - panel.height() + 1))
        target = QRect(client.right() + 1 + _DOCK_GAP, top, panel.width(), panel.height())
        edge = "left"
        if not available.contains(target):
            target.moveRight(client.left() - 1 - _DOCK_GAP)
            edge = "right"
        # 两边都放不下则尊重原位置，不挤进游戏客户区或移到屏幕外。
        if not available.contains(target):
            self.undock()
            return
        self._client_edge = edge
        self.refresh_dock_mask()
        if panel.topLeft() != target.topLeft():
            window.move(target.marginsAdded(margins).topLeft())

    def isVisible(self):
        return self.drawer.isVisible() or any(label.isVisible() for label in self.labels)

    def ensure_topmost(self):
        for panel in (*self.labels, self.drawer):
            if panel.isVisible():
                ensure_topmost(panel)

    def hide(self):
        self._reserved_boxes.clear()
        for panel in (*self.labels, self.drawer):
            panel.hide()

    def close(self):
        for panel in (*self.labels, self.drawer):
            panel.close()
