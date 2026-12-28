"""推荐徽章的小图标。按 24 × 24 画布绘制，不依赖系统符号字体。"""

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QLabel


def _pen(color, width):
    return QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def _gradient(top, bottom):
    fill = QLinearGradient(0, 4, 0, 22)
    fill.setColorAt(0, QColor(top))
    fill.setColorAt(1, QColor(bottom))
    return fill


def _glint(p, x, y, radius, color="#FFF7C4"):
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(color))
    star = QPainterPath(QPointF(x, y - radius))
    for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):
        star.quadTo(x, y, x + dx * radius, y + dy * radius)
    p.drawPath(star)


def _crown(p):
    crown = QPainterPath(QPointF(3.9, 18))
    crown.lineTo(1.4, 8)
    crown.quadTo(1, 5.9, 3, 7)
    crown.lineTo(7.4, 9.4)
    crown.lineTo(10.8, 3.5)
    crown.quadTo(12, 1.4, 13.2, 3.5)
    crown.lineTo(16.6, 9.4)
    crown.lineTo(21, 7)
    crown.quadTo(23, 5.9, 22.6, 8)
    crown.lineTo(20.1, 18)
    crown.closeSubpath()
    p.setBrush(_gradient("#FFF9A7", "#FFAC2E"))
    p.setPen(_pen("#FFE4A0", 1.3))
    p.drawPath(crown)
    p.setBrush(QColor("#FFAB37"))
    p.drawRoundedRect(QRectF(3.8, 17.3, 16.4, 3.6), 1.8, 1.8)
    p.setPen(Qt.NoPen)
    for x in (8, 16):
        p.setBrush(QColor("#613121"))
        p.drawEllipse(QPointF(x, 13.3), 1.45, 2.05)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QPointF(x - .35, 12.6), .6, .6)
    _glint(p, 12, 9, 2.6, "#FF784D")
    _glint(p, 4.7, 3, 2.4)
    _glint(p, 19.5, 3.9, 2.9)


def _star(p):
    star = QPainterPath(QPointF(9.9, 3))
    star.quadTo(12, -.4, 14.1, 3)
    star.lineTo(16.4, 7)
    star.lineTo(21, 8)
    star.quadTo(24.4, 8.9, 21.9, 12)
    star.lineTo(18.7, 15.2)
    star.lineTo(19.1, 19.8)
    star.quadTo(19.3, 23.1, 16, 21.7)
    star.lineTo(12, 19.8)
    star.lineTo(8, 21.7)
    star.quadTo(4.7, 23.1, 4.9, 19.8)
    star.lineTo(5.3, 15.2)
    star.lineTo(2.1, 12)
    star.quadTo(-.4, 8.9, 3, 8)
    star.lineTo(7.6, 7)
    star.closeSubpath()
    p.setBrush(_gradient("#C6FFFF", "#23DFD5"))
    p.setPen(_pen("#6834F6E7", 3))
    p.drawPath(star)
    p.setPen(_pen("#A9FAFF", 1))
    p.drawPath(star)
    p.setPen(_pen("#064857", 1.7))
    for x in (8.5, 15.5):
        p.drawArc(QRectF(x - 1.3, 10.8, 2.6, 3.6), 0, 180 * 16)
    p.drawArc(QRectF(10.6, 12.2, 2.8, 3.4), 180 * 16, 180 * 16)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#FF94A8"))
    for x in (7.4, 16.6):
        p.drawEllipse(QPointF(x, 14.7), 1.6, .95)


def _dice(p):
    p.save()
    p.translate(11.4, 12.6)
    p.rotate(-15)
    p.translate(-12, -12)
    p.setPen(_pen("#FFD1CD", 1.4))
    p.setBrush(_gradient("#FFA19D", "#F14F78"))
    p.drawRoundedRect(QRectF(3.4, 3.4, 17.2, 17.2), 4.9, 4.9)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#FFF8DA"))
    for x, y in ((8, 8), (16, 8), (12, 12), (8, 16), (16, 16)):
        p.drawEllipse(QPointF(x, y), 1.65, 1.65)
    p.restore()
    p.setPen(_pen("#FFD7B9", 1.35))
    p.setBrush(Qt.NoBrush)
    swirl = QPainterPath(QPointF(2, 3))
    swirl.cubicTo(7, -.4, 5, 6, 8.2, 3)
    p.drawPath(swirl)
    _glint(p, 20.6, 3.8, 3.3)


def _gift(p):
    p.setPen(_pen("#DFCEFF", 1.4))
    p.setBrush(_gradient("#DFBEFF", "#9861D9"))
    p.drawRoundedRect(QRectF(3.6, 9.5, 16.8, 12.4), 2.9, 2.9)
    p.setPen(_pen("#FFCCE8", 2.2))
    bow = QPainterPath(QPointF(12, 8))
    bow.cubicTo(9, -2.3, 1, 5.9, 12, 8)
    bow.cubicTo(15, -2.3, 23, 5.9, 12, 8)
    p.drawPath(bow)
    p.setPen(_pen("#E4D9FF", 1.2))
    p.setBrush(QColor("#C7A3FF"))
    p.drawRoundedRect(QRectF(2, 7.6, 20, 4.1), 1.7, 1.7)
    p.fillRect(QRectF(10, 7.1, 4, 4.9), QColor("#FFCEE9"))
    question = QPainterPath(QPointF(9.9, 14.8))
    question.cubicTo(10.7, 11.6, 16.7, 14.3, 12.9, 16.6)
    question.lineTo(12.1, 17.2)
    p.setPen(_pen("#FFF29C", 2))
    p.drawPath(question)
    p.drawPoint(QPointF(12.1, 19.9))
    _glint(p, 21.4, 4.5, 2.5)


_ICONS = {"best": _crown, "pick": _star, "reroll": _dice, "mystery": _gift}


def paint_cute_icon(painter: QPainter, rect: QRect | QRectF, kind: str) -> None:
    draw = _ICONS[kind]
    size = min(rect.width(), rect.height())
    painter.save()
    try:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setClipRect(QRectF(rect), Qt.IntersectClip)
        painter.translate(QRectF(rect).center() - QPointF(size / 2, size / 2))
        painter.scale(size / 24, size / 24)
        draw(painter)
    finally:
        painter.restore()


def cute_icon_pixmap(kind: str, size: int) -> QPixmap:
    image = QPixmap(size, size)
    image.fill(Qt.transparent)
    with QPainter(image) as painter:
        paint_cute_icon(painter, image.rect(), kind)
    return image


def cute_icon_label(kind: str) -> QLabel:
    icon = QLabel()
    icon.setFixedSize(16, 16)
    icon.setObjectName("actionIcon")
    icon.setProperty("kind", kind)
    ratio = icon.devicePixelRatioF()
    image = cute_icon_pixmap(kind, round(16 * ratio))
    image.setDevicePixelRatio(ratio)
    icon.setPixmap(image)
    return icon
