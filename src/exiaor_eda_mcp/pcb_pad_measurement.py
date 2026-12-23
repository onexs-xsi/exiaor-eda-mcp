"""Cross-check decimil component-pad reports with native individual pad bounds."""
from .pcb_geometry import number
from .pcb_partial_geometry import EPS, devices, inventory


def on_grid(value):
    return abs(number(value)-round(value, 1)) < 1e-9


def nearest(value, center):
    # Both decimal neighbours are possible on an exact half-step.
    return on_grid(value) and abs(number(center)-value) <= .05+1e-9


def confirm_center(old, new, component_id, delta, box):
    """The same local pad center must explain both rounded absolute positions."""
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


async def measure_translations(w, p, parts, scene, moves):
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
            if any(abs(number(pad[k])-number(old[key][k])-(pos[k.lower()]-c[k])) > EPS for k in 'XY'):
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
        verify_pose(c, observed[ref], pos, measured=True, pad_bounds=boxes if uid in moves else None)
    return boxes
