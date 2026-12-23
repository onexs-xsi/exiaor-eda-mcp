"""Cross-check decimil component-pad reports with native individual pad bounds."""
from math import hypot
from .pcb_geometry import number
from .pcb_partial_geometry import EPS, MM, devices, inventory


def on_grid(value):
    return abs(number(value)-round(value, 1)) < 1e-9


def nearest(value, center):
    # Both decimal neighbours are possible on an exact half-step.
    return on_grid(value) and abs(number(center)-value) <= .05+1e-9


def _drilled_center(pad, owner, box):
    """Require an independently measured round or square pad and contained plated drill."""
    shape, hole = pad.get('Pad'), pad.get('Hole')
    if (not isinstance(box, dict) or pad.get('PrimitiveType') != 'ComponentPad'
            or pad.get('ParentComponentPrimitiveId') != owner or pad.get('Layer') != 12
            or pad.get('Metallization') is not True or pad.get('SpecialPad')
            or not isinstance(shape, list)
            or not isinstance(hole, list) or len(hole) != 2 or hole[0] != 'ROUND'
            or number(hole[1]) <= 0 or number(pad['Rotation']) % 90):
        return False
    circle = len(shape) == 3 and shape[0] == 'ELLIPSE'
    square = len(shape) == 4 and shape[0] == 'RECT' and number(shape[3]) == 0
    if not circle and not square:
        return False
    width = number(box['maxX'])-number(box['minX'])
    height = number(box['maxY'])-number(box['minY'])
    offset = hypot(number(pad['HoleOffsetX']), number(pad['HoleOffsetY']))
    # V4 can return the first diameter in mm and the second in decimil-rounded
    # mil. The native envelope must match both, never infer it from units alone.
    if (min(width, height) <= hole[1]+2*offset or abs(width-height) > EPS or not nearest(shape[2], height)
            or (square and number(shape[1]) != shape[2])
            or not (nearest(shape[1], width) or (circle and abs(number(shape[1])/MM-width) <= .00051))):
        return False
    return all(nearest(pad[axis], (number(box['min'+axis])+number(box['max'+axis]))/2)
               for axis in 'XY')


async def measure_drilled_pads(w, p, scene, changes):
    parts = devices(scene)
    pads = [(pad, change['primitive_id']) for change in changes
            for pad in parts[change['ref']]['pad_geometry'] if pad.get('Hole') is not None]
    if not pads:
        return {}
    keys = [pad['PrimitiveId'] for pad, _ in pads]
    if len(set(keys)) != len(keys):
        raise ValueError('Duplicate drilled pad identity')
    await w.check_target(p)
    boxes = await w.api_reads(p, [('pcb_Primitive.getPrimitivesBBox', [[key]]) for key in keys])
    if (any(not _drilled_center(pad, owner, box) for (pad, owner), box in zip(pads, boxes, strict=True))
            or inventory(await w.pcb_capture(p)) != inventory(scene)):
        raise ValueError('Unverified drilled pad geometry or PCB changed during measurement')
    return dict(zip(keys, boxes, strict=True))


def confirm_center(old, new, component_id, delta, box, *, prior=None):
    """The same local pad center must explain both rounded absolute positions."""
    if prior is not None:
        return (_drilled_center(old, component_id, prior) and _drilled_center(new, component_id, box)
                and all(abs(number(box[k])-number(prior[k])-delta[k[-1]]) <= EPS
                        for k in ('minX','minY','maxX','maxY')))
    shape = new.get('Pad')
    if (not isinstance(box, dict) or new.get('PrimitiveType') != 'ComponentPad'
            or new.get('ParentComponentPrimitiveId') != component_id or new.get('SpecialPad')
            or new.get('Hole') is not None or not isinstance(shape, list) or not shape
            or (shape[0], len(shape)) not in {('RECT', 4), ('OVAL', 3)}
            or number(new['Rotation']) % 90 or not any(abs(d) > EPS for d in delta.values())):
        return False
    turn = int(new['Rotation']//90) % 2
    for i, axis in enumerate('XY'):
        lo, hi = number(box['min'+axis]), number(box['max'+axis])
        center = (lo+hi)/2
        if (hi <= lo or not nearest(shape[1+(i ^ turn)], hi-lo)
                or not nearest(new[axis], center) or not nearest(old[axis], center-delta[axis])):
            return False
    return True


async def measure_translations(w, p, parts, scene, moves, *, prior_bounds=None):
    """Never widen the component, fixed pad, via, identity or source checks."""
    from .pcb_partial import verify_pose
    observed = devices(scene)
    if parts.keys() != observed.keys():
        raise ValueError('Component inventory changed')
    ids = []
    for ref, c in parts.items():
        uid = c['PrimitiveId']
        pos = moves.get(uid, dict(x=c['X'], y=c['Y']))
        new = observed[ref]
        verify_pose(c, new, pos)
        if uid not in moves:
            continue
        old = {v['PrimitiveId']: v for v in c['pad_geometry']}
        for pad in new['pad_geometry']:
            key = pad['PrimitiveId']
            if key not in old:
                raise ValueError('Unexpected translated pad identity')
            if key in (prior_bounds or {}) or any(
                    abs(number(pad[k])-number(old[key][k])-(pos[k.lower()]-c[k])) > EPS for k in 'XY'):
                ids.append(key)
    if len(ids) != len(set(ids)) or not all(isinstance(k, str) and k for k in ids):
        raise ValueError('Ambiguous translated pad IDs')
    boxes = {}
    if ids:
        await w.check_target(p)
        values = await w.api_reads(p, [('pcb_Primitive.getPrimitivesBBox', [[k]]) for k in ids])
        boxes = dict(zip(ids, values, strict=True))
        if inventory(await w.pcb_capture(p)) != inventory(scene):
            raise ValueError('PCB changed during individual pad measurement')
    for ref, c in parts.items():
        uid = c['PrimitiveId']
        pos = moves.get(uid, dict(x=c['X'], y=c['Y']))
        verify_pose(c, observed[ref], pos, measured=True, pad_bounds=boxes if uid in moves else None,
                    prior_bounds=prior_bounds if uid in moves else None)
    return boxes
