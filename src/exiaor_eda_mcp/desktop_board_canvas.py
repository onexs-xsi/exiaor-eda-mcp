"""Layered, read-only Qt view of canonical PCB geometry."""
from math import dist
from time import perf_counter

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QGraphicsItemGroup, QGraphicsPathItem, QGraphicsScene, QGraphicsSimpleTextItem, QGraphicsView, QStyleOptionGraphicsItem

from .board_lab.geometry import arc_parameters

BACKGROUND = "#14282c"
BOARD = "#1b3539"
OUTLINE = "#bcdfd3"
TOP = "#f19b7c"
BOTTOM = "#76b9df"
INNER = ("#c6a6e6", "#8dc8a0", "#d2b18c", "#8bbfc3")
THROUGH = "#ebc883"
PROTECTED = "#94a4aa"
_NET_MARK = QColor("#fff3ac")
POUR_LAYERS = {"pour": "pour-boundaries", "poured": "poured-copper"}


def _point(xy):
    return QPointF(xy[0], -xy[1])


def paint_path(shape):
    path = QPainterPath()
    oval = shape.get("oval")
    if oval:
        w, h = oval["width_mm"], oval["height_mm"]
        rect = QRectF(-w / 2, -h / 2, w, h)
        if oval["kind"] == "slot":
            path.addRoundedRect(rect, min(w, h) / 2, min(w, h) / 2)
        else:
            path.addEllipse(rect)
        center = oval["center"]
        transform = QTransform().translate(center[0], -center[1]).rotate(-oval["rotation_deg"])
        return transform.map(path)
    path.setFillRule(Qt.FillRule.OddEvenFill)
    for contour in shape.get("contours", ()):
        start = contour["start"]
        path.moveTo(_point(start))
        for segment in contour["segments"]:
            if len(segment) == 2:
                path.lineTo(_point(segment))
            elif len(segment) == 3:
                end = segment[:2]
                center, r, angle = arc_parameters(start, end, segment[2])
                path.arcTo(QRectF(center[0] - r, -center[1] - r, 2 * r, 2 * r), angle, segment[2])
            else:
                path.cubicTo(_point(segment[:2]), _point(segment[2:4]), _point(segment[4:]))
            start = segment[-2:] if len(segment) == 6 else segment[:2]
        if contour.get("closed"):
            path.closeSubpath()
    return path


def _pen(color, width=0, style=Qt.PenStyle.SolidLine):
    pen = QPen(QColor(color))
    pen.setWidthF(width)
    pen.setStyle(style)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _empty_workspace(painter, viewport):
    """Draw only in viewport space. The welcome artwork never enters the mirror."""
    rect = QRectF(viewport)
    gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
    gradient.setColorAt(0, QColor("#0e1f32"))
    gradient.setColorAt(1, QColor("#103344"))
    painter.fillRect(rect, gradient)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(_pen("#485290a7", 1.6))
    pitch = 22
    painter.drawPoints(QPolygonF([
        QPointF(x + .5, y + .5)
        for x in range(viewport.width() // 2 % pitch, viewport.width(), pitch)
        for y in range(viewport.height() // 2 % pitch, viewport.height(), pitch)
    ]))
    if viewport.height() < 350 or viewport.width() < 360:
        return
    painter.translate(rect.center().x(), rect.center().y() - 83)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    # Faint fan-out beyond the board, aligned to the viewport grid.
    for side in (-1, 1):
        painter.save()
        painter.scale(side, side)
        painter.setPen(_pen("#325270", 1.2))
        for y, length, dy in ((-27, 146, -22), (-16, 178, -11), (-5, 215, 0), (6, 162, 22), (17, 124, 33)):
            painter.drawPolyline(QPolygonF([QPointF(76, y), QPointF(90, y),
                                           QPointF(90 + abs(dy), y + dy), QPointF(length, y + dy)]))
            painter.drawEllipse(QPointF(length + 3, y + dy), 3, 3)
        painter.restore()
    painter.setPen(_pen("#327e7c", 1.4))
    painter.setBrush(QColor("#102f39"))
    painter.drawRoundedRect(QRectF(-78, -43, 156, 98), 9, 9)
    painter.setBrush(QColor("#124747"))
    painter.setPen(_pen("#68dec0", 1.7))
    painter.drawRoundedRect(QRectF(-78, -49, 156, 98), 9, 9)
    for side in (-1, 1):
        painter.save()
        painter.scale(side, side)
        for y in (-39, 39):
            painter.setPen(_pen("#79c9b8", 1.5))
            painter.setBrush(QColor("#112a36"))
            painter.drawEllipse(QPointF(67, y), 3.5, 3.5)
        painter.setPen(_pen("#68d5ba", 1.4))
        for i, y in enumerate((-15, -5, 5, 15)):
            turn = 31 + (i % 2) * 6
            yy = y * 1.6
            painter.drawPolyline(QPolygonF([QPointF(20, y), QPointF(turn, y),
                                           QPointF(turn + abs(yy-y), yy), QPointF(58, yy)]))
            painter.drawEllipse(QPointF(61, yy), 2.8, 2.8)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#edc98a"))
        for x in range(-40, 41, 10):
            painter.drawRoundedRect(QRectF(x - 2, -44, 4, 8), 1, 1)
        painter.restore()
    painter.setBrush(QColor("#0c2735"))
    painter.setPen(_pen("#8ee9d1", 1.5))
    painter.drawRoundedRect(QRectF(-21, -21, 42, 42), 4, 4)
    for _ in range(4):
        for x in range(-15, 16, 5):
            painter.drawLine(x, 22, x, 26)
        painter.rotate(90)
    painter.setPen(_pen("#337c7e", 1))
    painter.drawRoundedRect(QRectF(-14, -14, 28, 28), 2, 2)
    painter.setBrush(QColor("#8ee9d1"))
    painter.drawEllipse(QPointF(-9, -9), 2, 2)


class _Text(QGraphicsSimpleTextItem):
    def paint(self, painter, option, widget=None):
        if QStyleOptionGraphicsItem.levelOfDetailFromTransform(painter.worldTransform()) >= .75:
            super().paint(painter, option, widget)


class BoardCanvas(QGraphicsView):
    view_changed = Signal()
    picked = Signal(dict)
    measurement_changed = Signal(str)
    ready = Signal()
    moved_component = Signal(dict, float, float)
    guide_point = Signal(object)
    via_point = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("boardCanvas")
        self.setAccessibleName("PCB 只读画布")
        self.setAccessibleDescription("滚轮缩放，中键平移，方向键移动。测距模式下选择两个点。")
        self.setMinimumSize(260, 235)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFrameStyle(0)
        self.setScene(QGraphicsScene(self))
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
        self.setBackgroundBrush(QColor(BACKGROUND))
        self._groups = {}
        self._pour_groups = {}
        self._features = []
        self._refs = {}
        self._nets = {}
        self._highlight = ()
        self._through_items = []
        self._layers = set()
        self._outline = QPainterPath()
        self._outline.setFillRule(Qt.FillRule.OddEvenFill)
        self._data = []
        self._cursor = 0
        self._loaded = False
        self._preview = None
        self.load_stats = {}
        self._pan = None
        self._measuring = False
        self._marks = []
        self._active_net = ""
        self._selected = {}
        self._thumb = None
        self._drag = None
        self._editing_mode = ""
        self._component_items = {}
        self._guide = []
        self._findings = []
        self._local_wires = []
        self._tick = QTimer(self)
        self._tick.setSingleShot(True)
        self._tick.timeout.connect(self._add_batch)
        self.horizontalScrollBar().valueChanged.connect(self._changed)
        self.verticalScrollBar().valueChanged.connect(self._changed)

    @property
    def loaded(self):
        return self._loaded

    @staticmethod
    def layer_keys(feature):
        kind = feature["kind"]
        if kind in {"protected", "keepout", "via", "npth"}:
            return ("protection",) if kind in {"protected", "keepout"} else ("through",)
        if kind == "pad" and len(feature["layers"]) > 1:
            return ("through",)
        return feature["layers"]

    def preview(self, partial=None):
        # Never install provisional objects in the interactive scene.
        if partial and 'stage' not in partial and not self._preview:
            self._draw_start = perf_counter()
            self.load_stats = {}
        self._preview = partial
        self.viewport().update()

    def paintEvent(self, event):
        partial = getattr(self, '_preview', None)
        if not partial:
            super().paintEvent(event)
            if self.loaded and 'paint_ms' not in self.load_stats and self.load_stats:
                self.load_stats['paint_ms'] = round((perf_counter()-self._draw_start)*1000,2)
            return
        painter = QPainter(self.viewport())
        try:
            view = self.viewport().rect()
            painter.fillRect(view, QColor(BACKGROUND))
            painter.setPen(QColor('#c0dded'))
            net = partial.get('net')
            stage = partial.get('stage','读取')
            painter.drawText(18, 26, f"{stage} {partial['read']} / {partial['total']}  ·  预览" +
                             (f"  ·  {net}" if net else ''))
            if bounds := partial.get('bounds'):
                x0, y0, x1, y1 = bounds
                if x1 <= x0 or y1 <= y0:
                    return
                painter.translate(view.center())
                scale = .82 * min(view.width()/(x1-x0), view.height()/(y1-y0))
                painter.scale(scale,scale)
                painter.translate(-(x0+x1)/2, (y0+y1)/2)
                painter.setPen(_pen(OUTLINE))
                if not partial.get('outlines'):
                    painter.setPen(_pen(OUTLINE,0,Qt.PenStyle.DashLine))
                    painter.drawRect(QRectF(x0,-y1,x1-x0,y1-y0))
                for group,color in (('outlines',OUTLINE),('tracks','#ffc367')):
                    painter.setPen(_pen(color))
                    for feature in partial.get(group,()):
                        for shape in feature['geometry']:
                            painter.drawPath(paint_path(shape))
            self.load_stats.setdefault('first_preview_ms',round((perf_counter()-self._draw_start)*1000,2))
        finally:
            painter.end()

    def set_mirror(self, header, features, visible_layers):
        self._tick.stop()
        self._draw_start = self._last_frame = perf_counter()
        self.load_stats = dict(draw_batches=0, features=len(features))
        self._preview = None
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
        self._loaded = False
        self._data = features
        self._cursor = 0
        self._groups.clear()
        self._pour_groups.clear()
        self._refs.clear()
        self._nets.clear()
        self._features.clear()
        self._through_items.clear()
        self._highlight = ()
        self._selected = {}
        self._active_net = ""
        self._marks.clear()
        self._thumb = None
        self._drag = None
        self._component_items.clear()
        self._local_wires.clear()
        self._findings.clear()
        self._guide.clear()
        self._outline = QPainterPath()
        self._outline.setFillRule(Qt.FillRule.OddEvenFill)
        scene = self.scene()
        scene.setItemIndexMethod(QGraphicsScene.ItemIndexMethod.NoIndex)
        scene.clear()
        self._layers = set(visible_layers)
        copper = [layer["id"] for layer in header.get("layers", ()) if layer.get("copper_index") is not None]
        self._colors = {key: INNER[i % len(INNER)] for i, key in enumerate(copper)}
        if copper:
            self._colors[copper[-1]] = BOTTOM
            self._colors[copper[0]] = TOP
        self._colors.update(outline=OUTLINE, through=THROUGH, protection=PROTECTED, fly="#9ecbe6", document=PROTECTED)
        self._order = {key: 2 + (len(copper) - i) * 0.1 for i, key in enumerate(copper)}
        self._order.update(outline=10, through=11, protection=9, fly=12)
        if header:
            if len(features) > 160:
                net = getattr(self, 'net', '')
                outlines, priority, rest = [], [], []
                for feature in features:
                    if feature['kind'] == 'outline':
                        outlines.append(feature)
                    elif net and feature.get('net') == net:
                        priority.append(feature)
                    else:
                        rest.append(feature)
                self._data = outlines + priority + rest
                self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.NoViewportUpdate)
                self.preview(dict(bounds=header.get('outline_bounds_mm'), stage='绘制', read=0,
                                  total=len(features), net=net, outlines=outlines[:128], tracks=priority[:320]))
            self._tick.start(0)
        else:
            self.setSceneRect(QRectF())
            self.viewport().update()
            self._changed()

    def _group(self, key):
        group = self._groups.get(key)
        if group is None:
            group = QGraphicsItemGroup()
            self.scene().addItem(group)
            group.setZValue(self._order.get(key, 8))
            group.setVisible(key in self._layers)
            self._groups[key] = group
        return group

    def _pour_group(self, layer, kind):
        key = layer, kind
        group = self._pour_groups.get(key)
        if group is None:
            group = QGraphicsItemGroup(self._group(layer))
            group.setZValue(-.05 if kind == "poured" else .02)
            group.setVisible(POUR_LAYERS[kind] in self._layers)
            self._pour_groups[key] = group
        return group

    def _add_batch(self):
        self.load_stats['draw_batches'] += 1
        stop = min(self._cursor + 80, len(self._data))
        for feature in self._data[self._cursor:stop]:
            self._add_feature(feature)
        self._cursor = stop
        if stop < len(self._data):
            if self._preview and perf_counter()-self._last_frame >= .10:
                self._last_frame = perf_counter()
                self._preview['read'] = stop
                self.viewport().update()
            self._tick.start(0)
            return
        outline = self._outline.boundingRect()
        bounds = QRectF(outline)
        physical = QRectF(outline)
        for item in self._features:
            box = item.sceneBoundingRect()
            bounds = bounds.united(box)
            if item.data(0).get('kind') in ('component','pad','track','via','npth','outline'):
                physical = physical.united(box)
        if bounds.isEmpty():
            bounds = QRectF(-20, -10, 40, 20)
        self._bounds = physical if not physical.isEmpty() else bounds
        reserve = max(bounds.width(), bounds.height()) * .45
        self.scene().setSceneRect(bounds.adjusted(-reserve, -reserve, reserve, reserve))
        self.scene().setItemIndexMethod(QGraphicsScene.ItemIndexMethod.BspTreeIndex)
        self._data = []
        self._preview = None
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
        self._loaded = True
        self.set_layers(self._layers)
        self.fit_board()
        self.load_stats['draw_ms'] = round((perf_counter()-self._draw_start)*1000,2)
        self.viewport().update()
        self.ready.emit()

    def _add_feature(self, feature):
        kind = feature["kind"]
        for layer in self.layer_keys(feature):
            group = self._pour_group(layer, kind) if kind in POUR_LAYERS else self._group(layer)
            color = self._colors.get(layer, OUTLINE)
            for shape in feature["geometry"]:
                path = paint_path(shape)
                if kind == "outline":
                    for contour in shape["contours"]:
                        if contour["closed"]:
                            self._outline.addPath(paint_path({"contours": [contour]}))
                item = QGraphicsPathItem(path)
                group.addToGroup(item)
                data = {key: feature.get(key) for key in
                        ("id", "kind", "ref", "number", "net", "label", "locked", "owner_id")}
                data["layer"] = layer
                if kind == "via" and shape.get("oval") and (hole_shape := (feature.get("hole") or {}).get("oval")):
                    data["via_mm"] = (shape["oval"]["width_mm"], hole_shape["width_mm"])
                item.setData(0, data)
                if kind == "pad":
                    item.setZValue(.01)
                if kind == "component":
                    self._component_items[feature["id"]] = item
                filled = shape.get("filled", False)
                if kind in {"poured", "keepout", "protected", "npth", "component", "pour"}:
                    self._style_special(item, kind, color, shape)
                elif layer == "document" and kind == "artwork":
                    item.setPen(_pen(color, 0, Qt.PenStyle.DotLine))
                else:
                    item.setPen(QPen(Qt.PenStyle.NoPen) if filled else _pen(color, shape.get("width_mm", 0)))
                    if filled:
                        item.setBrush(QColor(color))
                self._features.append(item)
                if feature["net"]:
                    self._nets.setdefault(feature["net"], []).append(item)
                if layer == "through":
                    self._through_items.append((item, set(feature["layers"]), kind))
            if feature.get("hole"):
                hole = QGraphicsPathItem(paint_path(feature["hole"]))
                group.addToGroup(hole)
                hole.setPen(QPen(Qt.PenStyle.NoPen))
                hole.setBrush(QColor(BACKGROUND))
                hole.setZValue(.03)
                if layer == "through":
                    self._through_items.append((hole, set(feature["layers"]), kind))
            anchor = feature.get("anchor_mm")
            if kind in {"component", "text"} and anchor:
                name = feature["ref"] if kind == "component" else feature["label"]
                if name:
                    text = _Text(name)
                    font = QFont("Cascadia Code", 10)
                    font.setFamilies(["Cascadia Code", "Consolas", "Segoe UI"])
                    text.setFont(font)
                    text.setBrush(QColor("#e8f3ee"))
                    text.setScale(.023)
                    pos = _point(anchor)
                    text.setPos(pos + QPointF(.15, -.34))
                    text.setZValue(.075)
                    group.addToGroup(text)
            if feature["ref"] and kind == "component" and anchor:
                self._refs.setdefault(feature["ref"], anchor)

    @staticmethod
    def _style_special(item, kind, color, shape):
        fill = QColor(color)
        if kind == "poured":
            fill.setAlpha(88)
            item.setPen(QPen(Qt.PenStyle.NoPen) if shape["filled"] else _pen(fill, shape["width_mm"]))
            if shape["filled"]:
                item.setBrush(fill)
        elif kind in {"keepout", "protected"}:
            fill.setAlpha(38 if kind == "keepout" else 100)
            item.setBrush(fill)
            item.setPen(_pen(PROTECTED, 0, Qt.PenStyle.DashLine))
        elif kind == "npth":
            item.setBrush(QColor(BACKGROUND))
            item.setPen(_pen(THROUGH))
            item.setZValue(.1)
        elif kind == "component":
            fill.setAlpha(100)
            item.setPen(_pen(fill, 0, Qt.PenStyle.DotLine))
            item.setZValue(.06)
        else:
            fill.setAlpha(135)
            item.setPen(_pen(fill, 0, Qt.PenStyle.DashLine))

    def set_layers(self, values):
        self._layers = set(values)
        for key, group in self._groups.items():
            group.setVisible(key in self._layers)
        for (_, kind), group in self._pour_groups.items():
            group.setVisible(POUR_LAYERS[kind] in self._layers)
        for item, layers, kind in self._through_items:
            item.setVisible(kind == "npth" or bool(layers & self._layers))
        self._changed()

    def highlight(self, name):
        if name == self._active_net:
            return
        self._active_net = name
        self._highlight = tuple(self._nets.get(name, ()))
        for item in self._features:
            item.setOpacity(.23 if name and item.data(0).get("net") else 1)
        for item in self._highlight:
            item.setOpacity(1)
        self.viewport().update()
        self._changed()

    def focus_ref(self, ref):
        anchor = self._refs.get(ref)
        if anchor is None:
            raise ValueError("当前设计没有该器件")
        self.centerOn(_point(anchor))
        self._selected = {"ref": ref}
        self._changed()

    def focus_viewport(self, values):
        x1, y1, x2, y2 = values
        self.fitInView(QRectF(x1, -y2, x2 - x1, y2 - y1), Qt.AspectRatioMode.KeepAspectRatio)
        self._changed()

    def focus_point(self, at):
        self.centerOn(_point(at))
        self._changed()

    def set_editing_mode(self, mode):
        self._editing_mode = mode
        self._drag = None
        self.viewport().setCursor(Qt.CursorShape.CrossCursor if mode or self._measuring else Qt.CursorShape.ArrowCursor)
        self.viewport().update()

    def set_guide(self, points):
        self._guide = list(map(_point, points))
        self._changed()
        self.viewport().update()

    def set_local_drc(self, result):
        self._local_wires = [(_point(w["start_mm"]), _point(w["end_mm"])) for w in result["ratlines"]]
        self._findings = [(_point(row["at_mm"]), row["severity"]) for row in result["violations"] if row["at_mm"]]
        self._changed()
        self.viewport().update()

    def fit_board(self):
        if self._loaded:
            self.fitInView(self._bounds.adjusted(-1, -1, 1, 1), Qt.AspectRatioMode.KeepAspectRatio)
            self.centerOn(self._bounds.center())
            self._changed()

    def zoom_step(self, factor):
        if self._loaded and .25 <= abs(self.transform().m11()) * factor <= 1200:
            self.scale(factor, factor)
            self._changed()

    def set_measuring(self, enabled):
        self._measuring = enabled
        self._marks.clear()
        self.viewport().setCursor(Qt.CursorShape.CrossCursor if enabled or self._editing_mode else Qt.CursorShape.ArrowCursor)
        self.measurement_changed.emit("选择起点" if enabled else "")
        self.viewport().update()
        self._changed()

    def ui_state(self):
        rect = self.mapToScene(self.viewport().rect()).boundingRect()
        return {
            "viewport_mm": [round(v, 4) for v in (rect.left(), -rect.bottom(), rect.right(), -rect.top())] if self._loaded else None,
            "selected_refs": [self._selected["ref"]] if self._selected.get("ref") else [],
            "selected_nets": list(dict.fromkeys(n for n in (self._active_net, self._selected.get("net")) if n)),
            "visible_layers": sorted(self._layers),
        }

    def _changed(self, *_):
        self._thumb = None
        self.view_changed.emit()

    def thumbnail(self, max_width):
        if not self._loaded:
            raise ValueError("当前没有可抓取的 PCB 设计")
        if self._thumb is not None and self._thumb[0] == max_width:
            return self._thumb[1]
        w = min(max_width, max(self.viewport().width(), int(self.viewport().width() * self.devicePixelRatioF())))
        h = max(1, round(w * self.viewport().height() / max(1, self.viewport().width())))
        image = QImage(QSize(w, h), QImage.Format.Format_RGB32)
        image.fill(QColor(BACKGROUND))
        painter = QPainter(image)
        self.render(painter, QRectF(0, 0, w, h), self.viewport().rect())
        painter.end()
        self._thumb = max_width, image
        return image

    def wheelEvent(self, event):
        self.zoom_step(1.2 if event.angleDelta().y() > 0 else 1 / 1.2)
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._changed()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_step(1.2)
        elif event.key() == Qt.Key.Key_Minus:
            self.zoom_step(1 / 1.2)
        elif event.key() == Qt.Key.Key_0:
            self.fit_board()
        elif event.key() == Qt.Key.Key_Escape and self._measuring:
            self.set_measuring(True)
        elif event.key() == Qt.Key.Key_Escape and self._drag is not None:
            self._drag = None
            self.viewport().update()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan = event.position()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if self._loaded and event.button() == Qt.MouseButton.LeftButton:
            point = self.mapToScene(event.position().toPoint())
            if self._measuring:
                if len(self._marks) == 2:
                    self._marks.clear()
                self._marks.append(point)
                if len(self._marks) == 2:
                    value = dist(*((p.x(), p.y()) for p in self._marks))
                    self.measurement_changed.emit(f"{value:.3f} mm")
                else:
                    self.measurement_changed.emit("选择终点")
                self.viewport().update()
            elif self._editing_mode == "guide":
                self.guide_point.emit((point.x(), -point.y()))
            elif self._editing_mode == "via":
                self.via_point.emit((point.x(), -point.y()))
            else:
                item = next((i for i in self.items(event.position().toPoint()) if i.data(0)), None)
                if self._editing_mode == "move":
                    owner = (item.data(0) or {}).get("owner_id") if item is not None else None
                    component = self._component_items.get(owner)
                    if component is None:
                        component = min((candidate for candidate in self._component_items.values()
                                         if candidate.isVisible() and candidate.path().contains(candidate.mapFromScene(point))),
                                        key=lambda c: c.boundingRect().width() * c.boundingRect().height(), default=None)
                    if component is not None:
                        item = component
                        if not item.data(0).get("locked"):
                            self._drag = (item.data(0), component.sceneBoundingRect(), point, point)
                self._selected = item.data(0) if item is not None else {}
                self.picked.emit(self._selected)
            self._changed()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._pan is not None:
            delta = self._pan - event.position()
            self._pan = event.position()
            for bar, step in ((self.horizontalScrollBar(), delta.x()), (self.verticalScrollBar(), delta.y())):
                bar.setValue(bar.value() + round(step))
            event.accept()
        elif self._drag is not None:
            item, bounds, start, _ = self._drag
            end = self.mapToScene(event.position().toPoint())
            self._drag = (item, bounds, start, end)
            self.viewport().update()
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton and self._pan is not None:
            self._pan = None
            self.viewport().setCursor(Qt.CursorShape.CrossCursor if self._measuring or self._editing_mode else Qt.CursorShape.ArrowCursor)
            event.accept()
        elif event.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            item, _, start, _ = self._drag
            self._drag = None
            delta = self.mapToScene(event.position().toPoint()) - start
            if dist((0,0),(delta.x(),delta.y())) * abs(self.transform().m11()) > 3:
                self.moved_component.emit(item,delta.x(),-delta.y())
            self.viewport().update()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def drawBackground(self, painter, rect):
        super().drawBackground(painter, rect)
        if self._loaded and "outline" in self._layers:
            painter.fillPath(self._outline, QColor(BOARD))

    def drawForeground(self, painter, rect):
        if not self._loaded:
            painter.save()
            painter.resetTransform()
            if self._data:
                painter.setPen(QColor("#c7ddd8"))
                painter.drawText(self.viewport().rect(), Qt.AlignmentFlag.AlignCenter, "正在绘制 PCB 设计")
            else:
                _empty_workspace(painter, self.viewport().rect())
            painter.restore()
            return
        pixel = 1 / max(abs(self.transform().m11()), .001)
        if "local-fly" in self._layers and self._local_wires:
            painter.setPen(_pen("#f0d798", 0, Qt.PenStyle.DashLine))
            for first, second in self._local_wires:
                painter.drawLine(first, second)
        if "drc" in self._layers:
            for at, severity in self._findings:
                color = "#ff776f" if severity in ("fatal","error") else "#ffcf81"
                painter.setPen(_pen(color,0))
                painter.drawEllipse(at, 4*pixel, 4*pixel)
        if self._guide:
            painter.setPen(_pen("#e9dc8c", 0, Qt.PenStyle.DashLine))
            for p, q in zip(self._guide, self._guide[1:]):
                painter.drawLine(p, q)
            for p in self._guide:
                painter.drawEllipse(p, 3*pixel, 3*pixel)
        if self._drag:
            _, bounds, start, end = self._drag
            painter.setPen(_pen("#fff3ac", 0, Qt.PenStyle.DashLine))
            painter.drawRect(bounds.translated(end-start))
        if self._marks:
            painter.setPen(_pen(_NET_MARK, 0, Qt.PenStyle.DashLine))
            radius = 4 / max(abs(self.transform().m11()), .001)
            for point in self._marks:
                painter.drawEllipse(point, radius, radius)
            if len(self._marks) == 2:
                painter.drawLine(*self._marks)
        painter.save()
        scale = max(abs(self.transform().m11()), .001)
        viewport_edge = self.mapToScene(self.viewport().rect().bottomLeft())
        painter.translate(viewport_edge)
        painter.scale((-1 if self.transform().m11()<0 else 1) / scale, 1 / scale)
        length = next((n for n in (.001, .01, .1, 1, 5, 10, 50, 100, 500) if scale * n >= 50), 500)
        y = -15
        painter.setPen(_pen(OUTLINE))
        painter.drawLine(QPointF(14, y), QPointF(14 + length * scale, y))
        for x in (14, 14 + length * scale):
            painter.drawLine(QPointF(x, y - 4), QPointF(x, y + 3))
        painter.drawText(QPointF(14, y - 8), f"{length:g} mm")
        painter.restore()
