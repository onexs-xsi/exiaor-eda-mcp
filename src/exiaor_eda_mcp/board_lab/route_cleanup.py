"""Rework legacy pad entries and simplify degree-two track runs in a new candidate."""
from collections import defaultdict
from dataclasses import replace
from math import dist
from time import monotonic

from shapely.geometry import Point

from ..pcb_router import Router
from ..pcb_trace_style import board_style, characterize, simplify_run
from .constraints import BoardRules
from .layout import finite_number
from .manufacturing import ROUTED_EDGE_MM, profile_enabled
from .routing import _new_copper, _obstacles, _physical_layers
from .routing_landings import inspect_pad_contacts
from .signal_tuning import checked_candidate
from .spatial import BoardGeometry, centerlines


def _line(f):
    if f.kind!='track' or f.locked or f.owner_id or f.label=='等长调谐' or len(f.geometry)!=1:
        return None
    g=f.geometry[0]
    if len(g.contours)!=1:
        return None
    path=g.contours[0]
    if len(path.segments)==1 and len(path.segments[0])==2:
        return path.start,path.segments[0],g.width_mm
    return None


def _copper(board, original, points, net, layer, width, all_layers):
    stripped=replace(board,features=tuple(f for f in board.features if f.id not in original))
    lines=[dict(net=net,layer=layer,start_mm=a,end_mm=b,width_mm=width) for a,b in zip(points,points[1:])]
    add=_new_copper(stripped,lines,(),{layer:layer},all_layers)
    return replace(stripped,features=(*stripped.features,*add))


def clean_routes(board, nets=None, *, manufacturing_profile=None, timeout_s=30):
    duration=finite_number(timeout_s,'整理时限')
    if duration<=0:
        raise ValueError('整理时限须为正')
    stop=monotonic()+duration
    before=BoardGeometry(board)
    before.require_editable_copper()
    known={n.name for n in board.nets}
    requested=set(nets or known)
    if not requested <= known:
        raise ValueError('整理范围包含未知网络')
    coupled={n.name for n in board.nets if n.differential_pair}
    coupled.update(n for pair in board.rules.get('differential_pairs',{}).values() for n in pair)
    selected=requested-coupled
    rules=BoardRules(board)
    physical=_physical_layers(before.layers)
    fabricated=profile_enabled(manufacturing_profile)
    x,y,r,t=before.outline.bounds
    bounds=dict(x_mm=x,y_mm=y,width_mm=r-x,height_mm=t-y)
    engines={}
    def engine(net,layer):
        key=net,layer
        if key not in engines:
            edge=rules.edge('track',layer,net)
            if edge is None:
                raise ValueError('没有可用的铜到板边规则')
            obs=_obstacles(before,rules,net,physical,fabrication=fabricated)
            engines[key]=Router([],obs,bounds,(physical[layer],),outline=before.outline,
                                edge_clearance=max(edge,ROUTED_EDGE_MM if fabricated else 0))
        return engines[key]

    initial=[row for row in inspect_pad_contacts(before,requested) if row['weak']]
    best=before
    modifications,skips=[],{}
    for item in sorted(initial,key=lambda v:(v['net'],v['pad_id'],v['track_id'])):
        if monotonic() >= stop:
            break
        uid,net,layer=item['track_id'],item['net'],item['layer']
        feature=best.features.get(uid)
        if net not in selected or not feature or not (segment:=_line(feature)) or not item['at_mm']:
            continue
        a,b,width=segment
        center=item['at_mm']
        old,other=sorted((a,b),key=lambda point:dist(point,center))
        land=best.regions[item['pad_id']]
        if land.distance(Point(old))>width/2+.0005:
            skips[uid]='接点位于走线中段，需局部重布'
            continue
        # Keep a junction or a via fixed when it is shared by other geometry.
        if any(f.id not in (uid,item['pad_id']) and f.net==net and layer in f.layers and
               (f.kind=='via' and f.anchor_mm and dist(f.anchor_mm,old)<.0005 or
                f.kind=='track' and any(line.distance(Point(old))<.0005 for line in centerlines(f)))
               for f in best.board.features):
            skips[uid]='保留既有分支或过孔接点'
            continue
        try:
            tool=engine(net,layer)
        except ValueError as exc:
            skips[uid]=str(exc)
            continue
        for elbow in tool._elbows(other,center):
            from ..pcb_trace_style import compact
            pts=compact([other,elbow,center])
            if len(pts)<2 or not all(tool._line_clear(p,q,net,physical[layer],width) for p,q in zip(pts,pts[1:])):
                continue
            candidate=BoardGeometry(_copper(best.board,{uid},pts,net,layer,width,best.layers))
            try:
                checked_candidate(best,candidate,manufacturing_profile)
            except ValueError as exc:
                skips[uid]=str(exc)
                continue
            best=candidate
            modifications.append(uid)
            skips.pop(uid,None)
            break

    # Preserve topology at pads, vias, T-junctions, width changes and locked copper.
    by_group=defaultdict(dict)
    fixed=defaultdict(list)
    for f in best.board.features:
        if f.net not in selected:
            continue
        for layer in f.layers:
            if f.kind in ('pad','via') and f.id in best.regions:
                fixed[f.net,layer].append(best.regions[f.id])
        if segment:=_line(f):
            a,b,width=segment
            by_group[f.net,f.layers[0],width][f.id]=(a,b)
    for (net,layer,width),edges in by_group.items():
        if monotonic()>=stop:
            break
        try:
            tool=engine(net,layer)
        except ValueError:
            continue
        links=defaultdict(list)
        key=lambda p:(round(p[0],5),round(p[1],5))
        xy={}
        for uid,(a,b) in edges.items():
            for pt in (a,b):
                k=key(pt)
                links[k].append(uid)
                xy[k]=pt
        stops={k for k,e in links.items() if len(e)!=2}
        for k in links.keys()-stops:
            point=Point(xy[k])
            if any(region.distance(point)<.0005 for region in fixed[net,layer]):
                stops.add(k)
                continue
            for idx in best.nearby(layer,point,.0005):
                f=best.copper[idx].feature
                if f.net==net and f.kind=='track' and f.id not in links[k] and best.copper[idx].shape.distance(point)<=.0005:
                    stops.add(k)
                    break
        visited=set()
        for start in sorted(stops):
            for first in links[start]:
                if first in visited or monotonic()>=stop:
                    continue
                uid,cursor=first,start
                run,ids=[xy[start]],[]
                while uid not in visited:
                    visited.add(uid)
                    ids.append(uid)
                    a,b=map(key,edges[uid])
                    cursor=b if cursor==a else a
                    run.append(xy[cursor])
                    if cursor in stops:
                        break
                    uid=next(i for i in links[cursor] if i!=uid)
                if len(ids)<2 or run[0]==run[-1]:
                    continue
                pts=simplify_run(run,tool,net,physical[layer],width)
                if len(pts)>=len(run) or characterize(pts,width)['stair_steps']:
                    continue
                candidate=BoardGeometry(_copper(best.board,set(ids),pts,net,layer,width,best.layers))
                try:
                    checked_candidate(best,candidate,manufacturing_profile)
                except ValueError as exc:
                    skips[first]=str(exc)
                    continue
                best=candidate
                modifications.extend(ids)
    remaining=sum(row['weak'] for row in inspect_pad_contacts(best,requested))
    return best.board,dict(operation='clean_routes',weak_before=len(initial),weak_after=remaining,
            style_before=board_style(board),style_after=board_style(best.board),changed_ids=modifications,
            skipped=skips,budget_exhausted=monotonic()>=stop,protected_pairs=sorted(requested&coupled))
