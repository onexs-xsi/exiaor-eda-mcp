"""Resolution independent, local artwork for the native workbench."""
from .desktop_theme import color as theme_color
from math import ceil

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFrame


def _pen(color, width=1):
    return QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin)


def _chip(p):
    """Draw an exposed QFN and its fan-out in board coordinates."""
    p.save()
    p.scale(1.2, .61)
    p.rotate(39)
    for side in range(4):
        for i in range(9):
            y = (i - 4) * 12
            bend = 90 + abs(i - 4) * 7 + (side % 2) * 12
            delta = (i - 4) * 19
            end = bend + abs(delta)
            route = QPainterPath(QPointF(70, y))
            route.lineTo(bend, y)
            route.lineTo(end, y + delta)
            x = end + (19, 83, 42, 26)[(i + side) % 4]
            route.lineTo(x, y + delta)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(_pen('#6281cfce' if i % 3 else '#a468e7be', 1.35))
            p.drawPath(route)
            p.setBrush(QColor('#11565d'))
            p.drawEllipse(QPointF(x, y + delta), 3.2, 3.2)
            if i % 3:
                p.setPen(_pen('#4051bda8'))
                p.drawLine(QPointF(x + 4, y + delta), QPointF(470, y + delta))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor('#80cdbb'))
            p.drawRoundedRect(QRectF(58, y - 2.7, 16, 5.4), 1, 1)
        p.rotate(90)
    p.setPen(_pen('#83e3ce', 1.4))
    p.setBrush(QColor('#0c363f'))
    p.drawRoundedRect(QRectF(-63, -63, 126, 126), 9, 9)
    p.restore()

    p.save()
    p.translate(0, -9)
    p.scale(1.2, .61)
    p.rotate(39)
    grad = QLinearGradient(-60, -60, 60, 60)
    grad.setColorAt(0, QColor('#267078'))
    grad.setColorAt(1, QColor('#123346'))
    p.setBrush(grad)
    p.setPen(_pen('#84e8d3', 1.7))
    p.drawRoundedRect(QRectF(-63, -63, 126, 126), 9, 9)
    p.setPen(_pen('#409493'))
    p.drawRoundedRect(QRectF(-52, -52, 104, 104), 4, 4)
    p.setBrush(QColor('#7bdfcf'))
    p.drawEllipse(QPointF(-44, -44), 3.0, 3.0)
    p.setPen(_pen('#b4f6e5'))
    font = QFont('Segoe UI')
    font.setPixelSize(29)
    font.setBold(True)
    p.setFont(font)
    p.drawText(QRectF(-54, -28, 108, 56), Qt.AlignmentFlag.AlignCenter, 'EDA')
    p.restore()


class CircuitMark(QFrame):
    """Paint behind the layout, keeping the copy legible at any panel width."""
    _background = None

    def paintEvent(self, event):
        dpr = self.devicePixelRatioF()
        w, h = self.width(), self.height()
        key = (w, h, dpr)
        if getattr(self, '_size', None) != key:
            self._size = key
            self._background = QPixmap(ceil(w * dpr), ceil(h * dpr))
            self._background.setDevicePixelRatio(dpr)
            self._background.fill(Qt.GlobalColor.transparent)
            with QPainter(self._background) as p:
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                clip = QPainterPath()
                clip.addRoundedRect(QRectF(0, 0, w, h), 14, 14)
                p.setClipPath(clip)
                fill = QLinearGradient(0, 0, w, h * 2)
                fill.setColorAt(0, QColor('#102f47'))
                fill.setColorAt(.55, QColor('#114456'))
                fill.setColorAt(1, QColor('#08665f'))
                p.fillRect(self.rect(), fill)
                if w >= 530:
                    p.save()
                    p.setPen(_pen('#3459cebd', 1.5))
                    for x in range(w - 10, int(.40 * w), -16):
                        for y in range(10, h, 16):
                            p.drawPoint(x, y)
                    p.translate(w - min(325, w * .21), h * .53)
                    zoom = min(1.22, w / 895, h / 165)
                    p.scale(zoom, zoom)
                    _chip(p)
                    p.restore()
                    veil = QLinearGradient(0, 0, w, 0)
                    veil.setColorAt(0, QColor('#102f47'))
                    veil.setColorAt(.39, QColor('#113d51'))
                    veil.setColorAt(.68, QColor('#00114456'))
                    p.fillRect(self.rect(), veil)
        with QPainter(self) as p:
            p.drawPixmap(0, 0, self._background)


class DiagramRing(QFrame):
    """Draw an accessible summary of the actual drawing inventory."""
    palette_colors = ('#0b9983', '#497fd3', '#a7b8cc')

    def __init__(self):
        super().__init__()
        self.setFixedSize(92, 92)
        self._counts = ()

    def set_counts(self, counts):
        if self._counts != counts:
            self._counts = counts
            self.setAccessibleName(f'共 {sum(counts)} 张图纸')
            self.update()

    def paintEvent(self, event):
        total = sum(self._counts)
        if not total:
            return
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            start = 0
            for count, color in zip(self._counts, self.palette_colors):
                if count:
                    pen = _pen(color, 9)
                    pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                    p.setPen(pen)
                    gap = 32 if total > count else 0
                    arc = round(5760 * count / total)
                    p.drawArc(6, 6, 80, 80, 1440 - start, -max(4, arc - gap))
                    start += arc
            font = self.font()
            font.setPixelSize(21 if total < 10000 else 15)
            font.setBold(True)
            p.setFont(font)
            p.setPen(QColor(theme_color('heading')))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, str(total))
