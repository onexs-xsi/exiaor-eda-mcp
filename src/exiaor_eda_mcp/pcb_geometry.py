"""Independent PCB geometry. Public dimensions are mm; EDA PCB coordinates are mil."""
import math

MM_PER_MIL = 0.0254
OUTLINE_LAYER = 11


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('PCB coordinates and dimensions must be finite numbers')
    return float(value)


def mil(value):
    return round(number(value) / MM_PER_MIL, 8)


def rectangle(width_mm, height_mm, x_mm=0, y_mm=0):
    w, h, x, y = map(number, (width_mm, height_mm, x_mm, y_mm))
    if not 0 < w <= 1000 or not 0 < h <= 1000:
        raise ValueError('Board dimensions must be in (0, 1000] mm')
    points = [(mil(x), mil(y)), (mil(x+w), mil(y)), (mil(x+w), mil(y+h)), (mil(x), mil(y+h))]
    return {'width_mm': w, 'height_mm': h, 'x_mm': x, 'y_mm': y,
            'edges': [[*a, *b] for a, b in zip(points, points[1:]+points[:1])]}


def verify_rectangle(lines, board, tolerance_mm=0.0001):
    """Require exactly four requested centre-line edges, including closure, irrespective of order."""
    actual = [tuple(number(row[k]) for k in ('StartX', 'StartY', 'EndX', 'EndY')) for row in lines]
    remaining = list(actual)
    for expected in board['edges']:
        match = next((a for a in remaining if any(all(abs(x-y)*MM_PER_MIL <= tolerance_mm for x,y in zip(v, expected))
                      for v in (a, a[2:]+a[:2]))), None)
        if match is None:
            raise ValueError('Board outline is not the requested closed rectangle')
        remaining.remove(match)
    if remaining or len(actual) != 4 or any(l['Layer'] != OUTLINE_LAYER for l in lines):
        raise ValueError('Unexpected or duplicate outline edges')
    xs = [v for a in actual for v in (a[0], a[2])]
    ys = [v for a in actual for v in (a[1], a[3])]
    return {'closed': True, 'edge_count': 4, 'width_mm': (max(xs)-min(xs))*MM_PER_MIL,
            'height_mm': (max(ys)-min(ys))*MM_PER_MIL, 'tolerance_mm': tolerance_mm}


def translated_box(component, box, x_mm, y_mm):
    dx, dy = mil(x_mm)-component['X'], mil(y_mm)-component['Y']
    return {k: (number(v)+(dx if k.endswith('X') else dy))*MM_PER_MIL for k,v in box.items()}


def transformed_point(component, x, y, placement):
    rotation = number(placement.get('rotation', component['Rotation']))
    delta = (rotation-component['Rotation']) % 360
    if abs(delta/90-round(delta/90)) > 1e-8:
        raise ValueError('Placement currently supports quarter-turn rotations only')
    angle = math.radians(delta)
    dx,dy = number(x)-component['X'],number(y)-component['Y']
    return (mil(placement['x_mm'])+dx*math.cos(angle)-dy*math.sin(angle),
            mil(placement['y_mm'])+dx*math.sin(angle)+dy*math.cos(angle))


def transformed_box(component, placement):
    b=component['bbox']
    pts=[transformed_point(component,x,y,placement) for x in (b['minX'],b['maxX']) for y in (b['minY'],b['maxY'])]
    return dict(minX=min(x for x,y in pts)*MM_PER_MIL,maxX=max(x for x,y in pts)*MM_PER_MIL,
                minY=min(y for x,y in pts)*MM_PER_MIL,maxY=max(y for x,y in pts)*MM_PER_MIL)


def electrical_metrics(devices, placements, constraints):
    """Pad distance constraints and signal HPWL. These are placement proxies, never routed length."""
    by_ref={p['ref']:p for p in placements}
    pads,nets={},{}
    for c in devices:
        ref=c['Designator']; pos=by_ref.get(ref,dict(x_mm=c['X']*.0254,y_mm=c['Y']*.0254))
        if c.get('pad_geometry') is None: raise ValueError('Net-aware placement requires include_pads=True snapshot')
        for a in c['pad_geometry']:
            x,y=transformed_point(c,a['X'],a['Y'],pos)
            key=(ref,str(a['PadNumber']))
            if key in pads: raise ValueError(f'Ambiguous pad number: {key}')
            pads[key]=(x*.0254,y*.0254,a['Net'])
            if a['Net'] and a['Net'] not in ('GND','3V3','VBUS_5V','3V3_RF','VDD_SPI'):
                nets.setdefault(a['Net'],[]).append((x*.0254,y*.0254))
    findings=[]
    for rule in constraints:
        if set(rule) != {'from_ref','from_pad','to_ref','to_pad','max_mm'}:
            raise ValueError('Critical connection requires from_ref/from_pad/to_ref/to_pad/max_mm')
        a=pads[(rule['from_ref'],str(rule['from_pad']))]; b=pads[(rule['to_ref'],str(rule['to_pad']))]
        if not a[2] or a[2]!=b[2]: raise ValueError(f'Critical connection endpoints are not on the same net: {rule}')
        maximum=number(rule['max_mm'])
        if maximum<=0:raise ValueError('Critical connection max_mm must be positive')
        distance=math.hypot(a[0]-b[0],a[1]-b[1])
        findings.append({**rule,'net':a[2],'distance_mm':distance,'passed':distance<=maximum})
    lengths={net:max(x for x,y in pts)-min(x for x,y in pts)+max(y for x,y in pts)-min(y for x,y in pts) for net,pts in nets.items() if len(pts)>1}
    return {'signal_hpwl_mm':sum(lengths.values()),'signal_net_count':len(lengths),
            'critical_connections':findings,'critical_distance_sum_mm':sum(f['distance_mm'] for f in findings),
            'coverage':'Straight pad distance and net half-perimeter span; excludes power/GND from span, not routing/impedance or DRC'}


def placement_issues(boxes, board, gap_mm=0.25, edge_margin_mm=0.25):
    gap, margin = number(gap_mm), number(edge_margin_mm)
    if gap < 0 or margin < 0:
        raise ValueError('Clearances must be nonnegative')
    issues = []
    left, bottom = board['x_mm'], board['y_mm']
    for ref, b in boxes.items():
        if (b['minX'] < left+margin or b['minY'] < bottom+margin or
            b['maxX'] > left+board['width_mm']-margin or b['maxY'] > bottom+board['height_mm']-margin):
            issues.append({'rule': 'board_envelope', 'refs': [ref]})
    rows = list(boxes.items())
    for i,(a,x) in enumerate(rows):
        for b,y in rows[i+1:]:
            if (x['maxX']+gap > y['minX'] and y['maxX']+gap > x['minX'] and
                x['maxY']+gap > y['minY'] and y['maxY']+gap > x['minY']):
                issues.append({'rule': 'footprint_envelope_spacing', 'refs': [a,b]})
    return issues


def component_identity(c):
    """Effective device/footprint identity and every pad net, excluding position and transient handles."""
    keys = ('PrimitiveId','Designator','UniqueId','Layer','Rotation','AddIntoBom','Name',
            'Manufacturer','ManufacturerId','Supplier','SupplierId','OtherProperty','Model3D')
    result = {k: c.get(k) for k in keys}
    result['Rotation'] = number(c['Rotation']) % 360
    for k in ('Component','Footprint'):
        result[k] = {v: (c.get(k) or {}).get(v) for v in ('libraryUuid','uuid')}
    result['Pads'] = sorted(c.get('Pads') or [], key=lambda p: (str(p.get('primitiveId')),str(p.get('padNumber'))))
    return result


def text_positions(texts, bodies, board, max_shift_mm=6, gap_mm=.2):
    """Greedy bounded translation using measured host text boxes, preserving fonts/rotation."""
    limit, gap = number(max_shift_mm), number(gap_mm)
    if not 0 < limit <= 20 or gap < 0:
        raise ValueError('Text shift must be in (0,20] mm and gap nonnegative')
    obstacles = list(bodies.values())
    changes, unresolved = [], []
    left, bottom = board['x_mm'], board['y_mm']

    def clear(b):
        return (b['minX'] >= left+gap and b['minY'] >= bottom+gap and
                b['maxX'] <= left+board['width_mm']-gap and b['maxY'] <= bottom+board['height_mm']-gap and
                not any(b['maxX']+gap > o['minX'] and o['maxX']+gap > b['minX'] and
                        b['maxY']+gap > o['minY'] and o['maxY']+gap > b['minY'] for o in obstacles))

    steps = int(limit/.25)
    candidates = sorted(((x*.25,y*.25) for x in range(-steps,steps+1) for y in range(-steps,steps+1)
                         if (x*.25)**2+(y*.25)**2 <= limit**2), key=lambda xy: (xy[0]**2+xy[1]**2,abs(xy[0]),xy))
    # Locked labels remain obstacles; only unlocked visible designators are movable.
    for t in texts:
        if t.get('locked'): obstacles.append(t['bbox_mm'])
    movable=[v for v in texts if not v.get('locked')]
    choices={}
    for t in movable:
        options=candidates
        if t.get('preferred'):
            dx=t['preferred']['x_mm']-t['x']*MM_PER_MIL;dy=t['preferred']['y_mm']-t['y']*MM_PER_MIL
            if math.hypot(dx,dy)>limit:raise ValueError('Preferred text position exceeds owner search radius')
            options=[(dx,dy)]
        choices[t['id']]=[(dx,dy) for dx,dy in options if clear({k:v+(dx if k.endswith('X') else dy) for k,v in t['bbox_mm'].items()})]
        if t.get('owner_box'):
            b=t['owner_box']; cx=(b['minX']+b['maxX'])/2;cy=(b['minY']+b['maxY'])/2
            tx=(t['bbox_mm']['minX']+t['bbox_mm']['maxX'])/2;ty=(t['bbox_mm']['minY']+t['bbox_mm']['maxY'])/2
            choices[t['id']].sort(key=lambda xy:((tx+xy[0]-cx)**2+(ty+xy[1]-cy)**2,xy))
    # Constrained labels go first; random primitive-ID order can consume their only free area.
    for t in sorted(movable, key=lambda v: (len(choices[v['id']]),v['ref'])):
        selected = None
        for dx,dy in choices[t['id']]:
            box = {k:v+(dx if k.endswith('X') else dy) for k,v in t['bbox_mm'].items()}
            if clear(box):
                selected = box
                if dx or dy or t.get('style'):
                    changes.append({'primitive_id': t['id'], 'ref': t['ref'],
                                    'before': t.get('original',{'x':t['x'],'y':t['y']}),
                                    'after': {'x': t['x']+mil(dx), 'y':t['y']+mil(dy), **t.get('style',{})}})
                break
        if selected is None:
            unresolved.append(t['ref'])
            selected = t['bbox_mm']
        obstacles.append(selected)
    return changes, unresolved
