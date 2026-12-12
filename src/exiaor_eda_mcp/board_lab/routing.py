"""Bounded CPU routing and rip-up over a local candidate."""
from dataclasses import dataclass, replace
from hashlib import sha256
from math import atan2, degrees, dist, pi, sqrt, tan
from time import monotonic

from shapely import STRtree
from shapely.geometry import LineString, Point, box

from ..pcb_router import Router
from ..pcb_grid_search import native_available
from .constraints import BoardRules, forbids, pair_key
from .ir import Contour, Feature, Geometry, Oval
from .layout import finite_number
from .manufacturing import (
    PAD_TO_TRACE_MM, ROUTED_EDGE_MM, TRACE_MM, VIA_HOLE_GAP_MM, VIA_HOLE_TO_COPPER_MM,
    hole_to_copper_mm, profile_enabled, via_size_allowed,
)
from .pour_preview import clear_around_tracks, eligible_pours, preserves_plane_pads
from ..routing_telemetry import repouring
from .repour import rebuild_scope, repour, split_pads
from .routing_landings import inspect_pad_contacts, landing_area, landing_pairs
from .routing_options import grid_corners, routing_mode, via_dimensions
from .spatial import CURVE_ERROR_MM, LOCAL_ROUTING, BoardGeometry, area, centerlines, connectivity

_QUANTUM_MM = .0254 / 10_000


@dataclass(frozen=True, slots=True)
class SearchEffort:
    per_net_s: float
    window_mm: float
    escapes: int = 2
    pairs: int = 8
    pour_preview: bool = False
    use_copper_landings: bool = False
    via_cost_mm: float = 3.
    layer_costs: dict | None = None
    path_time_s: float = .75
    use_minimum_width: bool = False
    max_joins: int | None = None
    tight_grid: bool = False


def _window(extent, a, b, margin):
    left, bottom = extent['x_mm'], extent['y_mm']
    right, top = left+extent['width_mm'], bottom+extent['height_mm']
    x1, x2 = max(left,min(a[0],b[0])-margin), min(right,max(a[0],b[0])+margin)
    y1, y2 = max(bottom,min(a[1],b[1])-margin), min(top,max(a[1],b[1])+margin)
    return {'x_mm':x1, 'y_mm':y1, 'width_mm':x2-x1, 'height_mm':y2-y1}


def ripup(board, *, net=None, ids=(), bounds_mm=None):
    if not (net or ids or bounds_mm):
        raise ValueError('请指定拆线网络、图元或局部范围')
    box_mm = None
    if bounds_mm is not None:
        if len(bounds_mm) != 4:
            raise ValueError('局部拆线范围需要四个坐标')
        x1, y1, x2, y2 = (finite_number(v, '范围') for v in bounds_mm)
        if x1 >= x2 or y1 >= y2:
            raise ValueError('局部拆线范围无效')
        box_mm = box(x1, y1, x2, y2)
    spatial = BoardGeometry(board) if box_mm is not None else None
    wanted = set(ids)
    removed, kept, locked = [], [], []
    for f in board.features:
        select = (f.kind in ('track', 'via') and (not net or f.net == net)
                  and (not wanted or f.id in wanted))
        shape = spatial.regions.get(f.id) if spatial and select else None
        if select and (box_mm is None or shape is not None and box_mm.covers(shape)):
            if f.locked or f.owner_id:
                locked.append(f.id)
            else:
                removed.append(f.id)
                continue
        kept.append(f)
    if wanted - set(removed) - set(locked):
        raise ValueError('部分图元超出可拆线范围')
    return replace(board, features=tuple(kept)), {'removed_ids': removed, 'retained_locked_ids': locked}


def corridor(points, width_mm):
    width = finite_number(width_mm, '走廊宽度')
    if not isinstance(points, (tuple, list)) or len(points) < 2 or width <= 0:
        raise ValueError('走廊需要至少两点和正的宽度')
    if any(not isinstance(point, (tuple, list)) or len(point) != 2 for point in points):
        raise ValueError('走廊点必须给出二维坐标')
    waypoints = [tuple(finite_number(c, '走廊坐标') for c in point) for point in points]
    guide = LineString(waypoints)
    if guide.length == 0:
        raise ValueError('走廊长度为零')
    return guide.buffer(width / 2)


def _obstacles(spatial, rules, net, native_layers, preview=(), rebuild=(), fabrication=False):
    inner = spatial.layers[1:-1]
    for copper in spatial.copper:
        f, layer = copper.feature, copper.layer
        if f.id in rebuild:
            continue
        conservative = rules.layer(net, layer).get('clearance_mm', rules.maximum_clearance)
        track, via = (rules.pour_clearance(kind, layer, net, f.net) if f.kind == 'poured'
                      else rules.clearance(pair_key(kind, f.kind), layer, net, f.net)
                      for kind in ('track', 'via'))
        obstacle = {'shape': copper.shape, 'layer': native_layers[layer], 'net': f.net,
                    'track_gap': track if track is not None else conservative,
                    'via_gap': via if via is not None else conservative,
                    'drill_keepout': f.kind in ('pad', 'via'), 'protect_solder_land': f.kind in ('pad', 'via'),
                    'via_only': f.id in preview,
                    'round_land': f.kind=='via' or f.kind=='pad' and any(g.oval and
                         abs(g.oval.width_mm-g.oval.height_mm)<.000005 for g in f.geometry)}
        if fabrication:
            obstacle['track_gap'] = max(obstacle['track_gap'], PAD_TO_TRACE_MM if f.kind == 'pad' else TRACE_MM)
            obstacle['via_gap'] = max(obstacle['via_gap'], TRACE_MM)
            if layer in inner or f.kind == 'track':
                obstacle['drill_gap'] = VIA_HOLE_TO_COPPER_MM
        yield obstacle
    for f in spatial.board.features:
        obstacle = f.kind in ('npth', 'keepout', 'protected') or f.id in spatial.unavailable_pour_ids
        if not obstacle or f.id in rebuild or f.id not in spatial.regions:
            continue
        targets = [layer for layer in f.layers if layer in native_layers]
        if f.kind in ('npth', 'protected') and not targets:
            targets = list(native_layers)
        tracks, vias = (forbids(f, kind) or forbids(f, kind, native=True) for kind in ('track', 'via'))
        if tracks or vias:
            for layer in targets:
                fallback = rules.layer(net, layer).get('clearance_mm', rules.maximum_clearance)
                yield {'shape': spatial.regions[f.id], 'net': '', 'layer': native_layers[layer],
                       'track_gap': rules.clearance('trackToProhibitedRegion', layer, net) or fallback,
                       'via_gap': rules.clearance('viaToProhibitedRegion', layer, net) or fallback,
                       'via_only': not tracks, 'trace_only': not vias}
    for uid, hole in spatial.holes.items():
        f = spatial.features[uid]
        if f.kind != 'npth' or rules.hole_gap is not None:
            obstacle = {'shape': hole, 'net': f.net, 'layer': 12, 'via_only': True, 'drill_keepout': True,
                        'via_gap': .002}
            if rules.hole_gap is not None:
                obstacle['drill_gap'] = rules.hole_gap
            if fabrication and f.kind == 'via':
                obstacle['drill_gap'] = max(VIA_HOLE_GAP_MM, obstacle.get('drill_gap', 0.))
            yield obstacle
        if fabrication:
            for layer in f.layers if f.kind == 'via' else spatial.layers:
                if layer not in native_layers:
                    continue
                gap = hole_to_copper_mm(f, layer in inner, 'track')
                if gap is not None:
                    yield {'shape': hole, 'net': f.net, 'layer': native_layers[layer],
                           'track_gap': gap, 'trace_only': True}
            if inner and (gap := hole_to_copper_mm(f, True, 'via')) is not None:
                yield {'shape': hole, 'net': f.net, 'layer': 12, 'via_gap': gap, 'via_only': True}


def _snap(xy):
    return tuple(round(axis / _QUANTUM_MM) * _QUANTUM_MM for axis in xy)


def _trace_geometry(row):
    start, end = _snap(row['start_mm']), _snap(row['end_mm'])
    segment = (*end, row['sweep_deg']) if 'sweep_deg' in row else end
    return Geometry((Contour(start, (segment,)),), width_mm=row['width_mm'])


def _rounded_traces(lines, router, *, mixed=False, vias=()):
    traces = [dict(row) for row in lines]
    result = []
    for index, (left, right) in enumerate(zip(lines, lines[1:])):
        current, following = traces[index:index+2]
        result.append(current)
        if left['layer'] != right['layer'] or left['end_mm'] != right['start_mm']:
            continue
        a, b, c = left['start_mm'], left['end_mm'], right['end_mm']
        if mixed:
            point = Point(b)
            reach = 2 * left['width_mm']
            round_land = any(o.get('round_land') and router.relevant(o,left['layer'])
                             and point.distance(o['shape']) <= reach
                             for o in router._nearby_obstacles(point,reach))
            near_via = any(dist(b,(v['x_mm'],v['y_mm'])) <= v['diameter_mm']/2+reach for v in vias)
            if not (round_land or near_via):
                continue
        incoming, outgoing = dist(a, b), dist(b, c)
        u = tuple((q-p)/incoming for p,q in zip(a,b))
        v = tuple((q-p)/outgoing for p,q in zip(b,c))
        turn = atan2(u[0]*v[1]-u[1]*v[0], u[0]*v[0]+u[1]*v[1])
        if abs(turn) < 1e-6 or abs(turn) > pi-1e-6:
            continue
        fraction = .20 if mixed else .45
        trim = min(fraction*incoming, fraction*outgoing, 3*left['width_mm']*tan(abs(turn)/2))
        for scale in (1., .58, .34, .20):
            length = trim*scale
            begin = [point-direction*length for point,direction in zip(b,u)]
            end = [point+direction*length for point,direction in zip(b,v)]
            if dist(begin, end) < .002:
                break
            arc = {**left, 'start_mm':begin, 'end_mm':end, 'sweep_deg':round(degrees(turn), 8)}
            copper = area(_trace_geometry(arc)).buffer(CURVE_ERROR_MM)
            if router.trace_clear(copper, left['net'], left['layer']):
                current['end_mm'], following['start_mm'] = begin, end
                result.append(arc)
                break
    if traces:
        result.append(traces[-1])
    return result


def _new_copper(board, lines, vias, native, layers):
    additions = {}

    def uid(*geometry):
        key = str((board.source.source_fingerprint, geometry))
        return 'local-' + sha256(key.encode()).hexdigest()[:24]

    for r in lines:
        shape = _trace_geometry(r)
        path = shape.contours[0]
        start, end = path.start, path.segments[0][:2]
        if start == end:
            continue
        layer = native[r['layer']]
        identity = ('track', r['net'], layer, tuple(sorted((start, end))), r['width_mm'])
        if 'sweep_deg' in r:
            identity += (r['sweep_deg'] if start < end else -r['sweep_deg'],)
        key = uid(*identity)
        additions[key] = Feature(key, 'track', (layer,), (shape,),
                                 net=r['net'], provenance=LOCAL_ROUTING)
    for r in vias:
        at = _snap((r['x_mm'], r['y_mm']))
        d, bore = r['diameter_mm'], r['hole_mm']
        key = uid('via', r['net'], at, d, bore)
        land = Geometry(oval=Oval(at, d, d), filled=True)
        hole = Geometry(oval=Oval(at, bore, bore), filled=True)
        additions[key] = Feature(key, 'via', layers, (land,), net=r['net'], anchor_mm=at, hole=hole,
                                 plated=True, provenance=LOCAL_ROUTING)
    original = {f.id for f in board.features}
    return tuple(f for uid, f in additions.items() if uid not in original)


def _quantized_clear(router, added, native):
    vias = []
    minimum_via_distance = max((router.via_diameter + router.via_hole) / 2 + .002,
                               router.via_hole + router.via_hole_gap_mm)
    for f in added:
        if f.kind == 'track':
            shape = f.geometry[0]
            path = shape.contours[0]
            layer = native[f.layers[0]]
            end = path.segments[0]
            if len(end) == 2:
                clear = router._line_clear(path.start, end, f.net, layer, shape.width_mm)
            else:
                clear = router.trace_clear(area(shape).buffer(CURVE_ERROR_MM), f.net, layer)
            if not clear:
                return False
        elif not router.via_clear(*f.anchor_mm, f.net):
            return False
        else:
            if any(dist(f.anchor_mm, previous) < minimum_via_distance for previous in vias):
                return False
            vias.append(f.anchor_mm)
    return True


def _physical_layers(layers):
    middle = tuple(range(15, 45))[:max(0, len(layers) - 2)]
    return dict(zip(layers, (1, *middle, 2)))


def _via_spec(rules, net, layers, override=None):
    policy = rules.net_rules.get(net, {})
    via = policy.get('via') or {}
    diameter, hole = override or (via.get('preferred_diameter_mm'), via.get('preferred_hole_mm'))
    edges = [rules.edge('via', layer, net) for layer in layers]
    if len(layers) < 2 or not (diameter and hole and 0 < hole < diameter and all(edges)):
        return None
    return diameter, hole, max(edges)


def _raster_proposals(spatial, groups, physical, layers, obstacles, extent, step, width, net,
                      via_size, vias_enabled, opts, deadline, cancelled, path_time):
    """Try contact with real copper on each side without committing to pad centres."""
    numbers = tuple(physical[layer] for layer in layers)
    engine = Router([], obstacles, extent, numbers, step, .1524, *via_size, **opts)
    shapes = []
    for group in sorted(groups, key=lambda row: (len(row.pads), row.pads)):
        copper = [spatial.copper[i] for i in group.copper_indices if spatial.copper[i].layer in layers
                  and spatial.copper[i].feature.kind not in ('pad','via')]
        if copper:
            shapes.append([(physical[item.layer], landing_area(item, width)) for item in copper])
    for index, source in enumerate(shapes[:6]):
        remaining = deadline - monotonic()
        if remaining <= 0 or cancelled and cancelled():
            return
        goal = [item for i, group in enumerate(shapes) if i != index for item in group]
        result, reason = engine.route_copper(source, goal, net, width, vias_enabled, min(path_time, remaining),
                                             inside_terminals=True)
        yield engine, result, reason


def _rebuild_obstacles(scope, net, spatial):
    return {pour.boundary_id for pour in scope[0]} | {
        uid for pour in scope[0] if spatial.features[pour.boundary_id].net != net for uid in pour.filled_ids
    }


def add_through_via(board, net, at_mm, *, rebuild_pours=False, manufacturing_profile=None,
                    via_diameter_mm=None, via_hole_mm=None):
    if not isinstance(at_mm, (tuple, list)) or len(at_mm) != 2:
        raise ValueError('请选择通孔的 XY 坐标')
    at = tuple(finite_number(axis, '通孔坐标') for axis in at_mm)
    if type(rebuild_pours) is not bool or not isinstance(net, str) or net not in {row.name for row in board.nets}:
        raise ValueError('请选择有效的通孔网络和重铺选项')
    spatial = BoardGeometry(board)
    spatial.require_editable_copper()
    rules = BoardRules(board)
    fabrication = profile_enabled(manufacturing_profile)
    override = via_dimensions(via_diameter_mm, via_hole_mm, manufacturing_profile)
    spec = _via_spec(rules, net, spatial.layers, override)
    if spec is None:
        raise ValueError('缺少通孔尺寸、铜层或逐层板边净空规则')
    diameter, hole, edge = spec
    if fabrication:
        if not via_size_allowed(diameter, hole):
            raise ValueError('首选通孔尺寸低于制板工艺门限')
        edge = max(edge, ROUTED_EDGE_MM)
    physical = _physical_layers(spatial.layers)
    if not spatial.outline.covers(Point(at)):
        raise ValueError('通孔必须在板内且避开槽区')
    scope = rebuild_scope(spatial) if rebuild_pours else ((), {})
    obstacles = _obstacles(spatial, rules, net, physical, rebuild=_rebuild_obstacles(scope, net, spatial),
                           fabrication=fabrication)
    window = {'x_mm': at[0]-1, 'y_mm': at[1]-1, 'width_mm': 2, 'height_mm': 2}
    engine = Router([], obstacles, window, tuple(physical.values()), via_diameter=diameter, via_hole=hole,
                    outline=spatial.outline, via_edge_clearance=edge, via_hole_gap_mm=rules.hole_gap or 0.)
    added = _new_copper(board, (), [{'net': net, 'x_mm': at[0], 'y_mm': at[1], 'diameter_mm': diameter,
                                    'hole_mm': hole}], {}, spatial.layers)
    result = {'net': net, 'at_mm': list(at), 'layers': spatial.layers, 'diameter_mm': diameter, 'hole_mm': hole,
              'new_vias': len(added), 'added_ids': [item.id for item in added], 'eda_writes': 0}
    if not added:
        return board, result
    if not _quantized_clear(engine, added, physical):
        raise ValueError('通孔位置未满足全铜层净空，或钻孔与焊盘、现有孔、禁布区冲突')
    result['at_mm'] = list(added[0].anchor_mm)
    staged = replace(board, features=(*board.features, *added))
    if scope[0]:
        staged, result['repour'] = repour(BoardGeometry(staged), scope=scope,
                                         manufacturing_profile=manufacturing_profile)
        after = BoardGeometry(staged)
        if split_pads(spatial, after, {spatial.features[p.boundary_id].net for p in scope[0]}):
            raise ValueError('通孔重铺会切断已有平面连通，请换一个位置')
    return staged, result


def route(board, nets, *, corners=45, guide=None, guide_width_mm=1, layers=None,
          width_mm=None, allow_vias=True, rebuild_pours=False, step_mm=.075, timeout_s=8,
          effort=None, progress=None, cancelled=None, manufacturing_profile=None, mode=None,
          via_diameter_mm=None, via_hole_mm=None):
    """Route pad-bearing islands. Each accepted path must reduce the open islands."""
    if not isinstance(nets, (tuple, list)) or not nets or not all(isinstance(net, str) and net for net in nets):
        raise ValueError('请指定待布线网络')
    if type(allow_vias) is not bool or type(rebuild_pours) is not bool:
        raise ValueError('换层和重铺参数须为布尔值')
    mode = routing_mode(mode, corners)
    override = via_dimensions(via_diameter_mm, via_hole_mm, manufacturing_profile)
    step = finite_number(step_mm, '网格尺寸')
    time_limit = finite_number(timeout_s, '布线时限')
    if step <= 0 or time_limit <= 0:
        raise ValueError('请指定正的布线步长与搜索时间')
    wanted = tuple(dict.fromkeys(nets))
    known = {n.name: n for n in board.nets}
    if any(n not in known for n in wanted):
        raise ValueError('布线网络不在候选中')
    rules = BoardRules(board)
    profile_enabled(manufacturing_profile)
    current = BoardGeometry(board)
    current.require_editable_copper()
    available = current.layers
    allowed = tuple(layers or available)
    if not allowed or any(layer not in available for layer in allowed):
        raise ValueError('指定了无效的布线层')
    physical = _physical_layers(available)
    inverse = {value: key for key, value in physical.items()}
    x1, y1, x2, y2 = current.outline.bounds
    extent = {'x_mm': x1, 'y_mm': y1, 'width_mm': x2-x1, 'height_mm': y2-y1}
    guide_area = corridor(guide, guide_width_mm) if guide is not None else None
    deadline = monotonic() + time_limit
    outcomes, all_added, processed, pair_reports = [], [], set(), []
    cleaned = []
    for index, net in enumerate(wanted):
        if net in processed:
            continue
        if effort and (monotonic() >= deadline or cancelled and cancelled()):
            break
        if progress:
            progress({'network':net, 'net_index':index+1, 'net_total':len(wanted)})
        groups = connectivity(current, (net,))[net]
        start_count = len(groups)
        policy = rules.net_rules.get(net, {})
        reason = ''
        pair = known[net].differential_pair or next((g for g,m in (board.rules.get('differential_pairs') or {}).items()
                                                        if net in m), None)
        if pair and start_count>=2:
            from .differential import differential_route
            members = (board.rules.get('differential_pairs') or {}).get(pair,[net])
            before_counts = {n:len(g) for n,g in connectivity(current,members).items()}
            try:
                candidate, detail = differential_route(current.board,[net],group=pair,layers=allowed,guide=guide,
                                    guide_width_mm=guide_width_mm,width_mm=width_mm,step_mm=step,
                                    timeout_s=max(.001,deadline-monotonic()),allow_vias=allow_vias,
                                    via_override=override,manufacturing_profile=manufacturing_profile,cancelled=cancelled)
                current = BoardGeometry(candidate)
                all_added.extend(current.features[uid] for uid in detail['added_ids'])
                pair_reports.append(detail)
                reason = '成对布线及长度核验通过'
            except ValueError as error:
                reason = str(error)
            final = connectivity(current,members)
            outcomes.extend(dict(net=n,initial_islands=before_counts[n],remaining_islands=len(final[n]),detail=reason)
                            for n in members)
            processed.update(members)
            continue
        if start_count < 2:
            reason = '当前铜皮已连通' if groups else '网络没有可连接的焊盘'
            if groups and not effort and any(r['weak'] for r in inspect_pad_contacts(current,{net})):
                reason = '电气已连通，存在未从焊盘中心引出的接点'
                if not pair and monotonic()<deadline:
                    from .route_cleanup import clean_routes
                    fixed, receipt = clean_routes(current.board,[net],manufacturing_profile=manufacturing_profile,
                                                   timeout_s=deadline-monotonic())
                    if fixed != current.board:
                        old_ids=current.features.keys()
                        current=BoardGeometry(fixed)
                        all_added.extend(f for f in fixed.features if f.id not in old_ids)
                        cleaned.append(receipt)
                        reason = f"已整理焊盘接入，剩余 {receipt['weak_after']} 个未居中接点"
        elif not policy.get('routing_enabled'):
            reason = '缺少可用的官方布线规则'
        else:
            net_deadline = min(deadline, monotonic()+effort.per_net_s) if effort else deadline
            groups, current, reason, made = _route_net(
                current, groups, net, policy, rules, allowed, physical, inverse, extent, width_mm, mode,
                guide_area, allow_vias, rebuild_pours, step, net_deadline, effort, cancelled, manufacturing_profile,
                override)
            all_added.extend(made)
        outcomes.append({'net': net, 'initial_islands': start_count, 'remaining_islands': len(groups), 'detail': reason})
    return current.board, {'nets': outcomes, 'added_ids': [f.id for f in all_added],
                           'new_tracks': sum(f.kind=='track' for f in all_added),
                           'new_vias': sum(f.kind=='via' for f in all_added),
                           'rebuilt_pours': [p.boundary_id for p in current.board.copper_pours
                                             if p.rebuilt] if rebuild_pours else [],
                           'routing_mode':mode, 'differential_pairs':pair_reports, 'cleaned':cleaned,
                           'new_arcs':sum(f.kind=='track' and len(f.geometry[0].contours[0].segments[0])==3
                                          for f in all_added),
                           'added_length_mm':sum(line.length for f in all_added if f.kind=='track'
                                                 for line in centerlines(f))}


def _route_net(current, groups, net, policy, rules, allowed, physical, inverse, extent, width_mm,
               mode, guide, allow_vias, rebuild_pours, step, deadline, effort, cancelled, manufacturing_profile,
               via_override):
    layers = [layer for layer in dict.fromkeys(allowed) if layer in policy['layers']]
    widths = [rules.layer(net, layer)['track_width'] for layer in layers]
    edges = [rules.edge('track', layer, net) for layer in layers]
    if not widths or any(not limits for limits in widths) or any(v is None for v in edges):
        return groups, current, '缺少逐层线宽或板边约束', []
    limits = max(w['minimum_mm'] for w in widths), min(w['maximum_mm'] for w in widths)
    fabrication = manufacturing_profile is not None
    if fabrication:
        limits = max(limits[0], TRACE_MM), limits[1]
        edges = [max(edge, ROUTED_EDGE_MM) for edge in edges]
        if limits[0] > limits[1]:
            return groups, current, '制板线宽与工程线宽范围无交集', []
    preferred = limits[0] if effort and effort.use_minimum_width else max(w['preferred_mm'] for w in widths)
    if fabrication:
        preferred = min(limits[1], max(limits[0], preferred))
    width = preferred if width_mm is None else finite_number(width_mm, '线宽')
    if not limits[0] <= width <= limits[1]:
        raise ValueError('请求线宽超出允许层的共同范围')
    spec = _via_spec(rules, net, current.layers, via_override) if allow_vias else None
    if fabrication and spec:
        spec = (spec[0], spec[1], max(spec[2], ROUTED_EDGE_MM)) if via_size_allowed(*spec[:2]) else None
    via_size = spec[:2] if spec else (.6, .3)
    vias_enabled = spec is not None
    made = []
    joins = 0
    last = '未找到合规路径'
    while len(groups) > 1 and monotonic() < deadline and not (cancelled and cancelled()):
        scope = rebuild_scope(current) if rebuild_pours else ((), {})
        plane_nets = {current.features[pour.boundary_id].net for pour in scope[0]}
        preview = eligible_pours(current,rules,net,layers) if effort and effort.pour_preview and not scope[0] else {}
        obstacles = list(_obstacles(current, rules, net, physical, preview, _rebuild_obstacles(scope, net, current),
                                    fabrication))
        spatial_index = STRtree([row['shape'] for row in obstacles])
        numbers = tuple(physical[layer] for layer in layers)
        pairs = landing_pairs(current, groups, physical, layers, width, max(edges), net, obstacles,
                              spatial_index, effort.pairs if effort else 12, vias_enabled,
                              bool(effort and effort.use_copper_landings))
        raster = effort is not None and effort.use_copper_landings and native_available()
        if not pairs and not raster:
            last = '两端焊盘无法在允许层间连接'
            break
        opts = {'outline':current.outline, 'edge_clearance':max(edges),
                'via_edge_clearance':spec[2] if spec else None,
                'via_hole_gap_mm':max(rules.hole_gap or 0., VIA_HOLE_GAP_MM if fabrication else 0.),
                'corners':grid_corners(mode), 'free_angles':mode.endswith('_free'),
                'guide':guide, 'width_limits':limits}
        if effort:
            opts['via_cost_mm'] = effort.via_cost_mm
            opts['layer_costs'] = {physical[layer]: cost for layer, cost in (effort.layer_costs or {}).items()
                                   if layer in physical}
            if effort.tight_grid:
                opts['grid_margin'] = .22
        def raster_candidates():
            stop = min(deadline, monotonic() + .65 * max(.0, deadline - monotonic()))
            return _raster_proposals(current, groups, physical, layers, obstacles, extent, step, width, net,
                                     via_size, vias_enabled, opts, stop, cancelled, effort.path_time_s)

        def proposals():
            engine = None if effort else Router([], obstacles, extent, numbers, step, .1524, *via_size, **opts)
            refined = None
            for rank, (_, (p, layer_a), (q, layer_b)) in enumerate(pairs):
                if raster and rank == 3:
                    yield from raster_candidates()
                if monotonic() >= deadline or cancelled and cancelled():
                    return
                endpoints=({'x': p[0], 'y': p[1], 'layer': layer_a}, {'x': q[0], 'y': q[1], 'layer': layer_b})
                path_scope=(*endpoints,net,width,numbers,vias_enabled)
                if effort:
                    window = _window(extent, p, q, effort.window_mm)
                    pitch = step
                    left, bottom = window['x_mm'], window['y_mm']
                    area = box(left,bottom,left+window['width_mm'],bottom+window['height_mm'])
                    radius = max(width,via_size[0])/2 + max(rules.maximum_clearance,.1524) + pitch
                    local = [obstacles[i] for i in spatial_index.query(area.buffer(radius))]
                    engine = Router([], local, window, numbers, pitch, .1524, *via_size,
                                    escape_cells=effort.escapes, **opts)
                remaining = deadline-monotonic()
                budget = effort.path_time_s if effort else .75
                if raster and rank < 3:
                    budget = min(budget, .35, remaining*.3)
                found, reason = engine.route_pair(*path_scope, timeout=min(budget,remaining))
                if not effort and found is None and step>.025 and monotonic()<deadline:
                    if refined is None:
                        refined=Router([], obstacles, extent, numbers, .025, .1524, *via_size, **opts)
                    found, reason = refined.route_pair(*path_scope,timeout=min(.75,deadline-monotonic()))
                    yield refined, found, reason
                else:
                    yield engine, found, reason
            if raster and len(pairs) <= 3:
                yield from raster_candidates()

        for engine, proposal, last in proposals():
            if proposal is None:
                continue
            lines, vias = proposal
            if mode.startswith('arc_') or mode=='mixed_45':
                lines = _rounded_traces(lines, engine, mixed=mode=='mixed_45', vias=vias)
            added = _new_copper(current.board, lines, vias, inverse, current.layers)
            if not added or not _quantized_clear(engine, added, physical):
                last = '量化后的路径未通过几何校验'
                continue
            pours, preview_nets = clear_around_tracks(current,added,preview)
            if pours is None:
                last = '铺铜让线会移除过多的实填面积'
                continue
            check = BoardGeometry(replace(current.board, features=(*(pours.get(f.id,f) for f in current.board.features), *added)))
            if scope[0]:
                with repouring():
                    rebuilt, _ = repour(check, scope=scope, manufacturing_profile=manufacturing_profile)
                check = BoardGeometry(rebuilt)
                if split_pads(current, check, plane_nets):
                    last = '重铺后会切断已有平面连通'
                    continue
            if not preserves_plane_pads(current,check,preview_nets):
                last = '铺铜让线会改变参考平面的焊盘连通分组'
                continue
            after = connectivity(check, (net,))[net]
            if len(after) < len(groups):
                tracks = {f.id for f in added if f.kind=='track'}
                if any(row['weak'] for row in inspect_pad_contacts(check, {net}, tracks)):
                    last = '走线端点未接入焊盘中心'
                    continue
                groups, current = after, check
                made.extend(added)
                joins += 1
                break
            last = '候选铜皮未合并端点所在的岛'
        else:
            break
        if effort and effort.max_joins is not None and joins >= effort.max_joins:
            last = '已完成本次连接'
            break
        if monotonic() >= deadline:
            last = '达到 CPU 搜索时限'
    return groups, current, '已连通' if len(groups) < 2 else last, made
