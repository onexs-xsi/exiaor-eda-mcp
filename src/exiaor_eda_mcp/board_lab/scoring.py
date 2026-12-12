"""Five-dimension quality score over locally measured PCB geometry."""
from collections import Counter, defaultdict
from itertools import combinations
from math import atan2, ceil, degrees, dist
from statistics import mean

from shapely import STRtree
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from .planes import reference_coverage

from .calibration import CONNECTIVITY_DIAGNOSTICS
from .constraints import BoardRules
from .layout import finite_number
from .routing import corridor
from .spatial import CONTACT_MM, Components, centerlines

DIMENSIONS = {
    'dfm': '电气合规与 DFM', 'placement': '布局', 'routing': '布线',
    'signal_power': '信号与电源', 'assembly': '装配与协作',
}
PRESETS = {
    'general': (25,25,20,20,10), 'power': (32,22,14,24,8),
    'highspeed': (20,20,18,34,8), 'compact': (22,30,26,12,10),
}
METRICS = {
    'dfm': (
        ('clearance','间距安全裕量'), ('drill','孔环与钻孔间距'),
        ('acid_angles','锐角走线'), ('silkscreen','丝印压盘与板边'),
    ),
    'placement': (
        ('hpwl','半周线长'), ('cohesion','模块内聚'), ('decoupling','去耦距离'),
        ('rat_crossings','飞线交叉'), ('alignment','排列与极性'), ('thermal_spacing','热源间距'),
    ),
    'routing': (
        ('detour','走线绕行比'), ('via_usage','过孔与换层率'),
        ('clean_routing','干净利落'), ('corner_regularity','拐角规整度'), ('bus_parallelism','总线平行度'),
    ),
    'signal_power': (
        ('reference_plane','参考层连续性'), ('differential_pair','差分对间距和等长'),
        ('crosstalk','高速线 3W 间距'), ('power_loop','电源线宽和回路面积'),
    ),
    'assembly': (
        ('guide_usage','引导走廊遵循'), ('access','连接器朝向及测试点可达性'), ('congestion','局部拥塞'),
    ),
}
_MANUFACTURING = {
    'copper_clearance','track_width_min','track_width_max','annular_ring',
    'drill_clearance','copper_board_edge','copper_keepout','protected_copper',
    'board_outline_slot_clearance','poured_board_edge',
}
_PHYSICAL = {'component_overlap','component_board_edge','component_drill_overlap','component_keepout'}


def _clip(value):
    return min(100, max(0, value))


def _metric(value, score, unit, reason=None):
    state = 'missing' if score is None else 'partial' if reason else 'measured'
    return {'value':value,'score':round(_clip(score),2) if score is not None else None,
            'unit':unit,'state':state,'reason':reason}


def _missing(reason):
    return _metric(None,None,None,reason)


def _points(board):
    return {f.id:f.anchor_mm for f in board.features if f.anchor_mm is not None}


def _net_points(board):
    points = _points(board)
    return {row.name:[points[uid] for uid in row.pad_ids if uid in points] for row in board.nets}


def _span(points):
    if len(points)<2:
        return 0
    x,y=zip(*points,strict=True)
    return max(x)-min(x)+max(y)-min(y)


def _mst_manhattan(points):
    tree=Components(len(points))
    edges=sorted((abs(a[0]-b[0])+abs(a[1]-b[1]),i,j)
                 for i,a in enumerate(points) for j,b in enumerate(points) if j>i)
    return sum(length for length,i,j in edges if tree.join(i,j))


def _relative(actual, base):
    return 100*(base/max(actual,base)) if max(actual,base)>0 else 100


def _junctions(tracks):
    ends = defaultdict(list)
    for f,line in tracks:
        coords=list(line.coords)
        for p,q in ((coords[0],coords[1]),(coords[-1],coords[-2])):
            key=(*f.layers, f.net,*(round(v/CONTACT_MM) for v in p))
            if p!=q:
                ends[key].append(degrees(atan2(q[1]-p[1],q[0]-p[0]))%360)
    return [min(turn,360-turn) for dirs in ends.values() for a,b in combinations(dirs,2)
            if (turn:=abs(a-b))>1e-5]


def _group_spans(ctx, name, points):
    return [_span([points[uid] for uid in group if uid in points])
            for group in ctx.get(name,()) if len(group)>=2 and all(uid in points for uid in group)]


def _detailed_placement(spatial, baseline, ctx):
    b=spatial.board
    original, candidate = _net_points(baseline), _net_points(b)
    base_hpwl, total_hpwl = (sum(map(_span, rows.values())) for rows in (original,candidate))
    points, base_points = _points(b),_points(baseline)
    groups, base_groups = (_group_spans(ctx,'modules',rows) for rows in (points,base_points))
    distances = [dist(points[a],points[b]) for a,b in ctx.get('decoupling_pads',()) if a in points and b in points]
    angles=[]
    axes=[]
    for group in ctx.get('alignment_groups',()):
        rows=[spatial.features[uid] for uid in group if uid in spatial.features and uid in points]
        if len(rows)>=2:
            xs,ys=zip(*(r.anchor_mm for r in rows),strict=True)
            axes.append(min(max(xs)-min(xs),max(ys)-min(ys)))
            angles.extend(min((a.rotation_deg-b.rotation_deg)%360,(b.rotation_deg-a.rotation_deg)%360)
                          for a,b in combinations(rows,2))
    sources=[points[uid] for uid in ctx.get('heat_sources',()) if uid in points]
    thermal_gap = min((dist(a,b) for a,b in combinations(sources,2)),default=None)
    requested_gap = ctx.get('heat_spacing_mm')
    return {
        'hpwl':_metric(total_hpwl,_relative(total_hpwl,base_hpwl),'mm') if any(len(p)>1 for p in candidate.values())
                else _missing('候选缺少多端网络。'),
        'cohesion':_metric(sum(groups),_relative(sum(groups),sum(base_groups)),'mm') if groups and len(groups)==len(base_groups)
                   else _missing('需要模块成员。'),
        'decoupling':_metric(mean(distances),mean(100*min(1,3/d) if d else 100 for d in distances),'mm')
                     if distances else _missing('需要去耦焊盘与电源引脚对应关系。'),
        'alignment':_metric({'axis_spread_mm':mean(axes),'polarity_delta_deg':mean(angles)},
                            mean(100/(1+v) for v in axes)*max(0,1-mean(angles)/180),None)
                    if axes and angles else _missing('需要已声明排列及极性预期的器件分组。'),
        'thermal_spacing':_metric(thermal_gap,100*thermal_gap/finite_number(requested_gap,'热源间距目标'),'mm',
                                  '几何间距代理。')
                          if thermal_gap is not None and requested_gap and requested_gap>0
                          else _missing('需要热源及最小目标间距。'),
    }


def _route_metrics(spatial, baseline, tracks, junctions, ctx):
    length = sum(line.length for _,line in tracks)
    points = _net_points(spatial.board)
    routed = {f.net for f,_ in tracks}
    lower = sum(_mst_manhattan(p) for net,p in points.items() if net in routed)
    vias = Counter(f.net for f in spatial.board.features if f.kind=='via')
    original = sum(f.kind=='via' for f in baseline.features)
    regular = sum(abs(a/45-round(a/45))<.01 for a in junctions)
    directions=defaultdict(list)
    for f,line in tracks:
        a,b=line.coords[0],line.coords[-1]
        directions[f.net].append((line.length,degrees(atan2(b[1]-a[1],b[0]-a[0]))%180))
    bus = []
    for group in ctx.get('buses',()):
        angles=[max(directions[net])[1] for net in group if directions.get(net)]
        bus.extend(min(abs(a-b),180-abs(a-b)) for a,b in combinations(angles,2))
    return {
        'detour':_metric(length/lower,100*1.05/max(1.05,length/lower),'×') if lower else _missing('缺少布通网络的线长基准。'),
        'via_usage':_metric({'total':sum(vias.values()),'per_routed_net':sum(vias.values())/len(routed)},
                            _relative(sum(vias.values()),original),None) if routed else _missing('暂无走线。'),
        'corner_regularity':_metric({'regular':regular,'total':len(junctions)},100*regular/max(1,len(junctions))
                                    if junctions else 100,None) if tracks else _missing('暂无走线。'),
        'bus_parallelism':_metric(mean(bus),100*(1-mean(bus)/90),'°') if bus else _missing('需要总线网络分组。'),
    }


def _signal_metrics(spatial, tracks, report, ctx):
    b=spatial.board
    rules=BoardRules(b)
    highspeed=set(ctx.get('highspeed_nets',()))
    reference=ctx.get('reference_net')
    gaps=[]
    for f,line in tracks:
        if f.net not in highspeed:
            continue
        layer=f.layers[0]
        width=max(g.width_mm for g in f.geometry)
        land=spatial.regions.get(f.id)
        if width>0 and land is not None:
            for index in spatial.nearby(layer,land,3*width):
                other=spatial.copper[index]
                if (other.feature.kind=='track' and other.feature.net and other.feature.net!=f.net
                        and not any({f.net,other.feature.net}<=set(pair) for pair in b.rules.get('differential_pairs',{}).values())):
                    gaps.append(land.distance(other.shape)/(3*width))
    planes = reference_coverage(spatial, tracks, reference, highspeed) if reference and highspeed else []
    known = [row for row in planes if row['has_captured_reference']]
    total = sum(row['route_mm']-row['unavailable_mm'] for row in known)
    if total > 1e-9:
        covered = sum(row['single_island_mm'] for row in known)
        ref_score = _metric(covered/total,100*covered/total,'比率','实际参考铜皮的单岛覆盖。缺少实填的线段单列。')
        ref_score['layers'] = planes
    else:
        ref_score = _missing('需要高速网与相邻层的实填参考铜皮。')
        if planes:
            ref_score['layers'] = planes
    current_pairs=set(b.rules.get('differential_pairs',{}))
    lengths=Counter()
    for f,line in tracks:
        lengths[f.net]+=line.length
    pair_gaps={r.rule for r in report.findings if r.code=='differential_gap'}
    pair_lengths={r.rule for r in report.findings if r.code=='differential_length'}
    from .signal_paths import signal_path
    evaluated=set()
    for key,members in b.rules.get('differential_pairs',{}).items():
        if len(members)!=2 or not all(lengths[n]>0 for n in members):
            continue
        preset = rules.net_rules.get(members[0],{}).get('differential_preset')
        if not b.rules.get('differential_presets',{}).get(preset):
            continue
        try:
            for net in members:
                signal_path(spatial,net)
        except ValueError:
            continue
        evaluated.add(key)
    power=set(ctx.get('power_nets',()))
    width_ratios=[g.width_mm/width['preferred_mm'] for f,_ in tracks if f.net in power
                  and (width:=rules.layer(f.net,f.layers[0]).get('track_width')) and width['preferred_mm']>0
                  for g in f.geometry]
    loops=[Polygon(points).area for points in ctx.get('power_loops',()) if len(points)>=3]
    loop_target=ctx.get('power_loop_target_mm2')
    loop_score=min(100,100*loop_target/max(loops)) if loops and max(loops)>0 and loop_target and loop_target>0 else None
    width_score=100*mean(min(1,r) for r in width_ratios) if width_ratios else None
    power_samples=[value for value in (width_score,loop_score) if value is not None]
    return {
        'reference_plane':ref_score,
        'differential_pair':_metric({'pairs':len(evaluated),'spacing_warnings':len(evaluated & pair_gaps),
                                     'length_warnings':len(evaluated & pair_lengths)},
                                    100*(1-len(evaluated & (pair_gaps|pair_lengths))/len(evaluated)),None,
                                    '使用已知的官方最小间距与长度容差。' if evaluated!=current_pairs else None)
                            if evaluated else _missing('缺少已布差分对或配对规则。'),
        'crosstalk':_metric(min(gaps) if gaps else 1,100*mean(gaps) if gaps else 100,'×')
                    if any(f.net in highspeed for f,_ in tracks) else _missing('需要标注高速或时钟网络。'),
        'power_loop':_metric({'minimum_width_ratio':min(width_ratios,default=None),'max_loop_mm2':max(loops,default=None)},
                             mean(power_samples),None,'电源线宽与回路面积的输入未齐全。' if len(power_samples)<2 else None)
                     if power_samples else _missing('需要电源网或显式供回流回路。'),
    }


def _assembly(spatial, tracks, ctx):
    guides = {net:corridor(spec['points_mm'],spec['width_mm']) for net,spec in ctx.get('guides',{}).items()}
    inside,total=0,0
    for f,line in tracks:
        if f.net in guides:
            inside+=guides[f.net].intersection(line).length
            total+=line.length
    accesses=[]
    for uid,value in ctx.get('connectors',{}).items():
        f=spatial.features.get(uid)
        if f is None or f.anchor_mm is None or spatial.outline.is_empty:
            continue
        at=Point(f.anchor_mm)
        edge=spatial.outline.boundary
        target=edge.interpolate(edge.project(at))
        bearing=degrees(atan2(target.y-at.y,target.x-at.x))
        angle=abs((f.rotation_deg+finite_number(value,'接口方向')-bearing+180)%360-180)
        accesses.append(100*max(0,1-angle/90)*min(1,2/max(at.distance(edge),1e-5)))
    for uid in ctx.get('test_pads',()):
        f=spatial.features.get(uid)
        if f is not None and f.kind=='pad' and f.anchor_mm is not None:
            occluded=any(part.kind=='component' and f.owner_id!=part.id and set(f.layers).intersection(part.layers)
                         and spatial.regions[part.id].covers(Point(f.anchor_mm)) for part in spatial.features.values()
                         if part.id in spatial.regions)
            accesses.append(0 if occluded else 100)
    peak=None
    outline=spatial.outline
    if not outline.is_empty:
        x1,y1,x2,y2=outline.bounds
        step=max(2,(x2-x1)/40,(y2-y1)/40)
        for layer in spatial.layers:
            shapes=[c.shape for c in spatial.copper if c.layer==layer and c.feature.kind in ('pad','track','via')]
            index=STRtree(shapes)
            for i in range(ceil((x2-x1)/step)):
                for j in range(ceil((y2-y1)/step)):
                    cell=box(x1+i*step,y1+j*step,min(x2,x1+(i+1)*step),min(y2,y1+(j+1)*step)).intersection(outline)
                    if cell.area<step*step/4:
                        continue
                    pieces=[shapes[int(k)].intersection(cell) for k in index.query(cell,predicate='intersects')]
                    peak=max(peak or 0,unary_union(pieces).area/cell.area)
    return {
        'guide_usage':_metric(inside/total,100*inside/total,'比率') if total else _missing('需要定义走廊并布通对应网络。'),
        'access':_metric(mean(accesses),mean(accesses),'%') if accesses else _missing('需要接口方向或测试点标记。'),
        'congestion':_metric(peak,100*min(1,.75/peak) if peak else 100,'比率') if peak is not None
                     else _missing('缺少可测量的板框网格。'),
    }


def _drill_metric(spatial, checks):
    holes=tuple(spatial.holes.values())
    if not holes:
        return _missing('暂无钻孔可测。')
    rings=[hole.distance(spatial.regions[uid].boundary) if spatial.regions[uid].covers(hole) else 0
           for uid,hole in spatial.holes.items()
           if spatial.features[uid].plated is True and uid in spatial.regions]
    gap=min((a.distance(b) for a,b in combinations(holes,2)),default=None)
    problems=checks['annular_ring']+checks['drill_clearance']
    return _metric({'minimum_ring_mm':min(rings,default=None),'minimum_hole_gap_mm':gap,'findings':problems},
                   100/(1+problems),None,'裕量以可取得的规则门限为准。')


def score_board(spatial, report, *, baseline=None, preset='general', weights=None, context=None):
    if preset not in PRESETS:
        raise ValueError('未知评分场景')
    basis = tuple(weights) if weights is not None else PRESETS[preset]
    if len(basis)!=len(DIMENSIONS):
        raise ValueError('需要 5 个维度权重')
    basis = tuple(finite_number(v,'权重') for v in basis)
    if min(basis)<0 or not sum(basis)>0:
        raise ValueError('权重须非负且至少一项为正')
    ctx = context or {}
    checks=Counter(row.code for row in report.findings)
    board=spatial.board
    tracks=[(f,line) for f in board.features if f.kind=='track' for line in centerlines(f) if line.length>0]
    junctions=_junctions(tracks)
    sharp=sum(a<89.95 for a in junctions)
    wires=[LineString((w['start_mm'],w['end_mm'])) for w in report.ratlines]
    wire_tree=STRtree(wires)
    crosses=sum(i<int(j) for i,line in enumerate(wires) for j in wire_tree.query(line,predicate='crosses'))
    margins = [m.ratio for m in report.margins]
    silk = any(f.kind in ('artwork','fill','text') and f.id in spatial.regions
               and set(f.layers).intersection(('silk-top','silk-bottom')) for f in board.features)
    from ..pcb_trace_style import board_style
    style = board_style(board)
    defects = 3*style['stair_steps'] + 2*style['short_jogs'] + 4*style['reversals'] + .25*style['bends_over_direct']
    density = defects / max(1,style['runs'])
    metrics={
        'clean_routing':_metric(style,100/(1+density),'处')
                        if style['runs'] else _missing('缺少可评分的普通直线走线。'),
        'clearance':_metric(min(margins,default=1.3),mean(100*min(1,v/1.3) for v in margins) if margins else 100,'×')
                    if spatial.copper and board.rules.get('state')=='available' else _missing('需要完整的官方间距规则。'),
        'drill':_drill_metric(spatial,checks),
        'acid_angles':_metric(sharp,100/(1+sharp/max(1,len(junctions))),'处') if tracks else _missing('暂无走线。'),
        'silkscreen':_metric(checks['silkscreen_pad']+checks['silkscreen_edge'],
                             100/(1+checks['silkscreen_pad']+checks['silkscreen_edge']),'处')
                     if silk else _missing('缺少可测量的丝印图形。'),
        'rat_crossings':_metric(crosses,100/(1+crosses/max(1,len(wires))),'处'),
        **_detailed_placement(spatial,baseline or board,ctx),
        **_route_metrics(spatial,baseline or board,tracks,junctions,ctx),
        **_signal_metrics(spatial,tracks,report,ctx),
        **_assembly(spatial,tracks,ctx),
    }
    results=[]
    for (dimension,label),weight in zip(DIMENSIONS.items(),basis,strict=True):
        rows=[{'id':key,'label':name,**metrics[key]} for key,name in METRICS[dimension]]
        measured=[r['score'] for r in rows if r['score'] is not None]
        results.append({'id':dimension,'label':label,'weight':weight/sum(basis),'metrics':rows,
                        'score':round(mean(measured),2) if measured else None,'measured':len(measured)})
    present=[d for d in results if d['score'] is not None and d['weight']>0]
    weight=sum(d['weight'] for d in present)
    raw=round(sum(d['weight']*d['score'] for d in present)/weight,2) if weight else None
    gates={'short':checks['short'],'open':sum(checks[code] for code in ('open', *CONNECTIVITY_DIAGNOSTICS)),
           'manufacturing':sum(checks[code] for code in _MANUFACTURING),
           'physical':sum(checks[code] for code in _PHYSICAL),'locked':checks['locked_component_changed']}
    vetoed=any(gates.values())
    missing=sum(m['state']!='measured' for m in metrics.values())
    return {'preset':preset,'score':min(59,raw) if vetoed and raw is not None else raw,'raw_score':raw,
            'state':'vetoed' if vetoed else 'partial' if missing else 'measured',
            'vetoed':vetoed,'gates':gates,'dimensions':results,'complete_metrics':sum(map(len,METRICS.values()))-missing,'total_metrics':sum(map(len,METRICS.values())),
            'weighted_coverage':round(sum(d['weight']*sum(r['state']=='measured' for r in d['metrics'])/len(d['metrics'])
                                          for d in results),4),
            'route_length_mm':round(sum(line.length for _,line in tracks),6),
            'via_count':sum(f.kind=='via' for f in board.features)}


def compare_scores(base, candidate):
    delta = candidate['score']-base['score'] if None not in (base['score'],candidate['score']) else None
    diagnostic = candidate['raw_score']-base['raw_score'] if None not in (base['raw_score'],candidate['raw_score']) else None
    return {'score_delta':round(delta,2) if delta is not None else None,
            'uncapped_delta':round(diagnostic,2) if diagnostic is not None else None,
            'via_delta':candidate['via_count']-base['via_count'],
            'track_length_delta_mm':round(candidate['route_length_mm']-base['route_length_mm'],6),
            'gate_deltas':{k:candidate['gates'][k]-v for k,v in base['gates'].items()}}
