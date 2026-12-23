"""Independent checks for every relocated pad, component and source record."""
from copy import deepcopy
from math import hypot

from .pcb_geometry import component_identity, number
from .pcb_pad_measurement import nearest
from .pcb_partial import verify_pose, verify_record_delta
from .pcb_partial_geometry import EPS, MM, devices, inventory


def check_pad(pad, owner, box):
    shape, hole = pad['Pad'], pad['Hole']
    angle = number(pad['Rotation'])
    turn = round(angle/90)
    if (not isinstance(box, dict) or pad['ParentComponentPrimitiveId'] != owner['PrimitiveId']
            or pad['PrimitiveType'] != 'ComponentPad' or pad.get('SpecialPad') or pad['PrimitiveLock'] is not False
            or not isinstance(shape, list) or not shape or abs(angle-90*turn) > 1e-8
            or (shape[0],len(shape)) not in {('RECT',4),('OVAL',3),('ELLIPSE',3)}
            or any(not nearest(pad[k], (number(box['min'+k])+number(box['max'+k]))/2) for k in 'XY')):
        raise ValueError('Unsupported pad identity, shape or native center')
    w,h = (box['max'+k]-box['min'+k] for k in ('YX' if turn%2 else 'XY'))
    if (min(w,h) <= 0 or not nearest(shape[2], h)
            or not (nearest(shape[1], w) or (hole and shape[0] != 'RECT' and abs(number(shape[1])/MM-w) <= .00051))):
        raise ValueError('Pad dimensions differ from native bounds')
    if hole is None:
        if pad['Layer'] != owner['Layer'] or pad['Layer'] not in (1,2) or shape[0] not in ('RECT','OVAL'):
            raise ValueError('Unsupported surface pad')
        return
    if pad['Layer'] != 12 or not isinstance(hole, list) or len(hole) < 2 or number(hole[1]) <= 0:
        raise ValueError('Invalid drilled pad')
    d = hole[1]
    delta = 2*hypot(number(pad['HoleOffsetX']), number(pad['HoleOffsetY']))
    if hole[0] == 'ROUND' and len(hole)==2:
        if (shape[0]=='ELLIPSE' and abs(w-h)<=EPS and abs(w-d)<=EPS and not delta
                and pad['Metallization'] is False and not pad['Net'] and not pad['PadNumber']):
            return
        if (pad['Metallization'] is True and d+delta < min(w,h)
                and ((shape[0]=='RECT' and shape[3]==0) or (shape[0]=='ELLIPSE' and abs(w-h)<=EPS))):
            return
    if (hole[0]=='SLOT' and len(hole)==3 and shape[0]=='OVAL' and pad['Metallization'] is True
            and number(pad['HoleRotation'])%180==90 and w<h and d < number(hole[2])
            and d+delta < w and hole[2]+delta < h):
        return
    raise ValueError('Unverified plated hole, mounting hole or slot geometry')


def shifted(bounds, component, pos):
    flip = 'rotation' in pos
    result = {}
    for axis in 'XY':
        for side, other in [('min','max'),('max','min')]:
            value = bounds[(other if flip else side)+axis]-component[axis]
            result[side+axis] = pos[axis.lower()] + (-value if flip else value)
    return result


async def measure(w, p, scene, review, *, final=False):
    parts = devices(scene)
    pairs = []
    for target in review['targets']:
        c = parts[target['ref']]
        pads = {a['PrimitiveId']: a for a in c['pad_geometry']}
        if (len(pads) != len(c['pad_geometry']) or len(pads) != len(c['Pads'])
                or set(pads) != {c['PrimitiveId']+v['primitiveId'] for v in c['Pads']}):
            raise ValueError('Incomplete pad inventory')
        for v in c['Pads']:
            pad = pads[c['PrimitiveId']+v['primitiveId']]
            if pad['PadNumber'] != v['padNumber'] or pad['Net'] != v['net']:
                raise ValueError('Native pad assignment mismatch')
            pairs.append((pad,c,target))
    ids = [v['PrimitiveId'] for v,_,_ in pairs]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError('Ambiguous pad identities')
    await w.check_target(p)
    boxes = await w.api_reads(p,[('pcb_Primitive.getPrimitivesBBox',[[key]]) for key in ids])
    board = review['board']
    for (pad,c,target), box in zip(pairs, boxes, strict=True):
        check_pad(pad, c, box)
        future = box if final else shifted(box,c,target['after'])
        for k, origin, size in [('X','x_mm','width_mm'),('Y','y_mm','height_mm')]:
            if (future['min'+k]*MM < board[origin]+.25
                    or future['max'+k]*MM > board[origin]+board[size]-.25):
                raise ValueError(f'Pad or drill crosses final board margin: {target["ref"]}')
    if inventory(await w.pcb_capture(p)) != inventory(scene):
        raise ValueError('Source changed during pad measurements')
    return dict(zip(ids, boxes, strict=True))


def check_native(old, new, pos):
    expected = component_identity(old)
    if 'rotation' in pos:
        expected['Rotation'] = pos['rotation']
    if (expected != component_identity(new) or old['PrimitiveLock'] != new['PrimitiveLock']
            or any(abs(number(new[k])-pos[k.lower()]) > EPS for k in 'XY')):
        raise ValueError(f'Component pose or identity mismatch: {old["Designator"]}')


def check_box(expected, actual):
    if set(expected) != set(actual) or any(abs(number(actual[k])-v) > EPS for k,v in expected.items()):
        raise ValueError('Unexpected transformed native bounds')


def check_source(original, current, review, uid):
    # Precompute the exact half-turn anchor reflection, then use the normal
    # source verifier for all translations and untouched records.
    expected = deepcopy(original)
    moves = {t['primitive_id']:t['after'] for t in review['targets']}
    old, new = inventory(expected), inventory(current)
    for key, props in old.items():
        kind, ident = key
        parent = props.get('parentId') if kind=='ATTR' else ident
        if kind not in ('COMPONENT','ATTR') or parent not in moves:
            continue
        actual = new[key]
        if 'rotation' not in moves[parent]:
            # Native export can canonicalize -90 to 270 without a physical turn.
            if (actual.get('angle') != props.get('angle')
                    and abs(number(actual['angle'])-number(props['angle'])) == 360):
                props['angle'] = actual['angle']
            continue
        if kind=='COMPONENT':
            if number(actual['angle'])%360 != moves[ident]['rotation']:
                raise ValueError('Unexpected component angle')
            props['angle'] = actual['angle']
        else:
            hidden = props.get('keyVisible') is False and props.get('valueVisible') is False
            if hidden and actual == props and props.get('key')=='Designator':
                continue
            if actual.get('angle') != props.get('angle'):
                if (number(actual['angle'])-number(props['angle']))%360 != 180:
                    raise ValueError('Unexpected rotated attribute angle')
                props['angle'] = actual['angle']
            for axis in 'xy':
                if props.get(axis) is not None:
                    props[axis] = 2*old['COMPONENT',parent][axis]-number(props[axis])
    return verify_record_delta(expected,current,uid,review['before'],
                               {k:dict(x=v['x'],y=v['y']) for k,v in moves.items()})


def check_placement(original, current, review, prior, observed):
    src, dst = devices(original), devices(current)
    targets = {t['ref']:t['after'] for t in review['targets']}
    if src.keys()!=dst.keys() or prior.keys()!=observed.keys():
        raise ValueError('Component or pad list changed')
    for ref, c in src.items():
        actual = dst[ref]
        if ref not in targets:
            verify_pose(c,actual,dict(x=c['X'],y=c['Y']),measured=True)
            continue
        pos = targets[ref]
        check_native(c,actual,pos)
        check_box(shifted(c['bbox'],c,pos),actual['bbox'])
        pads = {v['PrimitiveId']:v for v in actual['pad_geometry']}
        if actual['internal_vias'] or len(pads)!=len(c['pad_geometry']) or len(pads)!=len(actual['pad_geometry']):
            raise ValueError('Unexpected vias or pad inventory')
        for old in c['pad_geometry']:
            key = old['PrimitiveId']
            new = pads[key]
            check_box(shifted(prior[key],c,pos),observed[key])
            exp = dict(old, X=new['X'], Y=new['Y'])
            if 'rotation' in pos:
                if abs((number(new['Rotation'])-old['Rotation'])%360-180)>1e-8:
                    raise ValueError('Unexpected rotated pad angle')
                exp['Rotation'] = new['Rotation']
            elif abs(abs(number(new['Rotation'])-old['Rotation'])-360) < 1e-8:
                exp['Rotation'] = new['Rotation']
            if exp != new:
                raise ValueError(f'Unexpected pad data change: {key}')
