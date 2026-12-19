"""Top view in board coordinates, with CPU thumbnails from the actual mesh."""
from functools import lru_cache

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QWidget


@lru_cache(maxsize=16)
def mesh_image(mesh, angled=False):
    tri = np.array(mesh.triangles)
    if angled:
        tri = tri @ np.array([[.8, -.36, .48], [.6, .48, -.64], [0, .8, .6]])
    lo = tri.min(axis=(0, 1))
    hi = tri.max(axis=(0, 1))
    scale = 280/max((hi-lo)[:2])
    normal = np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0])
    normal /= np.maximum(np.linalg.norm(normal, axis=1)[:, None], 1e-10)
    light = np.abs(normal @ np.array([-.45, .52, .72]))
    height = (tri[:,:,2].mean(axis=1)-lo[2])/max(hi[2]-lo[2], 1e-10)
    brightness = np.clip(48 + 124*light + 56*height, 50, 238).astype(int)
    points = (tri[:,:,:2]-[lo[0],hi[1]])*[scale,-scale]+1
    size = np.ceil((hi-lo)[:2]*scale).astype(int)+2
    image = QImage(int(size[0]), int(size[1]), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    try:
        for i in height.argsort():
            v = int(brightness[i])
            tint = QColor(int(v*.8), int(v*.95), v)
            p.setPen(QPen(tint, .8))
            p.setBrush(tint)
            p.drawPolygon(QPolygonF([QPointF(float(x), float(y)) for x, y in points[i]]))
    finally:
        p.end()
    return image, QRectF(lo[0], -hi[1], hi[0]-lo[0], hi[1]-lo[1])


def path(shape):
    result = QPainterPath()
    if shape is None or shape.is_empty:
        return result
    if shape.geom_type == 'Polygon':
        for ring in (shape.exterior, *shape.interiors):
            result.addPolygon(QPolygonF([QPointF(x,y) for x,y in ring.coords]))
            result.closeSubpath()
    else:
        for geom in getattr(shape, 'geoms', ()):
            result.addPath(path(geom))
    return result


class KeyCanvas(QWidget):
    selected = Signal(str)
    moved = Signal(str, tuple)
    hovered = Signal(str, tuple)

    def __init__(self, plan, meshes):
        super().__init__()
        self.plan, self.meshes = plan, meshes
        self.board = b = plan.board
        self.active = next(iter(plan.targets))
        self.preview = None
        self.step = .25
        self.errors = {}
        self.transform = QTransform()
        self.pads = {u: [path(s) for s in b.pads[u]] for u in b.parts}
        self.outline = path(b.outline)
        self.obstacles = {u:path(s) for u, (_,s) in b.obstacles.items()}
        self.show_mesh = True
        self.zoom = 1.
        self.offset = QPointF()
        self.pan = None
        self.setMouseTracking(True)
        self.setMinimumSize(380, 280)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def fit(self):
        self.zoom, self.offset = 1., QPointF()
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            self.draw(p)
        finally:
            p.end()

    def draw(self, p):
        b = self.board
        x0,y0,x1,y1 = b.outline.bounds
        k = min((self.width()-68)/(x1-x0), (self.height()-82)/(y1-y0))*self.zoom
        t = QTransform()
        t.translate(self.width()/2+self.offset.x(), self.height()/2+self.offset.y())
        t.scale(k, -k)
        t.translate(-(x0+x1)/2, -(y0+y1)/2)
        self.transform = t
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor('#101e2b'))
        p.setTransform(t)
        def draw(item, border, color, width=1):
            pen = QPen(QColor(border), width/k)
            p.setPen(pen)
            p.setBrush(QColor(color))
            p.drawPath(item)

        draw(self.outline, '#7bbdaf', '#123e41', 1.6)
        for uid, item in self.obstacles.items():
            if b.obstacles[uid][0] == '安装孔':
                draw(item, '#91c4bb', '#0d1c29', 1.6)
            else:
                draw(item, '#e58b7b', '#66b15b46')
        positions = dict(self.plan.targets)
        if self.preview:
            positions[self.active] = self.preview
        labels = []
        for uid in sorted(b.parts, key=lambda u: (u in positions, u==self.active)):
            part = b.parts[uid]
            if not part.anchor_mm:
                draw(path(b.envelopes[uid]), '#b89572', '#5c4942')
                continue
            origin = part.anchor_mm
            x, y = positions.get(uid, origin)
            selected = uid == self.active
            key = uid in positions
            fixed = not key or uid in self.plan.pinned
            color = ('#ff897b' if uid in self.errors else '#ffe18f' if selected else
                     '#c4b6f8' if fixed else '#62ddc9')
            if key and (x,y) != origin:
                pen = QPen(QColor('#8ac5c5'), 1/k, Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(path(b.envelopes[uid]))
                p.drawLine(QPointF(*origin), QPointF(x,y))
            p.save()
            p.translate(x-origin[0], y-origin[1])
            body = b.bodies.get(uid)
            if body is not None:
                draw(path(body), color, '#343c52' if fixed else '#235964')
            if self.show_mesh and uid in self.meshes:
                image, rect = mesh_image(self.meshes[uid])
                p.save()
                p.translate(*origin)
                p.rotate(part.rotation_deg)
                p.scale(1, -1)
                p.drawImage(rect, image)
                p.restore()
            for pad in self.pads[uid]:
                draw(pad, '#ffd489', '#baf4b452' if self.show_mesh else '#efb254', .7)
            if selected or uid in self.errors or fixed:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(color), 2/k if key else 1/k))
                p.drawPath(path(b.envelopes[uid]))
            p.restore()
            region = b.envelopes[uid]
            if not region.is_empty:
                left, bottom, right, top = region.bounds
                if selected or (right-left)*k > 30:
                    pt = t.map(QPointF(x, y+bottom-origin[1]))
                    labels.append((pt, b.name(uid)+(' · 固定' if fixed else ''), color))
        p.resetTransform()
        font = p.font()
        font.setPixelSize(12)
        font.setBold(True)
        p.setFont(font)
        occupied = []
        for pt, title, color in reversed(labels):
            p.setPen(QColor(color))
            rect = QRectF(pt.x()-65, pt.y()+2,130,18)
            if any(abs(pt.x()-x) < 51 and abs(pt.y()-y) < 17 for x,y in occupied):
                continue
            occupied.append((pt.x(),pt.y()))
            p.drawText(rect,Qt.AlignmentFlag.AlignCenter,title)
        p.setPen(QColor('#9ebacb'))
        p.drawText(14,22, f'顶视图    {x1-x0:.2f} × {y1-y0:.2f} mm    ·    +Y ↑')
        step = next((v for v in (10,5,2,1,.5,.1) if k*v < 104), .1)
        p.drawLine(16, self.height()-19, 16+int(k*step), self.height()-19)
        p.drawText(24+int(k*step), self.height()-15, f'{step:g} mm')

    def wheelEvent(self, event):
        factor = max(1., min(16., self.zoom*1.2**(event.angleDelta().y()/120)))/self.zoom
        center = event.position()-QPointF(self.width()/2, self.height()/2)
        self.zoom *= factor
        self.offset = center-(center-self.offset)*factor if self.zoom > 1 else QPointF()
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self.pan = event.position()-self.offset
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pos = self.transform.inverted()[0].map(event.position())
        for uid in sorted(self.plan.targets, key=lambda u:u!=self.active):
            x,y = self.plan.targets[uid]
            a,b,c,d = self.board.envelopes[uid].bounds
            ox,oy = self.board.parts[uid].anchor_mm
            if a <= pos.x()-x+ox <= c and b <= pos.y()-y+oy <= d:
                self.active = uid
                self.selected.emit(uid)
                if uid not in self.plan.pinned:
                    self.delta = pos-QPointF(x,y)
                    self.preview = (x,y)
                break

    def mouseMoveEvent(self, event):
        if self.pan is not None:
            self.offset = event.position()-self.pan
            self.update()
        elif self.preview is not None:
            pos = self.transform.inverted()[0].map(event.position())-self.delta
            self.preview = tuple(round(round(v/self.step)*self.step, 5) for v in (pos.x(),pos.y()))
            if not all(-200000 <= v <= 200000 for v in self.preview):
                self.preview = self.plan.targets[self.active]
            self.hovered.emit(self.active, self.preview)
            self.update()

    def mouseReleaseEvent(self, event):
        self.pan = None
        if self.preview is not None:
            at, self.preview = self.preview, None
            self.moved.emit(self.active, at)
