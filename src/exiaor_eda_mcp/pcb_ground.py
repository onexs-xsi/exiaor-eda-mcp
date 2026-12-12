"""Short, measured ground fanouts for later continuous reference planes."""
import math
from shapely.geometry import Point,LineString,box
from .pcb_router import scene_objects,Router
from shapely.strtree import STRtree


def plan_ground(snapshot,board,max_stub_mm=2.0):
    pads,obs,_=scene_objects(snapshot)
    router=Router(pads,obs,board,step=.05)
    targets=[p for p in pads if p['net']=='GND' and p['layer']==12]
    for rec in snapshot.get('via',[]):
        p=rec['properties']
        if p['netName']=='GND':targets.append(dict(x=p['centerX']*.0254,y=p['centerY']*.0254,layer=12,shape=Point(p['centerX']*.0254,p['centerY']*.0254).buffer(p['viaDiameter']*.0254/2)))
    coverage=[];failures=[]
    foreign=STRtree([o['shape'] for o in obs if o['net']!='GND'])
    lands=STRtree([p['shape'] for p in pads if p['layer'] in (1,2)])
    through=STRtree([p['shape'] for p in pads if p['layer']==12])
    layer_foreign={layer:STRtree([o['shape'] for o in obs if o['net']!='GND' and router.relevant(o,layer)]) for layer in (1,2)}
    outline=box(board.get('x_mm',0)+.25,board.get('y_mm',0)+.25,board.get('x_mm',0)+board['width_mm']-.25,board.get('y_mm',0)+board['height_mm']-.25)
    smt=[p for p in pads if p['net']=='GND' and p['layer'] in (1,2)]
    smt.sort(key=lambda p:(not p['ref'].startswith('C'),p['ref'],p['number']))
    for pad in smt:
        origin=[pad['x'],pad['y']]
        if any(pad['shape'].intersects(t['shape']) for t in targets):
            coverage.append(dict(ref=pad['ref'],pad=pad['number'],status='touches_existing_ground_via_or_pad'));continue
        candidates=[(math.dist(origin,(t['x'],t['y'])),t,None) for t in targets if math.dist(origin,(t['x'],t['y']))<=max_stub_mm]
        for diameter,hole in ((.6,.3),(.5,.3)):
            for radius in [v/20 for v in range(12,37)]:
                for k in range(64):
                    x,y=origin[0]+radius*math.cos(k*math.pi/32),origin[1]+radius*math.sin(k*math.pi/32)
                    shape=Point(x,y).buffer(diameter/2)
                    if not outline.covers(shape):continue
                    if len(lands.query(shape,predicate='dwithin',distance=.10001)):continue
                    if len(through.query(shape,predicate='dwithin',distance=.05)):continue
                    if len(foreign.query(shape,predicate='dwithin',distance=router.clearance+.00001)):continue
                    if any(math.dist((x,y),(v['x_mm'],v['y_mm']))<(hole+v['hole_mm'])/2+.30001 for v in router.vias):continue
                    via=dict(net='GND',x_mm=x,y_mm=y,hole_mm=hole,diameter_mm=diameter)
                    candidates.append((radius+.2+(0 if diameter==.6 else .2),dict(x=x,y=y,layer=12,shape=shape),via))
        candidates.sort(key=lambda x:x[0]);found=False
        for _,target,via in candidates:
            dest=[target['x'],target['y']];dx,dy=dest[0]-origin[0],dest[1]-origin[1];d=min(abs(dx),abs(dy));sx,sy=math.copysign(d,dx),math.copysign(d,dy)
            for elbow in ((origin[0]+sx,origin[1]+sy),(dest[0]-sx,dest[1]-sy)):
                points=[origin,elbow,dest];length=sum(math.dist(a,b) for a,b in zip(points,points[1:]))
                if length>max_stub_mm:continue
                shape=LineString(points).buffer(.09)
                if not outline.covers(shape) or len(layer_foreign[pad['layer']].query(shape,predicate='dwithin',distance=router.clearance+.00001)):continue
                lines=[dict(net='GND',layer=pad['layer'],start_mm=list(a),end_mm=list(b),width_mm=.18) for a,b in zip(points,points[1:]) if math.dist(a,b)>.00001]
                router.accept(lines,[via] if via else [])
                if via:targets.append(target)
                coverage.append(dict(ref=pad['ref'],pad=pad['number'],status='fanout',length_mm=length,new_via=bool(via)));found=True;break
            if found:break
        if not found:failures.append(dict(ref=pad['ref'],pad=pad['number'],reason='No short clear ground fanout'))
    return dict(lines=router.lines,vias=router.vias,coverage=coverage,failures=failures,
                scope='Short ground connections to through copper; electrical completion requires reference planes and native DRC')
