"""Apply component transforms to a candidate without changing its source mirror."""
from dataclasses import replace
from math import isfinite

from .geometry import rotate
from .ir import Contour


def finite_number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f'{label} 需要有限数值')
    return float(value)


def _component_rows(board, ids):
    if (not isinstance(ids, (list, tuple)) or not ids or len(ids) > 250
            or not all(isinstance(uid,str) and uid for uid in ids) or len(set(ids)) != len(ids)):
        raise ValueError('请选择不同的器件')
    components = {f.id: f for f in board.features if f.kind == 'component'}
    if not all(uid in components and components[uid].anchor_mm for uid in ids):
        raise ValueError('候选中的器件已变化或缺少位置')
    return [components[uid] for uid in ids]


def _flipped_layers(board):
    copper = [layer.id for layer in sorted((layer for layer in board.layers if layer.copper_index is not None),
                                         key=lambda layer: layer.copper_index)]
    result = dict(zip(copper, reversed(copper), strict=True))
    for top in ('silk-top', 'mask-top', 'paste-top', 'assembly-top'):
        bottom = top.replace('-top', '-bottom')
        result.update({top: bottom, bottom: top})
    return result


def _transform(feature, owner, at, angle, flip, layers):
    origin = owner.anchor_mm
    rotation = owner.rotation_deg

    def point(value):
        x, y = rotate((value[0] - origin[0], value[1] - origin[1]), -rotation)
        x, y = rotate((x, -y if flip else y), angle)
        return x + at[0], y + at[1]

    def direction(value):
        relative = value - rotation
        return (angle + (-relative if flip else relative)) % 360

    def segment(values):
        if len(values) == 6:
            return (*point(values[:2]), *point(values[2:4]), *point(values[4:]))
        if len(values) == 3:
            return (*point(values[:2]), -values[2] if flip else values[2])
        return point(values)

    def geometry(value):
        oval = value.oval
        if oval:
            oval = replace(oval, center=point(oval.center), rotation_deg=direction(oval.rotation_deg))
        paths = tuple(Contour(point(p.start), tuple(map(segment, p.segments)), p.closed) for p in value.contours)
        return replace(value, oval=oval, contours=paths)

    return replace(feature, geometry=tuple(map(geometry, feature.geometry)),
                   anchor_mm=point(feature.anchor_mm) if feature.anchor_mm else None,
                   rotation_deg=direction(feature.rotation_deg),
                   layers=tuple(sorted(layers.get(layer, layer) for layer in feature.layers)) if flip else feature.layers,
                   hole=geometry(feature.hole) if feature.hole else None)


def place(board, ids, action='move', *, dx_mm=0, dy_mm=0, rotation_deg=0, grid_mm=0,
          alignment='center_x', locked=True, protected_locks=(), key_positions_mm=None):
    """Return an immutable candidate and its before/after component delta."""
    rows = _component_rows(board, ids)
    if action not in ('key_layout', 'rule_place') and key_positions_mm is not None:
        raise ValueError('键位坐标只适用于键盘布局')
    if action == 'lock':
        if type(locked) is not bool:
            raise ValueError('锁定值需要为布尔值')
        if not locked and set(ids).intersection(protected_locks):
            raise ValueError('源镜像中的锁定件受保护')
        changes = {r.id: replace(r, locked=locked) for r in rows if r.locked != locked}
        updated = replace(board, features=tuple(changes.get(f.id, f) for f in board.features))
        return updated, [{'id': r.id, 'ref': r.ref, 'locked_before': r.locked, 'locked_after': locked}
                         for r in rows if r.id in changes]
    if action not in ('move', 'flip', 'align', 'distribute', 'key_layout', 'rule_place'):
        raise ValueError('未知布局操作')
    if any(f.locked and (f.id in ids or f.owner_id in ids) for f in board.features):
        raise ValueError('选中器件或所属图元已锁定')
    dx, dy = finite_number(dx_mm, 'X 位移'), finite_number(dy_mm, 'Y 位移')
    turn, grid = finite_number(rotation_deg, '旋转角度'), finite_number(grid_mm, '网格尺寸')
    if not 0 <= grid <= 5:
        raise ValueError('网格尺寸须在 0 到 5 mm 内')
    targets = {f.id: (f.anchor_mm[0] + dx, f.anchor_mm[1] + dy) for f in rows}
    if action in ('key_layout', 'rule_place'):
        if (not isinstance(key_positions_mm, dict) or set(key_positions_mm) != set(ids)
                or any((dx, dy, turn, grid))):
            raise ValueError('器件与目标坐标必须一一对应，不可叠加移动或旋转')
        for uid, xy in key_positions_mm.items():
            if (not isinstance(xy, (list, tuple)) or len(xy) != 2 or
                    any(type(v) not in (int, float) or not -200000 <= v <= 200000 for v in xy)):
                raise ValueError('器件需要有效的毫米坐标')
            targets[uid] = tuple(xy)
        if len(set(targets.values())) != len(ids):
            raise ValueError('器件中心不能重叠')
    if action in ('align', 'distribute'):
        if alignment not in ('min_x', 'center_x', 'max_x', 'min_y', 'center_y', 'max_y'):
            raise ValueError('未知对齐方式')
        if len(rows) < (3 if action == 'distribute' else 2):
            raise ValueError('请选择足够的器件')
        axis = int(alignment.endswith('_y'))
        ordered = sorted(rows, key=lambda f: (f.anchor_mm[axis], f.id))
        lo, hi = (f.anchor_mm[axis] for f in (ordered[0], ordered[-1]))
        aligned = {'min': lo, 'center': (lo + hi) / 2, 'max': hi}[alignment.split('_')[0]]
        for i, row in enumerate(ordered):
            target = list(row.anchor_mm)
            target[axis] = lo + (hi - lo) * i / (len(rows) - 1) if action == 'distribute' else aligned
            targets[row.id] = tuple(target)
    flips = _flipped_layers(board) if action == 'flip' else {}
    edits, delta = {}, []
    for row in rows:
        at = targets[row.id]
        if grid and row.anchor_mm != at:
            at = tuple(round(v / grid) * grid for v in at)
        angle = (row.rotation_deg + turn) % 360
        if not all(isfinite(v) for v in at):
            raise ValueError('布局位置无效')
        if row.anchor_mm == at and angle == row.rotation_deg % 360 and not flips:
            continue
        edits[row.id] = row, at, angle
        delta.append({'id': row.id, 'ref': row.ref, 'from_mm': row.anchor_mm, 'to_mm': at,
                      'angle_before': row.rotation_deg, 'angle_after': angle,
                      'flipped': bool(flips)})
    if not edits:
        return board, []
    features = []
    for f in board.features:
        edit = edits.get(f.id) or edits.get(f.owner_id)
        features.append(_transform(f, *edit, bool(flips), flips) if edit else f)
    return replace(board, features=tuple(features)), delta
