"""Strict preflight for a rectangular outline and explicitly scoped translations."""
from math import hypot
from . import pcb_geometry as g

MM = g.MM_PER_MIL
EPS = .00011  # mil, one native coordinate rounding step
ALLOWED = frozenset("""
    DOCHEAD CANVAS LAYER LAYER_PHYS ACTIVE_LAYER NET RULE_TEMPLATE RULE RULE_SELECTOR
    PRIMITIVE SILK_OPTS D3_ATTRIBUTE PREFERENCE PANELIZE POLY FILL COMPONENT ATTR PAD_NET
""".split())


def rect(path):
    if not isinstance(path, list) or len(path) != 7 or path[0] != 'R':
        raise ValueError('Expected a single native R rectangle')
    x, y, w, h, radius, angle = map(g.number, path[1:])
    if min(w, h) <= 0 or radius or angle:
        raise ValueError('Expected positive, square-cornered, axis-aligned rectangle')
    return x, y, w, h


def inventory(scene):
    if scene.get('warnings'):
        raise ValueError('Resolve PCB source warnings first')
    rows = {}
    for row in scene['records']:
        key = row['type'], row['id']
        if key in rows or key[0] not in ALLOWED or not isinstance(row.get('properties'), dict):
            raise ValueError(f'Unexpected, routed or duplicate PCB object: {key[0]}')
        props = row['properties']
        if key[0] == 'DOCHEAD':
            # Each native source read regenerates all three export fields.
            props = {k: v for k, v in props.items() if k not in ('updateTime', 'version', 'client')}
        rows[key] = props
    return rows


def obstacles(rows):
    for (kind, uid), v in rows.items():
        if kind != 'FILL':
            continue
        if (v.get('layerId') != 12 or v.get('fillStyle') != 'SOLID' or v.get('netName')
                or v.get('networkList') or v.get('preNet') or v.get('isBridgingCopper')
                or v.get('refs') or len(v['path']) != 1 or g.number(v['width']) < 0):
            raise ValueError('Unsupported PCB fill')
        x, y, w, h = rect(v['path'][0])
        d = v['width']/2
        yield uid, dict(minX=(x-d)*MM, maxX=(x+w+d)*MM, minY=(y-h-d)*MM, maxY=(y+d)*MM)


def edge_clearance(c, box, board):
    # Only a fixed body crossing the unchanged left edge. No exception for
    # pads, drill holes, other edges, inner vias or unknown pad geometries.
    left, bottom = board['x_mm'], board['y_mm']
    right, top = left+board['width_mm'], bottom+board['height_mm']
    pads = c['pad_geometry']
    if not (box['minX'] < left < c['X']*MM and box['maxX'] <= right-.25
            and box['minY'] >= bottom+.25 and box['maxY'] <= top-.25 and pads
            and not c.get('internal_vias') and len(c['Pads']) == len(pads)
            and {c['PrimitiveId']+p['primitiveId'] for p in c['Pads']} == {p['PrimitiveId'] for p in pads}):
        raise ValueError('Edge exception requires a fixed left overhang with known pads')
    for pad in pads:
        shape, a, b = pad['Pad']
        if shape != 'ELLIPSE' or min(g.number(a), g.number(b)) <= 0 or pad.get('SpecialPad'):
            raise ValueError('Unsupported edge pad geometry')
        radius = max(a, b)/2
        if pad.get('Hole'):
            kind, width = pad['Hole']
            if kind != 'ROUND' or g.number(width) <= 0:
                raise ValueError('Unsupported edge drill')
            radius = max(radius, width/2+hypot(g.number(pad['HoleOffsetX']), g.number(pad['HoleOffsetY'])))
        x, y = g.number(pad['X'])*MM, g.number(pad['Y'])*MM
        if min(x-left, right-x, y-bottom, top-y) < radius*MM+.25:
            raise ValueError('Fixed edge pad or drill violates board margin')
    return round(left-box['minX'], 6)


def devices(scene):
    result = {c['Designator']: c for c in scene['devices']}
    if (not result or not all(result) or len(result) != len(scene['devices'])
            or len({c['PrimitiveId'] for c in result.values()}) != len(result)):
        raise ValueError('PCB references and IDs must be unique')
    return result


def confirmed_refs(value):
    if (not isinstance(value, list) or not value
            or not all(isinstance(ref, str) and ref.strip() for ref in value)
            or len(set(value)) != len(value)):
        raise ValueError('on_board_refs requires an explicit nonempty list of unique references')
    return sorted(value)


def _ordered_translations(changes, parts, boxes, board):
    """Vacate each destination before moving into it. Never infer staging positions."""
    pending = {m['ref']: m for m in changes}
    initial = {r: {k: v*MM for k, v in parts[r]['bbox'].items()} for r in pending}
    blockers = {
        r: {other for other, box in initial.items() if r != other and any(
            issue['rule'] == 'footprint_envelope_spacing'
            for issue in g.placement_issues({r: boxes[r], other: box}, board))}
        for r in pending}
    ordered = []
    while pending:
        ready = [r for r in pending if not blockers[r].intersection(pending)]
        if not ready:
            return changes, [dict(rule='occupied_translation_cycle', refs=sorted(pending))]
        ordered.extend(pending.pop(r) for r in ready)
    return ordered, []


def evaluate(scene, spec, *, verified_outline=None):
    rows = inventory(scene)
    outline = rows.get(('POLY', spec['outline_id']))
    normalized = (verified_outline and verified_outline == spec['outline_id']
                  and outline and outline.get('polyType') == 'NORMAL')
    if (not outline or sum(k[0] == 'POLY' for k in rows) != 1
            or (outline.get('polyType') != 'BOARD_OUTLINE' and not normalized) or outline.get('layerId') != 11
            or outline.get('locked') is not False or outline.get('groupId') != 0
            or outline.get('netName') or g.number(outline['width']) <= 0):
        raise ValueError('Expected one unlocked standalone board outline')
    x, top, w, h = rect(outline['path'])
    board = g.rectangle(**spec['board'])
    height = round(g.mil(board['height_mm']), 4)
    if (abs(g.mil(board['x_mm'])-x) > EPS or abs(g.mil(board['width_mm'])-w) > EPS
            or abs(g.mil(board['y_mm']+board['height_mm'])-top) > EPS or height < h-EPS):
        raise ValueError('Keep left, right and top edges fixed. Only downward extension is supported')
    resize = height > h+EPS
    if normalized and resize:
        raise ValueError('A verified outline receipt only authorizes planning the remaining placement')
    target = ['R', x, top, w, height if resize else h, 0, 0]
    board = g.rectangle(w*MM, target[4]*MM, x*MM, (top-target[4])*MM)
    parts = devices(scene)
    if {uid for kind, uid in rows if kind == 'COMPONENT'} != {c['PrimitiveId'] for c in parts.values()}:
        raise ValueError('Incomplete PCB component inventory')
    fixed, edge = set(spec['fixed_refs']), set(spec['edge_refs'])
    moves = {v['ref']: v for v in spec['placements']}
    if (not fixed or not moves or fixed & moves.keys() or not edge <= fixed
            or fixed | moves.keys() != set(parts) or len(moves) != len(spec['placements'])
            or len(fixed) != len(spec['fixed_refs']) or len(edge) != len(spec['edge_refs'])):
        raise ValueError('Explicitly partition all parts into unique fixed and moving references')
    approved = []
    if 'on_board_refs' in spec:
        approved = confirmed_refs(spec['on_board_refs'])
        if resize or not verified_outline or verified_outline != spec['outline_id']:
            raise ValueError('On-board translations require a verified fixed outline')
    inside = sorted(r for r in moves if x <= parts[r]['X'] <= x+w and top-h <= parts[r]['Y'] <= top)
    if inside != approved:
        raise ValueError('Explicit on_board_refs must match the on-board targets exactly: '+', '.join(inside))
    changes, boxes, overhangs = [], {}, {}
    for ref, c in parts.items():
        src = rows['COMPONENT', c['PrimitiveId']]
        if (not c.get('pad_geometry') or src['layerId'] != c['Layer'] or src['locked'] != c['PrimitiveLock']
                or src['angle'] % 360 != c['Rotation'] % 360
                or any(abs(g.number(c[k])-g.number(src[k.lower()])) > EPS for k in 'XY')
                or any(g.number(c['bbox']['min'+k]) >= g.number(c['bbox']['max'+k]) for k in 'XY')):
            raise ValueError(f'Check measured pose and include_pads snapshot for {ref}')
        if ref in fixed:
            boxes[ref] = {k: v*MM for k, v in c['bbox'].items()}
            if ref in edge:
                overhangs[ref] = edge_clearance(c, boxes[ref], board)
            continue
        item = moves[ref]
        if (src.get('groupId') != 0 or c['PrimitiveLock'] is not False
                or set(item) != {'ref', 'x_mm', 'y_mm'}):
            raise ValueError(f'Only translate ungrouped, unlocked parts without rotation: {ref}')
        pos = {k: round(g.mil(item[k+'_mm']), 4) for k in 'xy'}
        if ref in approved and all(abs(pos[k]-c[k.upper()]) <= EPS for k in 'xy'):
            raise ValueError(f'Keep stationary parts in fixed_refs: {ref}')
        boxes[ref] = g.translated_box(c, c['bbox'], pos['x']*MM, pos['y']*MM)
        changes.append(dict(ref=ref, primitive_id=c['PrimitiveId'], after=pos))
    issues = [v for v in g.placement_issues(boxes, board)
              if not (v['rule'] == 'board_envelope' and v['refs'][0] in edge)]
    fills = dict(obstacles(rows))
    for uid, box in fills.items():
        for ref in moves:
            if any(i['rule'] == 'footprint_envelope_spacing' for i in
                   g.placement_issues({'part': boxes[ref], 'fill': box}, board)):
                issues.append(dict(rule='protected_fill', refs=[ref], fill_id=uid))
    if approved and not issues:
        changes, issues = _ordered_translations(changes, parts, boxes, board)
    return dict(stage='outline' if resize else 'placement', board=board, before=outline['path'],
                after=target, width=outline['width'], changes=changes, issues=issues,
                fixed_refs=sorted(fixed), overhang_mm=overhangs, protected_fills=sorted(fills),
                coverage='Measured envelopes with 0.25 mm margin and gap. No mechanical, silk, routing or DRC certification.')
