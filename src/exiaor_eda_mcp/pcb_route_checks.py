"""Independent post-search clearance check in quantized host coordinates."""
from shapely import STRtree
from shapely.geometry import Point, LineString

from .pcb_geometry import MM_PER_MIL, number
from .store import fingerprint


def _rounded(value):
    return round(number(value)/MM_PER_MIL,4)*MM_PER_MIL


def _candidates(lines, vias):
    for i,line in enumerate(lines):
        shape=LineString([tuple(map(_rounded,line[k])) for k in ('start_mm','end_mm')])
        width=_rounded(line['width_mm'])
        if not shape.length or width<=0 or line['layer'] not in (1,2,15,16):
            raise ValueError('Invalid rounded track')
        yield dict(shape=shape,net=line['net'],layer=line['layer'],radius=width/2,id=f'track {i}')
    for i,via in enumerate(vias):
        shape=Point(_rounded(via['x_mm']),_rounded(via['y_mm']))
        hole,diameter=map(_rounded,(via['hole_mm'],via['diameter_mm']))
        if not 0<hole<diameter:
            raise ValueError('Invalid rounded via')
        yield dict(shape=shape,net=via['net'],layer=12,radius=diameter/2,id=f'via {i}',hole_mm=hole)


def _existing(item):
    # Use exact distances from the stroke axis or circle centre. Polygonal
    # buffers alone can understate the endcap of a diagonal or a round land.
    if 'anchors' in item:
        return dict(item,shape=LineString(item['anchors']),radius=item['stroke_mm']/2)
    if 'round_mm' in item:
        return dict(item,shape=Point(item['x'],item['y']),radius=item['round_mm']/2)
    return item


def audit_copper(obstacles, lines, vias, clearance):
    if not .1 <= number(clearance) <= 1:
        raise ValueError('Unsupported clearance')
    existing=[_existing(o) for o in obstacles]
    new=list(_candidates(lines,vias))
    all_shapes=existing+new
    tree=STRtree([o['shape'] for o in all_shapes])
    reach=max((o.get('radius',0)+o.get('uncertainty',0) for o in all_shapes),default=0)
    for index,route in enumerate(new,len(existing)):
        shape,radius=route['shape'],route['radius']
        for j in tree.query(shape,predicate='dwithin',distance=radius+reach+max(clearance,.1)+.00001):
            if j>=index:
                continue
            other=all_shapes[j]
            if route['layer']!=12 and other['layer'] not in (12,route['layer']):
                continue
            if other['net']!=route['net']:
                required=clearance
            elif route.get('hole_mm') and other.get('hole_mm'):
                # A same-net via can still destroy an existing annular ring.
                required=clearance
            elif route.get('hole_mm') and other.get('ref'):
                required=.1
            else:
                continue
            gap=shape.distance(other['shape'])-radius-other.get('radius',0)
            if gap+1e-10 < required+other.get('uncertainty',0):
                label=(other['ref']+' '+('NPTH' if other.get('npth') else other.get('number',''))
                       if other.get('ref') else other.get('id'))
                raise ValueError(f"Rounded {route['id']} ({route['net']}) violates copper or drill clearance "
                                 f"at {label}: {gap:.6f} mm, need {required:.6f} mm plus measurement tolerance")
    return dict(state='verified',schema=1,lines=len(lines),vias=len(vias),obstacles=len(obstacles),
                npth=sum(bool(o.get('npth')) for o in obstacles),
                drilled_pads=sum(bool(o.get('drilled_pad')) for o in obstacles),
                clearance_mm=clearance,geometry_digest=fingerprint([lines,vias,clearance]))


def review_plan(scene,plan):
    from .pcb_router import scene_objects
    if (scene.get('kind')!='pcb' or scene['fingerprint']!=plan['fingerprint']
            or scene['document']['id']!=plan['document']['id']
            or scene['document'].get('project_id')!=plan['document'].get('project_id')):
        raise ValueError('Wrong PCB or stale copper evidence')
    nets = [a['net'] if isinstance(a,dict) else a for a in plan['nets']]
    if any(o['net'] not in nets for o in [*plan['lines'],*plan['vias']]):
        raise ValueError('Unrequested copper in plan')
    _,obstacles,_=scene_objects(scene,plan['clearance_mm'],selected_nets=nets)
    return audit_copper(obstacles,plan['lines'],plan['vias'],plan['clearance_mm'])


def verify_measurements(original,live):
    """A PCB source hash alone cannot bind child geometry loaded from a footprint."""
    def children(scene):
        rows={}
        for c in scene['devices']:
            for obj in c['pad_geometry']+c.get('internal_vias',[]):
                key=obj['PrimitiveId']
                if key in rows:
                    raise ValueError('Duplicate pad or via identity')
                rows[key]=(c['PrimitiveId'],obj)
        return rows
    if children(original)!=children(live):
        raise ValueError('Native pad or via inventory changed since planning')
    for key,prior in {**original.get('slot_bounds',{}),**original.get('pad_bounds',{})}.items():
        box=live.get('pad_bounds',{}).get(key)
        if not box or any(abs(number(box[k])-number(prior[k]))>.00011 for k in ('minX','maxX','minY','maxY')):
            raise ValueError('A measured pad boundary changed since planning')
