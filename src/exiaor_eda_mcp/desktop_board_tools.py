"""Selection, snapping and direct manipulation for the native Board Lab canvas."""
from collections import deque
from math import dist
from time import perf_counter

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainterPath, QPainterPathStroker
from PySide6.QtWidgets import QRubberBand

from .desktop_board_canvas import BoardCanvas, paint_path, _point, _pen


def vertices(f):
    if f.get('kind')!='track' or len(f['geometry'])!=1:
        return []
    paths=f['geometry'][0].get('contours') or []
    if len(paths)!=1 or paths[0]['closed'] or any(len(s) not in (2,3) for s in paths[0]['segments']):
        return []
    return [paths[0]['start'],*(s[:2] for s in paths[0]['segments'])]


class WorkspaceCanvas(BoardCanvas):
    edit_requested=Signal(dict)
    coordinates=Signal(float,float)
    selection_count=Signal(int)

    def __init__(self,parent=None):
        super().__init__(parent)
        self.setAccessibleName('PCB 交互画布')
        self.setAccessibleDescription('滚轮缩放，中键平移。Tab 切换重叠对象，F 聚焦选区，Esc 取消草稿。')
        self.setMouseTracking(True)
        self._fit_position = None
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.raw={}
        self.graphics={}
        self.active_layer=''
        self.solo=False
        self.fill_opacity=1.
        self.grid_mm=.05
        self.snap=True
        self.net=''
        self.selected_ids=set()
        self.hover_id=None
        self.cursor_mm=None
        self.cycle=[]
        self.cycle_index=0
        self.rubber=QRubberBand(QRubberBand.Shape.Rectangle,self.viewport())
        self.rect_start=None
        self.stroke=[]
        self.edit_drag=None
        self.diff_paths=[]
        self.heat_marks=[]
        self.heat_cells=[]
        self.notes=[]
        self.frames=deque(maxlen=180)
        self.rules_by_net={}
        self.preview_shape=None
        self.preview_text=''
        self.preview_contact=False
        self.last_preview=0.
        self._view_bottom=False
        self._snap_label=''
        self._selection_layer=None

    def set_mirror(self,header,features,visible_layers):
        self._fit_position = None
        self.selected_ids.clear()
        self.graphics.clear()
        self.net = header.get('preview_net', '')
        self.raw={f['id']:f for f in features}
        self.hover_id=None
        self.cycle=[]
        self.diff_paths.clear()
        self.heat_marks.clear()
        self.heat_cells.clear()
        self.notes.clear()
        self.rules_by_net.clear()
        sample=header.get('rules') or {}
        if sample.get('sample_net') and sample.get('sample'): self.rules_by_net[sample['sample_net']]=sample['sample']
        self.cancel_tool()
        layers = header.get('layers', ())
        if self.active_layer not in {layer['id'] for layer in layers}:
            self.active_layer = next((layer['id'] for layer in layers if layer.get('copper_index') == 0), '')
        super().set_mirror(header,features,visible_layers)

    def _add_feature(self,feature):
        first=len(self._features)
        super()._add_feature(feature)
        self.graphics[feature['id']]=self._features[first:]

    def fit_board(self):
        super().fit_board()
        self.apply_side()
        if self.loaded:
            self._fit_position = self._position()

    def _position(self):
        return (abs(self.transform().m11()), self.horizontalScrollBar().value(), self.verticalScrollBar().value())

    def fitted(self):
        return self.loaded and self._fit_position == self._position()

    def resizeEvent(self, event):
        # Track the available area only while the user has kept the full-board view.
        follow = self.fitted()
        super().resizeEvent(event)
        if follow:
            self.fit_board()

    def focus_viewport(self, values):
        super().focus_viewport(values)
        self.apply_side()

    def apply_side(self):
        if (self.transform().m11()<0)!=self._view_bottom:
            self.scale(-1,1)
            self._changed()

    def set_layers(self,values):
        super().set_layers(values)
        self.layer_style()

    def layer_style(self):
        for layer,group in self._groups.items():
            group.setOpacity(.13 if self.solo and layer.startswith('copper:') and layer!=self.active_layer else 1.)
        for (_,kind),group in self._pour_groups.items():
            if kind=='poured':
                group.setOpacity(self.fill_opacity)
        self.viewport().update()

    def cancel_tool(self):
        self.rect_start=None
        self.rubber.hide()
        self.preview_shape=None
        self.preview_text=''
        self.stroke=[]
        self.edit_drag=None
        self._snap_label=''
        self.viewport().update()

    def set_editing_mode(self,mode):
        self.cancel_tool()
        super().set_editing_mode(mode)

    def hits(self,pos):
        ids=[]
        for item in self.items(pos):
            data=item.data(0)
            uid=data.get('id') if isinstance(data,dict) else None
            if uid and uid not in ids:
                ids.append(uid)
        priorities={'pad':0,'via':1,'track':2,'component':3}
        return sorted(ids,key=lambda uid:(self.active_layer not in self.raw[uid]['layers'],
                                          priorities.get(self.raw[uid]['kind'],4)))

    def select_feature(self,uid,*,focus=False,extend=False):
        f=self.raw.get(uid)
        if not extend:
            self.selected_ids.clear()
        if f:
            if extend and uid in self.selected_ids:
                self.selected_ids.remove(uid)
            else:
                self.selected_ids.add(uid)
            item=next(iter(self.graphics.get(uid,())),None)
            self._selected=dict(item.data(0)) if item is not None else {k:f.get(k) for k in ('id','ref','net','kind','number')}
            if focus:
                self.zoom_selection()
        else:
            self._selected={}
        self.picked.emit(self._selected)
        self.selection_count.emit(len(self.selected_ids))
        self._changed()
        self.viewport().update()

    def zoom_selection(self):
        box=QRectF()
        for uid in self.selected_ids:
            for item in self.graphics.get(uid,()):
                box=box.united(item.sceneBoundingRect())
        if not box.isNull():
            margin=max(.65,max(box.width(),box.height())*.12)
            self.fitInView(box.adjusted(-margin,-margin,margin,margin),Qt.AspectRatioMode.KeepAspectRatio)
            self.apply_side()
            self._changed()

    def snapped(self,pos,net='',exclude=None):
        scene=self.mapToScene(pos)
        xy=(scene.x(),-scene.y())
        self._snap_label=''
        if not self.snap:
            return xy
        box=QRect(pos.x()-10,pos.y()-10,21,21)
        choices=[]
        for item in self.items(box):
            meta=item.data(0)
            if not isinstance(meta,dict):
                continue
            f=self.raw.get(meta.get('id'))
            if not f or f['id']==exclude or self.active_layer and self.active_layer not in f['layers'] or net and f['net']!=net:
                continue
            targets=[f['anchor_mm']] if f['kind'] in ('pad','via') and f.get('anchor_mm') else vertices(f)
            for target in targets:
                delta=dist(target,xy)*abs(self.transform().m11())
                if delta<=12:
                    choices.append((delta,tuple(target),f['kind']))
        if choices:
            _,target,kind=min(choices)
            self._snap_label={'pad':'焊盘中心','via':'过孔中心','track':'走线端点'}.get(kind,'对象')
            return target
        grid=self.grid_mm
        if grid>0:
            self._snap_label='网格'
            return tuple(round(round(v/grid)*grid,6) for v in xy)
        return xy

    def mousePressEvent(self,event):
        pos=event.position().toPoint()
        if not self.loaded or event.button()!=Qt.MouseButton.LeftButton or self._measuring or self._editing_mode in ('move','via','guide'):
            return super().mousePressEvent(event)
        mode=self._editing_mode
        if mode=='box':
            self.rect_start=pos
            self.rubber.setGeometry(QRect(pos,pos))
            self.rubber.show()
        elif mode=='draw':
            if self.net and self.active_layer:
                xy=self.snapped(pos,self.net)
                if not self.stroke or self.stroke[-1]!=xy:
                    self.stroke.append(xy)
            else:
                self.measurement_changed.emit('先选择目标网络和铜层')
        else:
            self.cycle=self.hits(pos)
            self.cycle_index=0
            if mode in ('vertex','translate'):
                ids=[i for i in self.cycle if self.raw[i]['kind'] in ('track','via') and not self.raw[i].get('locked')]
                if ids:
                    uid=ids[0]
                    self.select_feature(uid)
                    f=self.raw[uid]
                    xy=self.mapToScene(pos)
                    start=(xy.x(),-xy.y())
                    points=vertices(f)
                    if mode=='vertex' and points:
                        i=min(range(len(points)),key=lambda j:dist(start,points[j]))
                        self.edit_drag={'action':'vertex','feature_id':uid,'vertex':i,'from_mm':points[i]}
                    elif mode=='translate' or f['kind']=='via':
                        self.edit_drag={'action':'move','feature_id':uid,'from_mm':start}
            else:
                self.select_feature(self.cycle[0] if self.cycle else None,extend=bool(event.modifiers()&Qt.KeyboardModifier.ControlModifier))
        self.viewport().update()
        event.accept()

    @staticmethod
    def _copper(shape):
        path=paint_path(shape)
        width=shape.get('width_mm') or 0.
        if width:
            stroke=QPainterPathStroker()
            stroke.setWidth(width)
            stroke.setCapStyle(Qt.PenCapStyle.RoundCap)
            stroke.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            return stroke.createStroke(path).united(path) if shape.get('filled') else stroke.createStroke(path)
        return path

    def preview_drag(self):
        from copy import deepcopy
        from .board_lab.constraints import pair_key
        req=self.edit_drag or {}
        f=self.raw.get(req.get('feature_id'),{})
        net=f.get('net') or self.net
        layer=self.active_layer if self.active_layer in f.get('layers',()) else next(iter(f.get('layers',())),self.active_layer)
        rule=(self.rules_by_net.get(net) or {}).get('layers',{}).get(layer,{})
        target=self.cursor_mm
        if req:
            original=f['geometry'][0]
            if req['action']=='vertex':
                shape=deepcopy(original)
                path=shape['contours'][0]
                i=req['vertex']
                if i==0: path['start']=target
                else:
                    path['segments']=list(path['segments'])
                    path['segments'][i-1]=[*target,*path['segments'][i-1][2:]]
                ghost=self._copper(shape)
            else:
                anchor=f['anchor_mm'] if f['kind']=='via' and self._snap_label else req['from_mm']
                ghost=self._copper(original).translated(target[0]-anchor[0],anchor[1]-target[1])
        elif self.stroke:
            ghost=self._copper(dict(contours=[dict(start=self.stroke[-1],segments=[target],closed=False)],
                                    width_mm=(rule.get('track_width') or {}).get('preferred_mm',0)))
        else: return
        self.preview_shape=ghost
        self.preview_contact=False
        limits=rule.get('clearances_mm') or {}
        gaps=[v for v in limits.values() if isinstance(v,(int,float)) and v>0]
        halo=max(gaps,default=0.)
        probes={}
        seen=set()
        for item in self.scene().items(ghost.boundingRect().adjusted(-halo,-halo,halo,halo)):
            meta=item.data(0)
            obj=self.raw.get(meta.get('id')) if isinstance(meta,dict) else None
            if not obj or obj['id'] in seen or obj['net']==net or layer not in obj['layers']: continue
            seen.add(obj['id'])
            key=pair_key(f.get('kind','track'),obj['kind'])
            if not key: continue
            gap=limits.get(key) or 0.
            if gap not in probes:
                probe=ghost
                if gap:
                    stroke=QPainterPathStroker()
                    stroke.setWidth(2*gap)
                    probe=ghost.united(stroke.createStroke(ghost))
                probes[gap]=probe
            if any(probes[gap].intersects(self._copper(g)) for g in obj['geometry']):
                self.preview_contact=True
                self.preview_text=f"{net} · 邻近 {obj['net'] or obj['kind']} · 净空预警"
                return
        self.preview_text=f"{net} · "+('当前网规则预检' if gaps else '规则待复核')

    def mouseMoveEvent(self,event):
        pos=event.position().toPoint()
        if self.rect_start is not None:
            self.rubber.setGeometry(QRect(self.rect_start,pos).normalized())
        elif self.loaded and self._pan is None and self._drag is None:
            scene=self.mapToScene(pos)
            self.cursor_mm=(scene.x(),-scene.y())
            if self.edit_drag or self.stroke or self._editing_mode=='draw':
                f=self.raw.get((self.edit_drag or {}).get('feature_id'),{})
                self.cursor_mm=self.snapped(pos,f.get('net') or self.net,f.get('id'))
                if perf_counter()-self.last_preview>=.045:
                    self.last_preview=perf_counter()
                    self.preview_drag()
            self.coordinates.emit(*self.cursor_mm)
            if not self.edit_drag:
                hits=self.hits(pos)
                self.hover_id=hits[0] if hits else None
            self.viewport().update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self,event):
        pos=event.position().toPoint()
        if event.button()==Qt.MouseButton.LeftButton and self.rect_start is not None:
            rect=QRect(self.rect_start,pos).normalized()
            self.rect_start=None
            self.rubber.hide()
            if not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                self.selected_ids.clear()
            for item in self.items(rect):
                d=item.data(0)
                if isinstance(d,dict) and d.get('id'):
                    self.selected_ids.add(d['id'])
            self.selection_count.emit(len(self.selected_ids))
            self.viewport().update()
            event.accept()
        elif event.button()==Qt.MouseButton.LeftButton and self.edit_drag:
            req,self.edit_drag=self.edit_drag,None
            self.preview_shape=None
            self.preview_text=''
            f=self.raw[req['feature_id']]
            at=self.snapped(pos,f['net'],f['id'])
            origin=req['from_mm']
            if f['kind']=='via':
                if not self._snap_label:
                    at=tuple(f['anchor_mm'][j]+at[j]-origin[j] for j in range(2))
                origin=f['anchor_mm']
            if dist(origin,at)>1e-6:
                self.edit_requested.emit(dict(req,at_mm=at))
            self.viewport().update()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def finish_trace(self):
        if len(self.stroke)>=2:
            self.edit_requested.emit(dict(action='draw',points_mm=list(self.stroke),net=self.net,layer=self.active_layer))
            self.stroke.clear()
            self.preview_shape=None
            self.preview_text=''
            self.viewport().update()

    def mouseDoubleClickEvent(self,event):
        if self._editing_mode=='draw' and event.button()==Qt.MouseButton.LeftButton:
            self.finish_trace()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def event(self,event):
        from PySide6.QtCore import QEvent
        if event.type()==QEvent.Type.KeyPress and event.key()==Qt.Key.Key_Tab and len(getattr(self,'cycle',()))>1 and event.modifiers()==Qt.KeyboardModifier.NoModifier:
            self.cycle_index=(self.cycle_index+1)%len(self.cycle)
            self.select_feature(self.cycle[self.cycle_index])
            return True
        return super().event(event)

    def keyPressEvent(self,event):
        if event.key()==Qt.Key.Key_F:
            self.zoom_selection()
        elif event.key()==Qt.Key.Key_Backspace and self.stroke:
            self.stroke.pop()
            self.viewport().update()
        elif event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter) and self._editing_mode=='draw':
            self.finish_trace()
        elif event.key()==Qt.Key.Key_Escape and (self.stroke or self.edit_drag or self.rect_start is not None):
            self.cancel_tool()
        else:
            return super().keyPressEvent(event)
        event.accept()

    def set_differences(self,rows):
        self.diff_paths=[]
        for row in rows:
            for side,style in (('before','removed'),('after','added')):
                f=row.get(side)
                if f:
                    self.diff_paths.extend((style, f['layers'], paint_path(s),
                                            s.get('width_mm', 0) if f['kind']=='track' and style=='added' else 0)
                                           for s in f['geometry'])
        self.viewport().update()

    def drawForeground(self,painter,rect):
        super().drawForeground(painter,rect)
        if not self.loaded:
            return
        painter.save()
        for (x0,y0,x1,y1),value in self.heat_cells:
            area=QRectF(x0,-y1,x1-x0,y1-y0)
            if area.intersects(rect):
                shade=QColor('#df765b' if value>=50 else '#e4bd68' if value>=25 else '#69c7b3')
                shade.setAlpha(38+int(min(100,value)*.9))
                painter.fillRect(area,shade)
        for style,layers,path,width in self.diff_paths:
            if set(layers)&self._layers and path.boundingRect().adjusted(-.1,-.1,.1,.1).intersects(rect):
                painter.setPen(_pen('#fff4aa' if style=='added' else '#f594d7',width,
                                    Qt.PenStyle.SolidLine if style=='added' else Qt.PenStyle.DashLine))
                painter.drawPath(path)
        for uid in (self.selected_ids | ({self.hover_id} if self.hover_id else set())):
            painter.setPen(_pen('#fff3ac' if uid in self.selected_ids else '#f0f6f7'))
            for item in self.graphics.get(uid,()):
                if item.isVisible():
                    painter.drawPath(item.path())
        pixel=1/max(abs(self.transform().m11()),.001)
        for note in self.notes:
            point=_point(note['at_mm'])
            if note['layer'] in self._layers and rect.contains(point):
                painter.setPen(_pen('#e4b3ff'))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(QRectF(point.x()-4*pixel,point.y()-4*pixel,8*pixel,8*pixel))
        for at,color in self.heat_marks:
            p=_point(at)
            if rect.contains(p):
                painter.setBrush(QColor(color))
                painter.setPen(_pen(color))
                painter.drawEllipse(p,4*pixel,4*pixel)
        if self.preview_shape is not None:
            shade=QColor('#ff766b' if self.preview_contact else '#b3e8c8')
            painter.setPen(_pen(shade))
            shade.setAlpha(110)
            painter.setBrush(shade)
            painter.drawPath(self.preview_shape)
            painter.setBrush(Qt.BrushStyle.NoBrush)
        points=self.stroke if self.stroke else [self.edit_drag['from_mm']] if self.edit_drag else []
        if points and self.cursor_mm:
            painter.setPen(_pen('#fff1a1',0,Qt.PenStyle.DashLine))
            for a,b in zip(points,[*points[1:],self.cursor_mm]):
                painter.drawLine(_point(a),_point(b))
            p=_point(self.cursor_mm)
            painter.drawEllipse(p,5*pixel,5*pixel)
        painter.restore()

    def thumbnail(self,max_width):
        # Selection, hover and analysis overlays can change without a viewport transform.
        self._thumb=None
        return super().thumbnail(max_width)

    def paintEvent(self,event):
        start=perf_counter()
        super().paintEvent(event)
        if hasattr(self,'frames'):
            self.frames.append((perf_counter()-start)*1000)

    def ui_state(self):
        return {**super().ui_state(),'selected_ids':sorted(self.selected_ids),'active_layer':self.active_layer,
                'bottom_view':self._view_bottom,'editing_tool':self._editing_mode or 'select'}
