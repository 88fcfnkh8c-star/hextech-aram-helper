"""分别标定主屏整卡和游戏客户区标题带，保存前只编辑副本。"""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QDialog, QHBoxLayout, QVBoxLayout

from ..config import DEFAULT_CARD_TITLE_REGIONS, DEFAULT_OCR_REGIONS
from ..monitor import window_tracker
from ..ocr.game_scanner import card_regions_for, title_regions_for
from .game_hud import _desktop_area
from .theme import CYAN, GOLD, PURPLE, button, card, label


class RegionCalibrator(QDialog):
    colors = (GOLD, CYAN, PURPLE)
    grip = 9

    def __init__(self, controller, parent=None, *, titles=False):
        super().__init__(parent, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Dialog)
        self.controller = controller
        self.titles = titles
        self.setProperty("frameless", True)
        self.drag = None
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setWindowTitle("校准海克斯卡片")
        area = QGuiApplication.primaryScreen().geometry()
        if titles:
            window = window_tracker.find_lol_game_window()
            client = _desktop_area(window[1])[0] if window else None
            aligned = client is not None and client.isValid()
            if aligned:
                area = client
            width, height = (window[1].width, window[1].height) if aligned else (area.width(), area.height())
            self.defaults = title_regions_for(width, height, DEFAULT_CARD_TITLE_REGIONS)
            self.regions = list(title_regions_for(width, height, controller.settings.card_title_regions))
        else:
            self.defaults = card_regions_for(area.width(), area.height(), DEFAULT_OCR_REGIONS)
            self.regions = list(card_regions_for(area.width(), area.height(), controller.settings.ocr_regions))
        self.setGeometry(area)
        self.toolbar = card()
        self.toolbar.setParent(self)
        layout = QHBoxLayout(self.toolbar)
        hints = QVBoxLayout()
        hints.addWidget(label("框选三卡标题，拉动边角调整" if titles else "拖动卡片，拉动边或角调整大小", 14, GOLD, True))
        if titles:
            status = "已对齐 LOL 游戏窗口" if aligned else "未检测到游戏窗口，当前按主屏预览"
            hints.addWidget(label(status, 12, CYAN if aligned else GOLD))
        layout.addLayout(hints)
        for text, callback, style in (("恢复默认", self.reset_regions, ""),
                                      ("取消  Esc", self.reject, ""), ("保存  回车", self.accept, "accent")):
            item = button(text, style)
            item.setAutoDefault(False)
            item.clicked.connect(callback)
            layout.addWidget(item)
        self.toolbar.adjustSize()

    def resizeEvent(self, event):
        self.toolbar.move(max(0, (self.width() - self.toolbar.width()) // 2), 18)
        super().resizeEvent(event)

    def reset_regions(self):
        self.regions = list(self.defaults)
        self.update()

    def accept(self):
        # 保存未调整的默认值时保留自适应能力，避免把当前超宽屏比例写死。
        use_defaults = tuple(self.regions) == self.defaults
        if self.titles:
            self.controller.set_title_regions(DEFAULT_CARD_TITLE_REGIONS if use_defaults else self.regions)
            self.controller.notice.emit("已保存自动扫卡的标题区域")
        else:
            self.controller.set_regions(DEFAULT_OCR_REGIONS if use_defaults else self.regions)
            self.controller.notice.emit("已保存三张卡片的识别区域")
        super().accept()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.accept()
        else:
            super().keyPressEvent(event)

    def card_rect(self, i):
        x, y, w, h = self.regions[i]
        return QRectF(x * self.width(), y * self.height(), w * self.width(), h * self.height())

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(3, 10, 25, 155))
        if self.titles:
            cell = min(self.width() / 16, self.height() / 9)
            frame = QRectF(0, 0, 16 * cell, 9 * cell)
            frame.moveCenter(QRectF(self.rect()).center())
            p.setPen(QPen(QColor(121, 210, 247, 98), 1, Qt.DashLine))
            p.drawRect(frame)
            p.setPen(QPen(QColor(121, 210, 247, 42), 1))
            for i in range(1, 16):
                x = frame.x() + i * cell
                p.drawLine(QPointF(x, frame.top()), QPointF(x, frame.bottom()))
            for i in range(1, 9):
                y = frame.y() + i * cell
                p.drawLine(QPointF(frame.left(), y), QPointF(frame.right(), y))
        for i, color in enumerate(self.colors):
            rect = self.card_rect(i)
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.fillRect(rect, QColor(9, 20, 40, 18))
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            p.setPen(QPen(QColor(color), 2))
            p.drawRect(rect)
            for x in (rect.left(), rect.center().x(), rect.right()):
                for y in (rect.top(), rect.center().y(), rect.bottom()):
                    if QPointF(x, y) != rect.center():
                        p.fillRect(QRectF(x - 4, y - 4, 8, 8), QColor(color))
            tag = QRectF(rect.center().x() - 41, max(0., rect.top() - 35), 82, 27)
            p.fillRect(tag, QColor("#091428"))
            p.drawText(tag, Qt.AlignCenter, f"卡片 {i + 1}")
        p.end()

    def _hit(self, pos):
        for i in reversed(range(3)):
            rect = self.card_rect(i)
            g = self.grip
            if rect.adjusted(-g, -g, g, g).contains(pos):
                horizontal = "l" if abs(pos.x() - rect.left()) <= g else (
                    "r" if abs(pos.x() - rect.right()) <= g else "")
                vertical = "t" if abs(pos.y() - rect.top()) <= g else (
                    "b" if abs(pos.y() - rect.bottom()) <= g else "")
                return i, horizontal + vertical
        return None, ""

    def mousePressEvent(self, event):
        index, edge = self._hit(event.position())
        if index is not None and event.button() == Qt.LeftButton:
            self.drag = index, edge, event.position(), self.card_rect(index)

    def mouseReleaseEvent(self, event):
        self.drag = None

    def mouseMoveEvent(self, event):
        if not self.drag:
            index, edge = self._hit(event.position())
            cursor = {"lt": Qt.SizeFDiagCursor, "rb": Qt.SizeFDiagCursor,
                      "rt": Qt.SizeBDiagCursor, "lb": Qt.SizeBDiagCursor,
                      "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor,
                      "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor}
            self.setCursor(Qt.ArrowCursor if index is None else cursor.get(edge, Qt.SizeAllCursor))
            return
        index, edge, start, original = self.drag
        d = event.position() - start
        w, h = self.width(), self.height()
        r = QRectF(original)
        if not edge:
            r.moveLeft(max(0., min(w - r.width(), original.x() + d.x())))
            r.moveTop(max(0., min(h - r.height(), original.y() + d.y())))
        if "l" in edge:
            r.setLeft(max(0., min(r.left() + d.x(), r.right() - 40)))
        if "r" in edge:
            r.setRight(min(w, max(r.right() + d.x(), r.left() + 40)))
        min_height = 14 if self.titles else 40
        if "t" in edge:
            r.setTop(max(0., min(r.top() + d.y(), r.bottom() - min_height)))
        if "b" in edge:
            r.setBottom(min(h, max(r.bottom() + d.y(), r.top() + min_height)))
        x, y = r.x() / w, r.y() / h
        self.regions[index] = (x, y, min(1 - x, r.width() / w), min(1 - y, r.height() / h))
        self.update()
