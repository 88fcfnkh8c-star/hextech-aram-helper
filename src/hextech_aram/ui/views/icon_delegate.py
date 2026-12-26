"""仅为可见榜单、战绩行加载和绘制圆角图标。"""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QStyledItemDelegate

CARD_LIST_STYLE = """
QTableWidget { background: transparent; border: none; }
QTableWidget::item:selected, QTableWidget::item:hover { background: transparent; border: none; }
"""


class IconDelegate(QStyledItemDelegate):
    """榜单和战绩仅为可见行请求图标，避免长列表实例化大量控件。"""

    def __init__(self, controller, table):
        super().__init__(table)
        self.controller = controller
        self.icons = {}
        controller.icon_ready.connect(self._ready)
        controller.data_changed.connect(self.icons.clear)

    def _ready(self, kind, ident, path):
        if (kind, ident) in self.icons:
            self.icons[kind, ident] = QPixmap(path)
            self.parent().viewport().update()

    def draw_icon(self, painter, rect, kind, ident, name, color):
        key = kind, ident
        if key not in self.icons:
            path = self.controller.request_icon(*key)
            self.icons[key] = QPixmap(str(path)) if path else QPixmap()
        image = self.icons[key]
        painter.save()
        path = QPainterPath()
        path.addRoundedRect(QRectF(rect), 8, 8)
        painter.fillPath(path, QColor("#1A3250"))
        if image.isNull():
            painter.setPen(QColor(color))
            painter.drawText(rect, Qt.AlignCenter, name[:1] or "◇")
        else:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.setClipPath(path, Qt.IntersectClip)
            side = min(image.width(), image.height())
            source = QRectF((image.width() - side) / 2, (image.height() - side) / 2, side, side)
            painter.drawPixmap(QRectF(rect), image, source)
        painter.restore()
