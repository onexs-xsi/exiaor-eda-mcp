"""Move standard vias out of SMT lands while preserving measured layer connections."""
import math
from shapely.geometry import Point, LineString, box
from .pcb_router import scene_objects


def plan_via_escapes(snapshot,board,clearance=.1524):
    pads,obstacles,_=scene_objects(snapshot);changes=[];unresolved=[]
    outer=box(board.get('x_mm',0)+.25,board.get('y_mm',0)+.25,
              board.get('x_mm',0)+board['width_mm']-.25,board.get('y_mm',0)+board['height_mm']-.25)
    for record in snapshot.get('via',[]):
        p=record['properties'];old=(p['centerX']*.0254,p['centerY']*.0254);diameter=p['viaDiameter']*.0254
        land=lambda shape:any(a['layer'] in (1,2) and shape.distance(a['shape'])<.1-1e-7 for a in pads)
        if not land(Point(old).buffer(diameter/2)):continue
        incident=[]
        for line in snapshot['line']:
            q=line['properties']
            if q['layerId']!=2 or q['netName']!=p['netName']:continue
            for side,other in [('start','end'),('end','start')]:
                xy=(q[side+'X']*.0254,q[side+'Y']*.0254)
                if math.dist(xy,old)<.00001:incident.append((line,side,(q[other+'X']*.0254,q[other+'Y']*.0254)))
        if len(incident)!=1:
            unresolved.append({'via_id':record['id'],'reason':'Expected one bottom-layer incident segment'});continue
        line,side,other=incident[0];dx,dy=other[0]-old[0],other[1]-old[1];length=math.hypot(dx,dy)
        if length<.0001:raise ValueError('Degenerate via incident segment')
        width=line['properties']['width']*.0254;found=False
        for step in range(1,41):
            for ux,uy in [(dx/length,dy/length),(-dx/length,-dy/length),*[(math.cos(k*math.pi/4),math.sin(k*math.pi/4)) for k in range(8)]]:
                new=(old[0]+ux*step*.1,old[1]+uy*step*.1)
                bx,by=new[0]-other[0],new[1]-other[1]
                diagonal=min(abs(bx),abs(by))
                bend=(new[0]-math.copysign(diagonal,bx),new[1]-math.copysign(diagonal,by))
                via=Point(new).buffer(diameter/2);top=LineString([old,new]).buffer(width/2);bottom=LineString([other,bend,new]).buffer(width/2)
                if land(via) or not all(outer.covers(g) for g in (via,top,bottom)):continue
                blocked=False
                for o in obstacles:
                    if o['net']==p['netName']:continue
                    if via.distance(o['shape'])<clearance or (o['layer'] in (1,12) and top.distance(o['shape'])<clearance) or (o['layer'] in (2,12,'inner') and bottom.distance(o['shape'])<clearance):
                        blocked=True;break
                if blocked:continue
                changes.append({'via_id':record['id'],'net':p['netName'],'old_mm':old,'new_mm':new,
                                'bottom_line_id':line['id'],'side':side,'line_properties':line['properties'],
                                'bottom_endpoint_mm':bend,'bottom_bridge':{'net':p['netName'],'layer':2,'start_mm':bend,'end_mm':new,'width_mm':width},
                                'top_bridge':{'net':p['netName'],'layer':1,'start_mm':old,'end_mm':new,'width_mm':width}})
                obstacles.extend([dict(net=p['netName'],layer=12,shape=via),dict(net=p['netName'],layer=1,shape=top),dict(net=p['netName'],layer=2,shape=bottom)])
                found=True;break
            if found:break
        if not found:unresolved.append({'via_id':record['id'],'reason':'No clear escape along incident segment'})
    return {'changes':changes,'unresolved':unresolved,'fingerprint':snapshot['fingerprint'],'document':snapshot['document']}
