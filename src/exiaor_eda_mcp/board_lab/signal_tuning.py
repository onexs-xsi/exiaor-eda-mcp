"""Constrained pad-to-pad length matching with quantized 45-degree tuning patterns."""
from dataclasses import replace
from math import dist, sqrt
from time import monotonic

from .candidates import changed_features, electrical_regressions, finding_regressions, pour_impacts
from .constraints import BoardRules
from .drc import check_board
from .layout import finite_number
from .manufacturing import fabrication_findings, profile_enabled
from .routing_landings import inspect_pad_contacts
from .signal_paths import signal_path
from .spatial import BoardGeometry

QUANTUM_ERROR = .000005


def select_group(board, table, group, nets):
    groups = board.rules.get(table) or {}
    supplied = list(dict.fromkeys(nets or []))
    if group:
        if group not in groups:
            raise ValueError(f'工程中找不到约束组 {group}')
        members = list(groups[group])
        if supplied and not set(supplied) <= set(members):
            raise ValueError('网络和所选工程约束组不一致')
    else:
        matches = [key for key, names in groups.items() if supplied and set(supplied) <= set(names)]
        if len(matches) == 1:
            group = matches[0]
            members = list(groups[group])
        else:
            members = supplied
    if len(members) < 2 or len(set(members)) != len(members) or set(members)-{n.name for n in board.nets}:
        raise ValueError('需要至少两个不同的已知网络或一个工程约束组')
    return group, tuple(members)


def checked_candidate(before, after, manufacturing):
    changes = changed_features(before.board, after.board)
    tracks = {key for key, (_, f) in changes.items() if f and f.kind == 'track'}
    if any(row['weak'] for row in inspect_pad_contacts(after, track_ids=tracks)):
        raise ValueError('新增走线未从焊盘中心引出')
    if any(row['fill_state'] == 'unavailable' and row['proposed_feature_ids']
           for row in pour_impacts(before, after, changes)):
        raise ValueError('候选与实填未知的覆铜重叠')
    reference = check_board(before, native_reference=False)
    result = check_board(after, native_reference=False, previous=(before,reference))
    regressions = electrical_regressions(reference,result)
    if profile_enabled(manufacturing):
        regressions += finding_regressions(fabrication_findings(before),fabrication_findings(after))
    if regressions:
        raise ValueError(f"候选引入违规 {regressions[0]['code']}")


def _patterns(start, end, extra, pitch, max_amplitude, deadline):
    length = dist(start,end)
    ux, uy = (end[0]-start[0])/length, (end[1]-start[1])/length
    # A lead-in and a lead-out keep the tuning pattern away from the pad ends.
    usable = length - 2*pitch
    for count in range(1, int(usable/(3*pitch))+1):
        if monotonic() >= deadline:
            return
        period = usable/count
        chamfer = min(pitch/2, (period-2*pitch)/4, extra/(4*(sqrt(2)-1)*count))
        height = extra/(2*count) + (4-2*sqrt(2))*chamfer
        if chamfer <= 0 or max_amplitude is not None and height > max_amplitude:
            continue
        for side in (1,-1):
            points = [start]
            def point(x, y):
                return start[0]+ux*x-side*uy*y, start[1]+uy*x+side*ux*y
            for i in range(count):
                left, right = pitch + period*i, pitch + period*(i+1)-pitch
                for x,y in ((left,0),(left+chamfer,chamfer),(left+chamfer,height-chamfer),
                            (left+2*chamfer,height),(right-2*chamfer,height),
                            (right-chamfer,height-chamfer),(right-chamfer,chamfer),(right,0)):
                    xy = point(x,y)
                    if dist(points[-1],xy) > QUANTUM_ERROR:
                        points.append(xy)
            points.append(end)
            yield points


def match_lengths(board, nets, *, group=None, tolerance_mm=None, target_mm=None, amplitude_mm=None,
                  layers=None, step_mm=.075, timeout_s=30, manufacturing_profile=None):
    from .routing import _new_copper, route
    group,nets = select_group(board,'equal_length_groups',group,nets)
    if tolerance_mm is None:
        raise ValueError('请输入本组允许的长度误差（mm）')
    tolerance = finite_number(tolerance_mm,'长度容差')
    target = finite_number(target_mm,'目标线长') if target_mm is not None else None
    amplitude = finite_number(amplitude_mm,'调谐最大振幅') if amplitude_mm is not None else None
    seconds = finite_number(timeout_s,'搜索时限')
    if tolerance < 0 or target is not None and target <= 0 or amplitude is not None and amplitude <= 0 or seconds <= 0:
        raise ValueError('长度、振幅和搜索时间须为正，容差可以为零')
    allowed = set(layers or [l.id for l in board.layers if l.copper_index is not None])
    if not allowed <= {l.id for l in board.layers if l.copper_index is not None}:
        raise ValueError('所选调谐铜层不存在')
    paired = {n.name for n in board.nets if n.differential_pair}
    paired.update(n for pair in (board.rules.get('differential_pairs') or {}).values() for n in pair)
    if set(nets) & paired:
        raise ValueError('组内含差分信号，单线蛇形会改变耦合间距，请使用成对布线')
    deadline = monotonic()+seconds
    original = BoardGeometry(board)
    original.require_editable_copper()
    spatial = original
    from .spatial import connectivity
    pending = [n for n,groups in connectivity(spatial,nets).items() if len(groups)>1]
    if pending:
        routed,_ = route(board,pending,layers=layers,step_mm=step_mm,timeout_s=seconds,
                         manufacturing_profile=manufacturing_profile)
        spatial = BoardGeometry(routed)
    paths = {n:signal_path(spatial,n) for n in nets}
    before = {n:p['length_mm'] for n,p in paths.items()}
    target = max(before.values()) if target is None else target
    if any(value > target+tolerance+QUANTUM_ERROR for value in before.values()):
        raise ValueError('有实际路径长于目标加容差，请调整目标或先缩短该路径')
    rules = BoardRules(board)
    for net in sorted(nets,key=before.get):
        extra = target-before[net]
        if extra <= tolerance+QUANTUM_ERROR:
            continue
        last = '没有足够长的可编辑直线'
        spans = []
        for uid in paths[net]['track_ids']:
            f = spatial.features[uid]
            path = f.geometry[0].contours[0]
            if not f.locked and f.layers[0] in allowed and len(path.segments)==1 and len(path.segments[0])==2:
                spans.append((dist(path.start,path.segments[0]),uid,path))
        tuned = False
        for _,uid,path in sorted(spans,reverse=True):
            f = spatial.features[uid]
            width, layer = f.geometry[0].width_mm, f.layers[0]
            gap = rules.clearance('trackToTrack',layer,net)
            if not gap:
                last = '缺少调谐间距规则'
                continue
            stripped = replace(spatial.board, features=tuple(item for item in spatial.board.features if item.id!=uid))
            for points in _patterns(path.start,path.segments[0],extra,width+gap,amplitude,deadline):
                lines = [dict(net=net,layer=layer,width_mm=width,start_mm=a,end_mm=b) for a,b in zip(points,points[1:])]
                added = _new_copper(stripped,lines,(),{layer:layer},spatial.layers)
                added = tuple(replace(item,label='等长调谐') for item in added)
                trial = BoardGeometry(replace(stripped,features=(*stripped.features,*added)))
                try:
                    measured = signal_path(trial,net)
                    if abs(measured['length_mm']-target) > tolerance+QUANTUM_ERROR:
                        raise ValueError('坐标量化后的实测长度超差')
                    checked_candidate(spatial,trial,manufacturing_profile)
                except ValueError as error:
                    last = str(error)
                    continue
                spatial, paths[net], tuned = trial, measured, True
                break
            if tuned or monotonic() >= deadline:
                break
        if not tuned:
            raise ValueError(f'{net} 无合规调谐空间 · {last}')
    checked_candidate(original,spatial,manufacturing_profile)
    lengths = [p['length_mm'] for p in paths.values()]
    spread = max(lengths)-min(lengths)
    if spread > tolerance+QUANTUM_ERROR:
        raise ValueError('量化后组内最大长度差仍超过容差')
    return spatial.board, {'operation':'match_length','group':group,'members':list(nets),'paths':paths,
            'before_mm':before,'target_mm':target,'tolerance_mm':tolerance,'spread_mm':spread,
            'length_basis':'pad_to_pad_copper_centerline_plus_confirmed_via_spans',
            'engineering_checks':'geometry_and_connectivity','added_ids':[k for k,(a,b) in
            changed_features(board,spatial.board).items() if b is not None and a is None]}

def minimum_pair_gap(spatial,nets):
    """Smallest measured edge gap over both fan-outs and the coupled run on each common layer."""
    from shapely.ops import unary_union
    by_layer = {}
    for feature in spatial.board.features:
        if feature.kind=='track' and feature.net in nets and feature.id in spatial.regions:
            by_layer.setdefault(feature.layers[0],{}).setdefault(feature.net,[]).append(spatial.regions[feature.id])
    distances = [unary_union(by_net[nets[0]]).distance(unary_union(by_net[nets[1]]))
                 for by_net in by_layer.values() if all(n in by_net for n in nets)]
    return min(distances,default=None)


def verify_signals(spatial, constraints):
    """Re-measure inherited candidate constraints before source writeback or further edits."""
    from shapely.ops import unary_union
    failures = []
    for spec in constraints:
        nets = spec['members']
        group = spec.get('group') or ' / '.join(nets)
        try:
            paths = [signal_path(spatial,n) for n in nets]
            lengths = [path['length_mm'] for path in paths]
            tolerance = spec['tolerance_mm']+QUANTUM_ERROR
            if max(lengths)-min(lengths) > tolerance:
                raise ValueError('组内实测长度差超差')
            target = spec.get('target_mm')
            if target is not None and any(abs(v-target)>tolerance for v in lengths):
                raise ValueError('端到端长度偏离目标')
            if spec['operation'] == 'differential':
                minimum = minimum_pair_gap(spatial,nets)
                if minimum is None or minimum+2*QUANTUM_ERROR < spec['gap_mm']:
                    raise ValueError('差分全路径铜边净距不足')
                trunks = spec.get('trunk_ids') or {}
                if not all(trunks.get(n) and all(uid in spatial.regions for uid in trunks[n]) for n in nets):
                    raise ValueError('耦合干线几何已变更，需重新成对求解')
                copper = [unary_union([spatial.regions[uid] for uid in trunks[n]]) for n in nets]
                if abs(copper[0].distance(copper[1])-spec['gap_mm']) > 2*QUANTUM_ERROR:
                    raise ValueError('耦合干线实测铜边间距超差')
                if spec.get('max_uncoupled_mm') is not None:
                    from .signal_paths import _length
                    for path in paths:
                        coupled = sum(_length(spatial.features[uid]) for uid in trunks[path['net']])
                        if path['planar_mm']-coupled > spec['max_uncoupled_mm']+2*QUANTUM_ERROR:
                            raise ValueError('端口未耦合长度超过上限')
        except ValueError as exc:
            failures.append(f'{group} · {exc}')
    return failures
