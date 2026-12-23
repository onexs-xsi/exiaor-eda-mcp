"""Bounded coordinate descent for unrouted PCB placement, independent of host auto-layout."""
import math
from .pcb_geometry import number, transformed_box, transformed_point, placement_issues, electrical_metrics


def optimize(devices, placements, board, constraints, fixed_refs, max_shift_mm=2.5, passes=4, gap_mm=.25, edge_margin_mm=.25):
    limit=number(max_shift_mm)
    if not 0 < limit <= 5 or not isinstance(passes,int) or not 1 <= passes <= 6:
        raise ValueError('Optimizer requires max_shift_mm in (0,5], passes in [1,6]')
    cs={c['Designator']:c for c in devices}
    ps={p['ref']:dict(p) for p in placements}
    if set(ps)!=set(cs) or len(ps)!=len(placements) or len(ps)>160:
        raise ValueError('Optimizer requires one placement per device, up to 160 devices')
    if not set(fixed_refs)<=set(cs):raise ValueError('Unknown fixed reference')
    for ref,c in cs.items():
        if ref in fixed_refs or c.get('PrimitiveLock'):
            pos=ps[ref]
            if (any(abs(number(pos[k.lower()+'_mm'])-number(c[k])*.0254)>1e-8 for k in ('X','Y'))
                    or number(pos.get('rotation',c['Rotation']))%360 != number(c['Rotation'])%360):
                raise ValueError(f'Fixed or locked initial pose changed: {ref}')
    electrical_metrics(devices,placements,constraints)
    base={ref:dict(p) for ref,p in ps.items()}
    boxes={ref:transformed_box(cs[ref],p) for ref,p in ps.items()}
    pads={}
    for ref,c in cs.items():
        for a in c['pad_geometry']:
            x,y=transformed_point(c,a['X'],a['Y'],ps[ref]); pads[(ref,str(a['PadNumber']))]=(x*.0254,y*.0254)
    rules_by_ref={ref:[r for r in constraints if ref in (r['from_ref'],r['to_ref'])] for ref in cs}
    steps=int(limit/.25)
    offsets=sorted([(x*.25,y*.25) for x in range(-steps,steps+1) for y in range(-steps,steps+1)
                    if (x*.25)**2+(y*.25)**2<=limit**2],key=lambda v:(v[0]**2+v[1]**2,v))
    evaluations=0

    def cost(ref,x,y):
        dx=x-ps[ref]['x_mm'];dy=y-ps[ref]['y_mm']
        box={k:v+(dx if k.endswith('X') else dy) for k,v in boxes[ref].items()}
        score=.05*((x-base[ref]['x_mm'])**2+(y-base[ref]['y_mm'])**2)
        for other,b in boxes.items():
            if other==ref:continue
            ox=min(box['maxX']+gap_mm-b['minX'],b['maxX']+gap_mm-box['minX'])
            oy=min(box['maxY']+gap_mm-b['minY'],b['maxY']+gap_mm-box['minY'])
            if ox>0 and oy>0:score+=10000*(min(ox,oy)+.001)**2
        excess=max(0,board['x_mm']+edge_margin_mm-box['minX'],box['maxX']-board['x_mm']-board['width_mm']+edge_margin_mm,
                   board['y_mm']+edge_margin_mm-box['minY'],box['maxY']-board['y_mm']-board['height_mm']+edge_margin_mm)
        score+=10000*excess**2
        for r in rules_by_ref[ref]:
            a=(r['from_ref'],str(r['from_pad']));b=(r['to_ref'],str(r['to_pad']))
            ax,ay=pads[a];bx,by=pads[b]
            if a[0]==ref:ax+=dx;ay+=dy
            if b[0]==ref:bx+=dx;by+=dy
            distance=math.hypot(ax-bx,ay-by)
            score+=1000*max(0,distance-r['max_mm'])**2+.03*distance**2
        return score

    movable=[ref for ref in cs if ref not in fixed_refs and not cs[ref].get('PrimitiveLock')]
    for _ in range(passes):
        improved=False
        order=sorted(movable,key=lambda ref:(-cost(ref,ps[ref]['x_mm'],ps[ref]['y_mm']),ref))
        for ref in order:
            best=(cost(ref,ps[ref]['x_mm'],ps[ref]['y_mm']),ps[ref]['x_mm'],ps[ref]['y_mm'])
            for dx,dy in offsets:
                x,y=base[ref]['x_mm']+dx,base[ref]['y_mm']+dy
                value=cost(ref,x,y);evaluations+=1
                if value<best[0]-1e-9:best=value,x,y
            dx,dy=best[1]-ps[ref]['x_mm'],best[2]-ps[ref]['y_mm']
            if dx or dy:
                improved=True
                ps[ref]['x_mm'],ps[ref]['y_mm']=best[1:]
                boxes[ref]={k:v+(dx if k.endswith('X') else dy) for k,v in boxes[ref].items()}
                for key,(x,y) in list(pads.items()):
                    if key[0]==ref:pads[key]=(x+dx,y+dy)
        if not improved:break
    result=list(ps.values())
    return {'placements':result,'evaluations':evaluations,'max_shift_mm':limit,'fixed_refs':list(fixed_refs),
            'issues':placement_issues(boxes,board,gap_mm,edge_margin_mm),
            'metrics':electrical_metrics(devices,result,constraints),
            'method':'Bounded quarter-mm coordinate descent; fixed orientations; no routing or global optimum guarantee'}
