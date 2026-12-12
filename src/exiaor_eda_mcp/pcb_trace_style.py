"""Bends and short stair patterns in connected runs of straight PCB traces."""
from collections import defaultdict
from math import atan2, degrees, dist


def _heading(a,b):
    return round(degrees(atan2(b[1]-a[1],b[0]-a[0]))%360,3)%360


def _turn(a,b):
    return abs((a-b+180)%360-180)


def compact(points):
    result = []
    for point in points:
        p=tuple(point)
        if result and dist(result[-1],p)<.000005:
            continue
        if len(result)>=2 and _turn(_heading(*result[-2:]),_heading(result[-1],p))<.02:
            result[-1]=p
        else:
            result.append(p)
    return result


def characterize(points, width):
    pts = compact(points)
    directions = [_heading(a,b) for a,b in zip(pts,pts[1:])]
    spans = [dist(a,b) for a,b in zip(pts,pts[1:])]
    stairs, repeating, short_jogs, reversals = set(),set(),0,0
    for i in range(1,len(directions)):
        if _turn(directions[i-1],directions[i])>90.05:
            reversals+=1
        if i+1<len(directions) and _turn(directions[i-1],directions[i+1])<.05 and spans[i] <= 2*width:
            short_jogs+=1
            stairs.add(i)
    for i in range(len(directions)-3):
        a,b,c,d=directions[i:i+4]
        if (_turn(a,c)<.05 and _turn(b,d)<.05 and _turn(a,b)>1
                and min(spans[i+1:i+3])<=3*width):
            stairs.update((i+1,i+2))
            repeating.add(i)
    dx,dy = (abs(b-a) for a,b in zip(pts[0],pts[-1])) if len(pts)>1 else (0.,0.)
    direct = int(min(dx,dy)>.000005 and abs(dx-dy)>.000005)
    return {'bends_over_direct':max(0,len(spans)-1-direct),'bends':max(0,len(spans)-1),'stair_steps':len(stairs),'repeating_stairs':len(repeating),'short_jogs':short_jogs,
            'reversals':reversals,'length_mm':sum(spans)}


def simplify_run(points, router, net, layer, width):
    """A visibility graph retains the cheapest legal path for each incoming direction."""
    from shapely.geometry import LineString
    points = compact(points)
    if len(points)<3:
        return points
    def options(start,end):
        seen=set()
        for elbow in router._elbows(start,end):
            pts=compact((start,elbow,end))
            key=tuple(pts)
            if key in seen or len(pts)<2:
                continue
            seen.add(key)
            if router.guide is not None and not router.guide.covers(LineString(pts)):
                continue
            if all(router._line_clear(a,b,net,layer,width) for a,b in zip(pts,pts[1:])):
                yield pts
    direct=list(options(points[0],points[-1]))
    if direct:
        return min(direct,key=lambda p:(len(p),sum(dist(a,b) for a,b in zip(p,p[1:]))))
    states=[{} for _ in points]
    states[0][None]=((0,0,0.),None,None)
    for target in range(1,len(points)):
        for source in range(target):
            if not states[source]:
                continue
            for pts in options(points[source],points[target]):
                first,last = _heading(*pts[:2]),_heading(*pts[-2:])
                length=sum(dist(a,b) for a,b in zip(pts,pts[1:]))
                for heading,(cost,_,_) in states[source].items():
                    bend = heading is not None and _turn(heading,first)>.02
                    reversal = heading is not None and _turn(heading,first)>90.05
                    value=(cost[0]+int(reversal),cost[1]+len(pts)-2+int(bend),cost[2]+length)
                    if last not in states[target] or value<states[target][last][0]:
                        states[target][last]=(value,(source,heading),pts[1:])
    if not states[-1]:
        return points
    index = len(points)-1
    heading=min(states[index],key=lambda h:states[index][h][0])
    sections=[]
    while index:
        _,(index,heading),tail=states[index][heading]
        sections.append(tail)
    return compact([points[0],*(p for section in reversed(sections) for p in section)])


def board_style(board):
    """Count actual direction changes along degree-two runs across native object boundaries."""
    buckets=defaultdict(list)
    tuned=0
    for f in board.features:
        if f.kind!='track' or not f.layers:
            continue
        if f.label=='等长调谐':
            tuned+=1
            continue
        for g in f.geometry:
            for path in g.contours:
                a=path.start
                for seg in path.segments:
                    b=seg[-2:] if len(seg)==6 else seg[:2]
                    if len(seg)==2 and dist(a,b)>.000005:
                        buckets[(f.net,f.layers[0],g.width_mm)].append((a,b))
                    a=b
    totals=dict(bends=0,bends_over_direct=0,stair_steps=0,repeating_stairs=0,short_jogs=0,reversals=0,length_mm=0.,runs=0,tuning_tracks=tuned)
    for (_,_,width),edges in buckets.items():
        adjacency=defaultdict(list)
        keys=lambda p:(round(p[0],5),round(p[1],5))
        for i,(a,b) in enumerate(edges):
            adjacency[keys(a)].append(i)
            adjacency[keys(b)].append(i)
        visited=set()
        for start in sorted(adjacency,key=lambda n:len(adjacency[n])==2):
            for idx in adjacency[start]:
                if idx in visited:
                    continue
                cursor=start
                run=[start]
                while idx not in visited:
                    visited.add(idx)
                    a,b=map(keys,edges[idx])
                    cursor=b if cursor==a else a
                    run.append(cursor)
                    if len(adjacency[cursor])!=2:
                        break
                    idx=next((i for i in adjacency[cursor] if i not in visited),idx)
                for k,v in characterize(run,width).items():
                    totals[k]+=v
                totals['runs']+=1
    return totals
