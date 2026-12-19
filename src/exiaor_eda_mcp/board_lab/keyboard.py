"""Mechanical keyboard review on a frozen Board IR, in mm, top side only."""
from collections import defaultdict
from hashlib import sha256
import json
import re
from types import SimpleNamespace

from shapely import STRtree
from shapely.affinity import rotate, translate
from shapely.geometry import Polygon
from shapely.ops import unary_union

from .constraints import forbids
from .spatial import BoardGeometry


def xy(value, limit=200000):
    if (not isinstance(value, (list, tuple)) or len(value) != 2 or
            any(type(v) not in (int, float) or not -limit <= v <= limit for v in value)):
        raise ValueError('需要有效的毫米坐标')
    return tuple(value)


def projection(model):
    if (not isinstance(model, dict) or not isinstance(model.get('hull'), (list, tuple))
            or not 3 <= len(model['hull']) <= 4096
            or not isinstance(model.get('digest'), str) or not re.fullmatch('[a-f0-9]{64}', model['digest'])):
        raise ValueError('缺少模型投影或指纹')
    a, b = xy(model.get('z'), 1000)
    shape = Polygon([xy(p, 1000) for p in model['hull']])
    if a >= b or not shape.is_valid or shape.area <= 0:
        raise ValueError('无效的模型高度或投影')
    return shape.convex_hull


def fingerprint(data):
    return sha256(json.dumps(data, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()).hexdigest()


class KeyBoard:
    """Build physical envelopes once. Re-check proposed positions against the same source."""
    def __init__(self, features, layers):
        rows = tuple(f for f in features if f.kind in {
            'component', 'pad', 'outline', 'npth', 'keepout', 'protected'})
        top = next((layer.id for layer in layers if layer.copper_index == 0), None)
        # No copper index is needed for the mechanical view.
        geo = BoardGeometry(SimpleNamespace(features=rows, layers=(), copper_pours=()))
        self.outline = geo.outline
        if self.outline.is_empty or not self.outline.is_valid:
            raise ValueError('需要已闭合的 PCB 板框，无法从矩形边界推断可放置区域')
        self.parts = {f.id: f for f in rows if f.kind == 'component' and top in f.layers}
        self.locked = {f.owner_id or f.id for f in features if f.locked}
        self.pads = defaultdict(list)
        self.pin_shapes = defaultdict(dict)
        self.obstacles = {}
        self.bodies = {}
        self.models = {}
        self.saved_pins = set()
        self.gap = .5
        for f in rows:
            shape = geo.regions.get(f.id)
            if f.kind == 'component' and f.id in self.parts and shape is not None:
                self.bodies[f.id] = shape
            elif f.kind == 'pad' and top in f.layers and shape is not None:
                drill = geo.holes.get(f.id)
                if drill is not None and f.plated is False and not f.owner_id:
                    self.obstacles[f.id] = ('安装孔', drill)
                elif f.owner_id in self.parts:
                    self.pads[f.owner_id].append(shape.union(drill) if drill is not None else shape)
                    self.pin_shapes[f.owner_id][f.number] = shape
                else:
                    self.obstacles[f.id] = ('焊盘', shape.union(drill) if drill is not None else shape)
            elif f.kind == 'npth' and shape is not None:
                self.obstacles[f.id] = ('安装孔', shape)
            elif f.kind in ('keepout', 'protected') and shape is not None and forbids(f, 'component', native=True):
                self.obstacles[f.id] = ('禁放区', shape)
        self.switches = [u for u, f in self.parts.items() if f.anchor_mm and self.pads[u]]
        self.switches.sort(key=lambda u: [int(t) if t.isdigit() else t.casefold()
                                         for t in re.split(r'([0-9]+)', self.name(u))])
        if not self.switches:
            raise ValueError('设计没有可核对原点与焊盘的顶层器件')
        self._rebuild()

    def name(self, uid):
        return self.parts[uid].ref or uid

    def attach(self, models):
        if not isinstance(models, dict) or not set(models) <= set(self.switches) or len(models) > 250:
            raise ValueError('模型必须对应当前板上的器件与焊盘')
        bodies = {}
        for uid, model in models.items():
            part = self.parts[uid]
            body = translate(rotate(projection(model), part.rotation_deg, origin=(0, 0)), *part.anchor_mm)
            if uid in self.bodies and not self.bodies[uid].intersects(body):
                raise ValueError(f'{self.name(uid)} 模型与封装不相交，请核对原点')
            bodies[uid] = body
        self.models.update(models)
        self.bodies.update(bodies)
        self._rebuild()

    def _rebuild(self):
        self.envelopes = {u: unary_union([self.bodies.get(u), *self.pads[u]]) for u in self.parts}
        self.envelopes.update({u: shape for u, (_, shape) in self.obstacles.items()})
        self.ids = list(self.envelopes)
        self.index = STRtree(list(self.envelopes.values()))

    def shifted(self, uid, shape, at):
        x, y = self.parts[uid].anchor_mm
        return translate(shape, at[0]-x, at[1]-y)

    def nearby(self, uid, targets, gap, step):
        """Nearest free grid point within a bounded, deterministic neighbourhood."""
        if uid in self.locked or uid not in self.models:
            raise ValueError('请先核对按键模型和锁定状态')
        x, y = targets[uid]
        fixed = [self.shifted(u, shape, targets[u]) if u in targets else shape
                 for u, shape in self.envelopes.items() if u != uid]
        tree = STRtree(fixed)
        outline = self.outline.buffer(-max(0, gap-1e-8))
        n = max(1, min(32, int(12/step)))
        offsets = sorted((i*i+j*j, i, j) for i in range(-n,n+1) for j in range(-n,n+1)
                         if 0 < i*i+j*j <= n*n)
        for _, dx, dy in offsets:
            at = (round(x+dx*step,6), round(y+dy*step,6))
            shape = self.shifted(uid, self.envelopes[uid], at)
            if not outline.covers(shape):
                continue
            if not len(tree.query(shape, predicate='dwithin', distance=max(0, gap-1e-8))):
                if uid not in self.check({**targets,uid:at}, gap):
                    return at
        raise ValueError(f'半径 {n*step:g} mm 内未找到可行网格点，请调整吸附间距或手动移位')

    def check(self, targets, gap, *, edge=None, require_models=True):
        margin = gap if edge is None else edge
        if type(gap) not in (int, float) or not 0 <= gap <= 20:
            raise ValueError('机械间隙须在 0 到 20 mm')
        if not isinstance(targets, dict) or not targets or len(targets) > 250 or not set(targets) <= set(self.switches):
            raise ValueError('请选择本板上 1 至 250 个有焊盘的顶层器件')
        moved = {u: self.shifted(u, self.envelopes[u], xy(pos)) for u, pos in targets.items()}
        errors = defaultdict(list)
        tree = STRtree(list(moved.values()))
        keys = list(moved)
        for i, (uid, shape) in enumerate(moved.items()):
            if require_models and uid not in self.models:
                errors[uid].append('未核对 3D 模型')
            if tuple(targets[uid]) != self.parts[uid].anchor_mm and uid in self.locked:
                errors[uid].append('器件或子图元已锁定')
            if not self.outline.covers(shape) or self.outline.boundary.distance(shape)+1e-8 < margin:
                errors[uid].append('板边或开槽间隙不足')
            for idx in self.index.query(shape, predicate='dwithin', distance=gap):
                other = self.ids[idx]
                if other in targets:
                    continue
                fixed = self.envelopes[other]
                if shape.intersects(fixed) or fixed.distance(shape)+1e-8 < gap:
                    errors[uid].append(self.name(other) if other in self.parts else self.obstacles[other][0])
            for j in tree.query(shape, predicate='dwithin', distance=gap):
                if j <= i:
                    continue
                other = keys[j]
                if shape.intersects(moved[other]) or shape.distance(moved[other])+1e-8 < gap:
                    errors[uid].append(self.name(other))
                    errors[other].append(self.name(uid))
        return dict(errors)


def validate_placement(board, targets, mechanical):
    if not isinstance(mechanical, dict):
        raise ValueError('键盘布局需要模型证据和机械间隙')
    keys = KeyBoard(board.features, board.layers)
    keys.attach(mechanical.get('models'))
    errors = keys.check(targets, mechanical.get('gap_mm'))
    if errors:
        uid = next(iter(errors))
        raise ValueError(f'{keys.name(uid)} 无法放置 · {errors[uid][0]}')
    return {'gap_mm': mechanical['gap_mm'], 'models': {u: m['digest'] for u, m in keys.models.items()},
            'method': 'top_xy_hull_pads', 'unverified_components': sorted(set(keys.parts)-set(keys.models))}
