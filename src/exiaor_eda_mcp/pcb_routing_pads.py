"""Resolve native pad dimensions before constructing routing copper, in mil."""
import json
from math import cos, hypot, pi

from .pcb_geometry import MM_PER_MIL as MM, number
from .pcb_pad_measurement import nearest

# Child centres and extents can be rounded to the nearest tenth of a mil.
# Account for both axes, dimension quantization and polygonal arc error.
LEGACY_GUARD_MM = .003
MEASURED_GUARD_MM = .0001


def check_assignments(snapshot):
    """Never suppress a foreign-net obstacle based on an inconsistent binding."""
    if 'pad_net' not in snapshot:
        return
    expected = {tuple(json.loads(row['id'])[1:]):row['properties']['padNet']
                for row in snapshot['pad_net']}
    actual = {}
    for c in snapshot['devices']:
        owner = c['PrimitiveId']
        children = c['pad_geometry']+c.get('internal_vias',[])
        by_id = {pad['PrimitiveId']:pad for pad in children}
        if len(children)!=len(by_id) or len(children)!=len(c['Pads']):
            raise ValueError('Incomplete native pad or via inventory')
        for entry in c['Pads']:
            suffix = entry['primitiveId']
            child = by_id.pop(owner+suffix,None)
            key = (owner,entry['padNumber'],suffix)
            if (not child or key in actual or child['Net']!=entry['net']
                    or child.get('PadNumber',suffix)!=entry['padNumber']):
                raise ValueError('Component pad or via identity mismatch')
            actual[key]=child['Net']
    if expected!=actual or len(expected)!=len(snapshot['pad_net']):
        raise ValueError('Native pad or via network disagrees with source PAD_NET')


def _measured(pad, bounds):
    turn = round(number(pad['Rotation']) / 90)
    if abs(pad['Rotation']-90*turn)>1e-8 or not isinstance(bounds,dict):
        raise ValueError('Require a verified orthogonal pad measurement')
    x,y = [(number(bounds['min'+k])+number(bounds['max'+k]))/2 for k in 'XY']
    w,h = [bounds['max'+k]-bounds['min'+k] for k in ('YX' if turn%2 else 'XY')]
    kind,a,b,*_ = pad['Pad']
    # Width in mm is accepted only when it agrees with the independently
    # measured first axis, after undoing the pad's absolute rotation.
    if (min(w,h)<=0 or not nearest(pad['X'],x) or not nearest(pad['Y'],y)
            or not nearest(b,h) or not (nearest(a,w) or
                kind in ('OVAL','ELLIPSE') and abs(number(a)/MM-w)<=.00051)):
        raise ValueError('Native pad centre or dimensions disagree with independent bounds')
    return x,y,w,h


def _legacy(pad, owner):
    kind,a,b,*_ = pad['Pad']
    w,h = number(a),number(b)
    if min(w,h)<=0:
        raise ValueError('Invalid pad dimensions')
    hole = pad.get('Hole')
    if kind in ('OVAL','ELLIPSE') and hole:
        # Narrow compatibility case: the mil reading cannot contain the
        # drill, but the mm reading matches an independently reported circle.
        if (kind!='ELLIPSE' or hole[0]!='ROUND' or len(hole)!=2
                or not nearest(h,w/MM) or w>=number(hole[1])):
            raise ValueError('Ambiguous drilled pad. Re-capture with include_pads=true')
        w=h=w/MM
    elif kind in ('OVAL','ELLIPSE'):
        # For an old surface pad, rule out the alternative mm interpretation
        # using the component envelope. Never infer a unit by magnitude alone.
        bbox=owner.get('bbox')
        if not bbox or w <= hypot(bbox['maxX']-bbox['minX'],bbox['maxY']-bbox['minY'])*MM+.003:
            raise ValueError('Ambiguous surface pad. Re-capture with include_pads=true')
    return number(pad['X']),number(pad['Y']),w,h


def routing_pad(snapshot,owner,pad):
    """Return a verified local-axis pad and its remaining clearance uncertainty."""
    raw = pad['Pad']
    kind = raw[0]
    if pad.get('SpecialPad'):
        raise ValueError('Special pad overrides require explicit geometry coverage')
    if kind=='POLYGON' and not pad.get('Hole'):
        return pad,LEGACY_GUARD_MM
    if kind not in ('OVAL','ELLIPSE','RECT') or len(raw) not in ((3,4) if kind=='RECT' else (3,)):
        raise ValueError('Unsupported routing pad')
    key = pad['PrimitiveId']
    hole = pad.get('Hole')
    if pad.get('ParentComponentPrimitiveId',owner.get('PrimitiveId'))!=owner.get('PrimitiveId'):
        raise ValueError('Pad belongs to a different component')
    boxes = snapshot.get('pad_bounds',{})
    if key in boxes:
        bounds = boxes[key]
    elif 'pad_bounds' in snapshot and (hole or kind in ('OVAL','ELLIPSE')):
        raise ValueError('Missing independent native pad measurement')
    else:
        bounds = snapshot.get('slot_bounds',{}).get(key)
    if bounds is None and (key in boxes or key in snapshot.get('slot_bounds',{})):
        raise ValueError('Missing native pad bounds')
    x,y,w,h = _measured(pad,bounds) if bounds is not None else _legacy(pad,owner)
    guard = MEASURED_GUARD_MM if bounds is not None else LEGACY_GUARD_MM
    if kind in ('ELLIPSE','OVAL'):
        guard += max(w,h)*MM/2*(1-cos(pi/512))
    if hole:
        if pad['Layer']!=12 or len(hole)<2 or number(hole[1])<=0:
            raise ValueError('Unsupported drill layer or diameter')
        d=hole[1]
        shift=2*hypot(number(pad['HoleOffsetX']),number(pad['HoleOffsetY']))
        if hole[0]=='ROUND' and len(hole)==2:
            if pad.get('Metallization') is False:
                if (kind!='ELLIPSE' or abs(w-h)>.00011 or abs(w-d)>.00051
                        or shift or pad.get('Net') or pad.get('PadNumber')):
                    raise ValueError('Unverified nonplated drill geometry or assignment')
                w=h=max(w,h,d)
            elif (pad.get('Metallization') is not True or d+shift>=min(w,h)
                  or kind=='RECT' and len(raw)>3 and raw[3]!=0):
                raise ValueError('Drill exceeds the verified plated land')
        elif hole[0]=='SLOT' and len(hole)==3 and bounds is not None:
            from .pcb_compact_proof import check_pad
            check_pad(pad,owner,bounds)
        else:
            raise ValueError('Re-capture with include_pads=true for measured slots')
    elif pad['Layer'] not in (1,2):
        raise ValueError('Routing requires a supported surface pad or verified drill')
    return dict(pad,Pad=[kind,w,h,*raw[3:]],X=x,Y=y),guard
