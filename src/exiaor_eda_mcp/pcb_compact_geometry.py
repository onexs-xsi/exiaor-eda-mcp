"""Plan component moves before an independent, top-anchored silver rectangle cut."""
from math import sqrt

from . import pcb_geometry as g
from .pcb_partial_geometry import EPS, MM, confirmed_refs, devices, inventory, obstacles, rect

DIMS = ('x_mm', 'y_mm', 'width_mm', 'height_mm')


def board_of(path):
    x, y, w, h = rect(path)
    return dict(zip(DIMS, (x*MM, (y-h)*MM, w*MM, h*MM), strict=True))


def target_path(before, board):
    x, y, w, h = rect(before)
    if not isinstance(board, dict) or set(board) != set(DIMS):
        raise ValueError('Provide the requested board origin, width and height in mm')
    g.rectangle(**board)
    left, bottom, width, height = (round(g.mil(board[k]), 4) for k in DIMS)
    if (abs(bottom+height-y) > EPS or left <= x+EPS or left+width >= x+w-EPS
            or height >= h-EPS or min(width, height) <= EPS
            or abs(width-height*(1+sqrt(2))) > 3*EPS):
        raise ValueError('Keep the top fixed, inset both sides and bottom, use width/height = 1+sqrt(2)')
    return ['R', left, y, width, height, 0, 0]


def envelope(c, pos):
    return g.transformed_box(c, dict(x_mm=pos['x']*MM, y_mm=pos['y']*MM,
                                     rotation=pos.get('rotation', c['Rotation'])))


def close(a, b):
    return all(a['max'+k]+.25 > b['min'+k] and b['max'+k]+.25 > a['min'+k] for k in 'XY')


def sequence(parts, initial, goals, targets, fills, board, allow):
    # A freed destination is used only once. Each staged part gets its own
    # measured slot below the old board, outside every initial and final box.
    pending = {v['ref']: v for v in targets}
    boxes, steps, parked = initial.copy(), [], set()
    bottom = min(v['minY'] for v in [*initial.values(), *goals.values(), *fills.values(), dict(minY=board['y_mm'])])
    while pending:
        blocked = {r: [s for s in pending if s != r and close(goals[r], boxes[s])] for r in pending}
        ready = [r for r in pending if not blocked[r]]
        if ready:
            for r in ready:
                steps.append(pending.pop(r))
                boxes[r] = goals[r]
            continue
        if not allow:
            return [], [dict(rule='occupied_translation_cycle', refs=sorted(pending))]
        choices = {s for blockers in blocked.values() for s in blockers} - parked
        if not choices:
            raise ValueError('Unresolved temporary placement conflicts')
        r = min(choices, key=lambda s: (-sum(s in b for b in blocked.values()), s))
        c = parts[r]
        pos = dict(x=c['X'], y=round(c['Y']+(bottom-2-boxes[r]['maxY'])/MM, 4))
        slot = envelope(c, pos)
        if any(close(slot, other) for other in [*boxes.values(), *goals.values(), *fills.values()]):
            raise ValueError('Temporary placement not clear')
        steps.append(dict(ref=r, primitive_id=c['PrimitiveId'], after=pos, temporary=True))
        boxes[r], bottom = slot, slot['minY']
        parked.add(r)
    return steps, []


def layout(scene, spec):
    rows, parts = inventory(scene), devices(scene)
    poly = rows['POLY', spec['outline_id']]
    before = poly['path']
    after = target_path(before, spec['board'])
    old, board = board_of(before), board_of(after)
    if {k[1] for k in rows if k[0] == 'COMPONENT'} != {c['PrimitiveId'] for c in parts.values()}:
        raise ValueError('Incomplete component inventory')
    placements = spec['placements']
    items = {v['ref']: v for v in placements}
    fixed = confirmed_refs(spec['fixed_refs'])
    moving = confirmed_refs(spec['on_board_refs'])
    turns = confirmed_refs(spec['half_turn_refs']) if spec['half_turn_refs'] != [] else []
    if (len(items) != len(placements) or sorted(items) != moving or set(items).intersection(fixed)
            or set(items).union(fixed) != set(parts) or not set(turns) <= items.keys()
            or type(spec['allow_staging']) is not bool):
        raise ValueError('Explicitly partition every component and confirm each turn and temporary placement policy')
    initial = {r: {k: g.number(v)*MM for k, v in c['bbox'].items()} for r, c in parts.items()}
    left = sorted(r for r, box in initial.items() if box['minX']-old['x_mm'] <= .30)
    edge = sorted(r for r, box in initial.items() if box['minX'] < old['x_mm'])
    if (not edge or confirmed_refs(spec['edge_refs']) != edge or confirmed_refs(spec['left_edge_refs']) != left
            or set(left).intersection(turns)):
        raise ValueError('Identify left overhangs and all bodies within 0.30 mm of the left edge, without rotation')
    fills = dict(obstacles(rows))
    goals, targets, offsets = initial.copy(), [], {}
    for r, c in parts.items():
        src = rows['COMPONENT', c['PrimitiveId']]
        if (not c.get('pad_geometry') or src['layerId'] != c['Layer'] or src['locked'] != c['PrimitiveLock']
                or src['angle'] % 360 != c['Rotation'] % 360
                or any(abs(g.number(c[k])-g.number(src[k.lower()])) > EPS for k in 'XY')
                or any(initial[r]['min'+k] >= initial[r]['max'+k] for k in 'XY')):
            raise ValueError(f'Incomplete native geometry or source mismatch: {r}')
        if r in fixed:
            continue
        item = items[r]
        if (src.get('groupId') != 0 or src.get('partitionId') or c['PrimitiveLock'] is not False
                or c.get('internal_vias') or set(item) - {'ref','x_mm','y_mm','rotation'}
                or not old['x_mm'] <= c['X']*MM <= old['x_mm']+old['width_mm']
                or not old['y_mm'] <= c['Y']*MM <= old['y_mm']+old['height_mm']
                or any(close(initial[r], box) for box in fills.values())):
            raise ValueError(f'Keep protected, grouped, locked and unsupported components fixed: {r}')
        pos = {k: round(g.mil(item[k+'_mm']), 4) for k in 'xy'}
        angle = g.number(item.get('rotation', c['Rotation'])) % 360
        if (angle-c['Rotation']) % 360 != (180 if r in turns else 0):
            raise ValueError(f'Confirm only explicit SMD half turns: {r}')
        if r in turns:
            if (c['Layer'] not in (1, 2) or any(p.get('Hole') is not None or p['Layer'] != c['Layer']
                                              for p in c['pad_geometry'])):
                raise ValueError('Only SMT footprints without drills or vias can turn')
            pos['rotation'] = angle
        elif all(abs(pos[k]-c[k.upper()]) <= EPS for k in 'xy'):
            raise ValueError(f'Include stationary component in fixed_refs: {r}')
        goals[r] = envelope(c, pos)
        targets.append(dict(ref=r, primitive_id=c['PrimitiveId'], after=pos))
    for r in left:
        offset = initial[r]['minX'] - old['x_mm']
        if abs(goals[r]['minX']-board['x_mm']-offset) > EPS*MM:
            raise ValueError(f'Preserve the original left-edge offset for {r}')
        offsets[r] = round(offset, 6)
    issues = [v for v in g.placement_issues(goals, board)
              if not (v['rule'] == 'board_envelope' and v['refs'][0] in edge)]
    for r in edge:
        box = goals[r]
        if (box['maxX'] > board['x_mm']+board['width_mm']-.25 or box['minY'] < board['y_mm']+.25
                or box['maxY'] > board['y_mm']+board['height_mm']-.25 or items[r]['x_mm'] <= board['x_mm']):
            raise ValueError(f'Only the original left overhang may cross the new outline: {r}')
    for key, box in fills.items():
        if box['minX'] < board['x_mm'] or box['maxX'] > board['x_mm']+board['width_mm'] or box['minY'] < board['y_mm']:
            raise ValueError('The new outline would cut through a protected fill')
        issues.extend(dict(rule='protected_fill', refs=[r], fill_id=key) for r in moving if close(goals[r], box))
    steps = []
    if not issues:
        steps, issues = sequence(parts, initial, goals, targets, fills, old, spec['allow_staging'])
    return dict(before=before, after=after, width=poly['width'], board=board, fixed_refs=fixed,
                on_board_refs=moving, half_turn_refs=turns, targets=targets, steps=steps, issues=issues,
                left_offsets_mm=offsets, protected_fills=sorted(fills),
                temporary_steps=[s for s in steps if s.get('temporary')])
