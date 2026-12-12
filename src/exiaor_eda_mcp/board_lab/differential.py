"""Route both members on the two sides of one clearance-checked spine."""
from dataclasses import replace
from math import dist
from time import monotonic

from shapely.geometry import LineString, Point

from ..pcb_router import Router
from .constraints import BoardRules
from .layout import finite_number
from .manufacturing import ROUTED_EDGE_MM, TRACE_MM, profile_enabled
from .routing import _new_copper, _obstacles, _physical_layers, _via_spec, corridor
from .signal_paths import pads_for, signal_path
from .signal_tuning import QUANTUM_ERROR, _patterns, checked_candidate, minimum_pair_gap, select_group
from .spatial import BoardGeometry


def _unit(a,b):
    length = dist(a,b)
    if length <= QUANTUM_ERROR:
        raise ValueError('差分端口方向不明确')
    return (b[0]-a[0])/length, (b[1]-a[1])/length


def _mid(a,b):
    return (a[0]+b[0])/2, (a[1]+b[1])/2


def _move(p,u,d):
    return p[0]+u[0]*d, p[1]+u[1]*d


def _pair_rules(board, nets, layer, gap, skew, width, fabrication, port_pitch=None):
    rules = BoardRules(board)
    lows, highs, preferred, gaps, skews = [], [], [], [], []
    for net in nets:
        policy = rules.net_rules.get(net,{})
        track = rules.layer(net,layer).get('track_width')
        if not policy.get('routing_enabled') or not track:
            raise ValueError('成员网络未启用该层布线')
        widths = [track]
        preset = (board.rules.get('differential_presets') or {}).get(policy.get('differential_preset'),{}).get(layer)
        if preset:
            widths.append(preset['track_width'])
            gaps.extend(preset['clearances_mm'])
            skews.append(preset['length_tolerance_mm'])
        for item in widths:
            lows.append(item['minimum_mm'])
            highs.append(item['maximum_mm'])
            preferred.append(item['preferred_mm'])
    minimum = max(lows + ([TRACE_MM] if fabrication else []))
    maximum = min(highs)
    automatic_width = width is None
    width = min(maximum,max(minimum,max(preferred))) if automatic_width else finite_number(width,'差分线宽')
    if not minimum <= width <= maximum:
        raise ValueError('差分线宽与工程或制板约束冲突')
    if (gap is None and not gaps) or (skew is None and not skews):
        raise ValueError('缺少差分间距或长度容差，请补充参数')
    required = max(rules.clearance('trackToTrack',layer,*nets) or 0, min(gaps, default=0),
                   TRACE_MM if fabrication else 0)
    gap = max(required, max(gaps)) if gap is None else finite_number(gap,'差分铜边间距')
    skew = min(skews) if skew is None else finite_number(skew,'差分长度容差')
    if gap <= 0 or gap < required or skew < 0 or skews and skew > min(skews):
        raise ValueError('请求的铜边间距或长度容差与工程约束冲突')
    if port_pitch is not None:
        if automatic_width:
            width = min(width,port_pitch-gap)
            if minimum-1e-12 <= width < minimum:
                width = minimum
        if width < minimum or width+gap > port_pitch+QUANTUM_ERROR:
            raise ValueError('端口焊盘节距无法同时容纳合法线宽和所需铜边间距')
    return width, gap, skew


def _ports(spatial, nets):
    left, right = (pads_for(spatial,n) for n in nets)
    def rank(pads):
        matched = sum(bool(a.owner_id and a.owner_id == b.owner_id) for a,b in zip(left,pads))
        return -matched, sum(dist(a.anchor_mm,b.anchor_mm) for a,b in zip(left,pads))
    right = min((right,list(reversed(right))),key=rank)
    return list(zip(left,right,strict=True))


def _offsets(spine, pitch, entry):
    variants = []
    for delta in (pitch/2,-pitch/2):
        side = spine.offset_curve(delta,join_style='mitre')
        if side.geom_type != 'LineString' or side.is_empty or not side.is_simple:
            raise ValueError('转角空间不足以保持成对走线')
        pts = list(side.coords)
        if dist(pts[-1],spine.coords[0]) < dist(pts[0],spine.coords[0]):
            pts.reverse()
        variants.append(pts)
    if dist(variants[0][0],entry[0].anchor_mm) > dist(variants[1][0],entry[0].anchor_mm):
        variants.reverse()
    return variants


def _spines(spatial, nets, layer, ends, width, pitch, guide_area, step, deadline, fabrication):
    native = _physical_layers(spatial.layers)
    rules = BoardRules(spatial.board)
    footprint = width+pitch
    min_edge = [rules.edge('track',layer,n) for n in nets]
    if any(e is None for e in min_edge):
        raise ValueError('缺少差分板边约束')
    obstacles = [o for n in nets for o in _obstacles(spatial,rules,n,native,fabrication=fabrication)
                 if o['net'] not in nets]
    x,y,r,t = spatial.outline.bounds
    number = native[layer]
    router = Router([],obstacles,dict(x_mm=x,y_mm=y,width_mm=r-x,height_mm=t-y),
                    (number,),step,outline=spatial.outline,guide=guide_area,
                    width_limits=(footprint,footprint),edge_clearance=max(*min_edge,ROUTED_EDGE_MM if fabrication else 0))
    a,b = ends
    # Try both octilinear options. A legal center spine is not sufficient to accept its offsets.
    seen = set()
    for elbow in router._elbows(a,b):
        points = tuple(dict.fromkeys((a,elbow,b)))
        if len(points)<2 or points in seen:
            continue
        seen.add(points)
        line = LineString(points)
        if (guide_area is None or guide_area.covers(line)) and router.trace_clear(line.buffer(footprint/2),None,number):
            yield line
    remaining = deadline-monotonic()
    if remaining <= 0:
        return
    terminals = [dict(x=p[0],y=p[1],layer=number) for p in ends]
    result,_ = router.route_pair(*terminals,'__signal_pair_spine__',footprint,(number,),False,remaining)
    if result and result[0]:
        pts = (tuple(result[0][0]['start_mm']),*(tuple(r['end_mm']) for r in result[0]))
        if pts not in seen:
            yield LineString(pts)


def differential_route(board, nets, *, group=None, gap_mm=None, tolerance_mm=None, width_mm=None, layers=None,
                       guide=None, guide_width_mm=1, step_mm=.075, timeout_s=30, allow_vias=True,
                       max_uncoupled_mm=None, manufacturing_profile=None, via_override=None, cancelled=None):
    group,nets = select_group(board,'differential_pairs',group,nets)
    if len(nets)!=2:
        raise ValueError('差分对需要两个成员')
    for name,members in (board.rules.get('differential_pairs') or {}).items():
        if set(nets)&set(members) and set(nets)!=set(members):
            raise ValueError(f'所选网络与工程差分对 {name} 冲突')
    spatial = BoardGeometry(board)
    spatial.require_editable_copper()
    ports = _ports(spatial,nets)
    if any(f.net in nets and f.kind in ('track','via','fill','poured') for f in board.features):
        raise ValueError('差分成员已有铜形；请先在新候选中清理需重新成对布线的路径')
    allowed = tuple(dict.fromkeys(layers or spatial.layers))
    if not set(allowed) <= set(spatial.layers):
        raise ValueError('差分布线层不在当前板上')
    seconds,step = finite_number(timeout_s,'搜索时限'),finite_number(step_mm,'网格尺寸')
    uncoupled = None if max_uncoupled_mm is None else finite_number(max_uncoupled_mm,'未耦合长度上限')
    if seconds<=0 or step<=0 or uncoupled is not None and uncoupled<0:
        raise ValueError('检查步长、时限及未耦合长度')
    guard = corridor(guide,guide_width_mm) if guide else None
    fabrication = profile_enabled(manufacturing_profile)
    rules = BoardRules(board)
    centers = [_mid(a.anchor_mm,b.anchor_mm) for a,b in ports]
    axis = _unit(*centers)
    directions = [axis,(-axis[0],-axis[1])]
    faces = [set(a.layers)&set(b.layers)&set(allowed) for a,b in ports]
    if not all(faces):
        raise ValueError('同一端口的两个焊盘需要共用一个允许的引出层')
    ordered = sorted(allowed,key=lambda layer:sum(layer not in face for face in faces))
    deadline = monotonic()+seconds
    last = '没有同时容纳两条走线的通道'
    for layer in ordered:
        if monotonic() >= deadline or cancelled and cancelled():
            break
        try:
            width,gap,skew = _pair_rules(board,nets,layer,gap_mm,tolerance_mm,width_mm,fabrication,
                                         min(dist(a.anchor_mm,b.anchor_mm) for a,b in ports))
            pitch = width+gap
            access = [layer if layer in face else next(l for l in allowed if l in face) for face in faces]
            transition = [l!=layer for l in access]
            if any(transition) and not allow_vias:
                raise ValueError('两端需要成对换层')
            for access_layer in set(access)-{layer}:
                _,_,access_skew = _pair_rules(board,nets,access_layer,gap,skew,width,fabrication)
                skew = min(skew,access_skew)
            vias, via_ports = [], [None,None]
            offsets = []
            if any(transition):
                specs = [_via_spec(rules,n,spatial.layers,via_override) for n in nets]
                if not all(specs):
                    raise ValueError('成对换层缺少通孔尺寸或板边规则')
            for i,(a,b) in enumerate(ports):
                pad_pitch = dist(a.anchor_mm,b.anchor_mm)
                lead = max(width, abs(pad_pitch-pitch))
                if transition[i]:
                    via_pitch = max(pitch, max(s[0] for s in specs) +
                                    max(rules.clearance('viaToVia',l,*nets) or 0 for l in spatial.layers),
                                    max(s[1] for s in specs)+(rules.hole_gap or 0))
                    lead += max(s[0] for s in specs)+max(pad_pitch,via_pitch)
                    mid = _move(centers[i],directions[i],lead)
                    left = (-axis[1],axis[0])
                    if dist(_move(centers[i],left,via_pitch/2),a.anchor_mm)>dist(_move(centers[i],left,-via_pitch/2),a.anchor_mm):
                        left=(-left[0],-left[1])
                    via_ports[i] = [_move(mid,left,via_pitch/2),_move(mid,left,-via_pitch/2)]
                    for n,xy,spec in zip(nets,via_ports[i],specs,strict=True):
                        vias.append(dict(net=n,x_mm=xy[0],y_mm=xy[1],diameter_mm=spec[0],hole_mm=spec[1]))
                    lead += via_pitch+abs(via_pitch-pitch)
                offsets.append(lead)
            if sum(offsets)>=dist(*centers):
                raise ValueError('扇出或成对过孔占用的空间超过两端距离')
            ends = [_move(p,d,offset) for p,d,offset in zip(centers,directions,offsets,strict=True)]
            for spine in _spines(spatial,nets,layer,ends,width,pitch,guard,step,deadline,fabrication):
                if cancelled and cancelled():
                    break
                sides = _offsets(spine,pitch,ports[0])
                gap_measured = LineString(sides[0]).distance(LineString(sides[1]))-width
                if abs(gap_measured-gap)>QUANTUM_ERROR:
                    last = '差分干线无法保持指定铜边间距'
                    continue
                rows, breakouts = [], []
                for idx,(net,side) in enumerate(zip(nets,sides,strict=True)):
                    for a,b in zip(side,side[1:]):
                        rows.append(dict(net=net,layer=layer,start_mm=a,end_mm=b,width_mm=width))
                    branch = []
                    for i,tip in enumerate((side[0],side[-1])):
                        pad = ports[i][idx].anchor_mm
                        points = [(pad,tip,layer)] if not transition[i] else [
                            (pad,via_ports[i][idx],access[i]),(via_ports[i][idx],tip,layer)]
                        branch.extend(dict(net=net,layer=l,start_mm=a,end_mm=b,width_mm=width)
                                      for a,b,l in points if dist(a,b)>QUANTUM_ERROR)
                    breakouts.append(branch)
                def proposals():
                    yield breakouts
                    lengths = [LineString(side).length + sum(dist(r['start_mm'],r['end_mm']) for r in tail)
                               for side,tail in zip(sides,breakouts,strict=True)]
                    delta = abs(lengths[0]-lengths[1])
                    if delta <= skew:
                        return
                    short = int(lengths[1]<lengths[0])
                    for j,row in enumerate(breakouts[short]):
                        for pts in _patterns(row['start_mm'],row['end_mm'],delta,pitch,None,deadline):
                            tails = [list(t) for t in breakouts]
                            tails[short][j:j+1] = [{**row,'start_mm':a,'end_mm':b} for a,b in zip(pts,pts[1:])]
                            yield tails
                for tails in proposals():
                    if cancelled and cancelled():
                        break
                    raw = [*rows,*tails[0],*tails[1]]
                    loose = [sum(dist(r['start_mm'],r['end_mm']) for r in branch) for branch in tails]
                    if uncoupled is not None and max(loose)>uncoupled+QUANTUM_ERROR:
                        last = '端口扇出的未耦合长度超过上限'
                        continue
                    added = _new_copper(board,raw,vias,{l:l for l in spatial.layers},spatial.layers)
                    trial = BoardGeometry(replace(board,features=(*board.features,*added)))
                    trunks = _new_copper(board,rows,(),{l:l for l in spatial.layers},spatial.layers)
                    trunk_ids = {n:[f.id for f in trunks if f.net==n] for n in nets}
                    from shapely.ops import unary_union
                    copper = [unary_union([trial.regions[uid] for uid in trunk_ids[n]]) for n in nets]
                    measured_gap = copper[0].distance(copper[1])
                    if abs(measured_gap-gap)>2*QUANTUM_ERROR:
                        last = '量化后实际干线铜距超差'
                        continue
                    try:
                        paths = {n:signal_path(trial,n) for n in nets}
                        spread = abs(paths[nets[0]]['length_mm']-paths[nets[1]]['length_mm'])
                        if spread > skew+QUANTUM_ERROR:
                            raise ValueError('两根实际路径的长度差超出容差')
                        minimum_gap = minimum_pair_gap(trial,nets)
                        if minimum_gap is None or minimum_gap+2*QUANTUM_ERROR < gap:
                            raise ValueError('差分扇出或调谐段的实测铜边净距不足')
                        checked_candidate(spatial,trial,manufacturing_profile)
                    except ValueError as error:
                        last = str(error)
                        continue
                    return trial.board, {'operation':'differential','group':group,'members':list(nets),'paths':paths,
                            'layer':layer,'width_mm':width,'gap_mm':gap,'trunk_gap_mm':measured_gap,'trunk_ids':trunk_ids,
                            'minimum_pair_gap_mm':minimum_gap,
                            'uncoupled_mm':dict(zip(nets,loose)),'max_uncoupled_mm':uncoupled,'spread_mm':spread,
                            'tolerance_mm':skew,'paired_transitions':sum(transition),'added_ids':[f.id for f in added]}
        except ValueError as error:
            last = str(error)
    raise ValueError(f'差分对没有生成合规的成对候选 · {last}')
