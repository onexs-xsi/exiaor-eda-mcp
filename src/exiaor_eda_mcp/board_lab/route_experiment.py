"""Measure and improve a local board candidate under a fixed routing profile."""
from collections import Counter
from dataclasses import asdict, dataclass, replace
from math import dist
import re
from time import monotonic

from .candidates import electrical_regressions, finding_regressions
from .drc import check_board
from .manufacturing import fabrication_findings, profile_enabled
from .routing import SearchEffort, ripup, route
from .routing_landings import inspect_pad_contacts
from .routing_options import grid_corners, routing_mode, via_dimensions
from .spatial import LOCAL_ROUTING, BoardGeometry, airwires, centerlines, connectivity


LAYER_ROLES = {'signal': '信号布线', 'reference': '参考平面', 'power': '供电层', 'reserved': '禁止走线'}
QUALITY_GOALS = {'shorter': '优先缩短走线', 'fewer_vias': '优先减少过孔'}


@dataclass(frozen=True, slots=True)
class RoutingProfile:
    roles: dict
    power_nets: tuple
    reference_nets: tuple
    nets: tuple
    iterations: int
    seconds: int
    corners: int
    allow_vias: bool
    quality: str
    pour_preview: bool
    rebuild_pours: bool
    manufacturing_profile: str | None = None
    routing_mode: str = 'line_45'
    via_diameter_mm: float | None = None
    via_hole_mm: float | None = None

    def layers_for(self, net):
        return tuple(layer for layer, role in self.roles.items()
                     if role == 'signal' or role == 'power' and net in self.power_nets
                     or role == 'reference' and net in self.reference_nets)


def parse_profile(board, values=None):
    if values is not None and not isinstance(values, dict):
        raise ValueError('布线设置需要对象参数')
    fallback_ground = [net.name for net in board.nets if net.name.casefold() in ('gnd','agnd','pgnd')]
    fallback_power = [net.name for net in board.nets if re.match(r'^(?:\d+V\d*|V(?:CC|DD|BUS)(?=_|$))', net.name, re.I)]
    defaults = {}
    layers = sorted((layer for layer in board.layers if layer.copper_index is not None), key=lambda layer: layer.copper_index)
    features = {f.id:f for f in board.features if f.kind == 'pour'}
    for i, layer in enumerate(layers):
        definitions = [features[pour.boundary_id].net for pour in board.copper_pours
                       if layer.id in features[pour.boundary_id].layers]
        defaults[layer.id] = ('signal' if i in (0,len(layers)-1) else 'power'
                              if any(net not in fallback_ground for net in definitions) else 'reference')
    params = {'roles': defaults, 'power_nets': fallback_power, 'reference_nets': fallback_ground,
              'nets': [], 'iterations': 10, 'seconds': 12, 'corners': 45, 'allow_vias': True, 'quality': 'fewer_vias',
              'pour_preview':False, 'rebuild_pours':False, 'manufacturing_profile':None, 'routing_mode':None,
              'via_diameter_mm':None, 'via_hole_mm':None}
    if values:
        if values.keys()-params.keys():
            raise ValueError('布线设置包含未知字段')
        params.update(values)
    profile_enabled(params['manufacturing_profile'])
    mode = routing_mode(params['routing_mode'], params['corners'])
    params['routing_mode'], params['corners'] = mode, grid_corners(mode)
    override = via_dimensions(params['via_diameter_mm'], params['via_hole_mm'], params['manufacturing_profile'])
    if override:
        params['via_diameter_mm'], params['via_hole_mm'] = override
    roles = params['roles']
    if (not isinstance(roles, dict) or roles.keys() != defaults.keys()
            or any(not isinstance(role,str) or role not in LAYER_ROLES for role in roles.values())):
        raise ValueError('请为每个物理铜层指定有效用途')
    params['roles'] = {layer.id: roles[layer.id] for layer in layers}
    networks = {net.name for net in board.nets}
    eligible = {net.name for net in board.nets if len(net.pad_ids) > 1}
    for field in ('power_nets','reference_nets','nets'):
        names = params[field]
        if (not isinstance(names, (tuple,list)) or any(not isinstance(name,str) or name not in networks for name in names)
                or field == 'nets' and set(names)-eligible):
            raise ValueError('布线设置引用了未知网络或只有一个焊盘的目标网')
        params[field] = tuple(dict.fromkeys(names))
    if (type(params['iterations']) is not int or params['iterations'] < 1
            or type(params['seconds']) is not int or params['seconds'] < 1
            or any(type(params[name]) is not bool for name in ('allow_vias','pour_preview','rebuild_pours'))
            or not isinstance(params['quality'],str)
            or params['quality'] not in QUALITY_GOALS):
        raise ValueError('请核对轮数、每轮秒数、走线拐角或优化目标')
    if not any(roles[layer] == 'signal' or roles[layer] == 'power' and params['power_nets']
               or roles[layer] == 'reference' and params['reference_nets'] for layer in roles):
        raise ValueError('至少为一个网络保留可布线的铜层')
    return RoutingProfile(**params)


@dataclass(frozen=True, slots=True)
class Attempt:
    mode: str
    pitch_mm: float
    window_mm: float
    budget_net_s: float
    try_vias: bool = False
    fine_escape: int = 2


_STRATEGIES = (
    Attempt('short_simple', .075, 2., 1.1),
    Attempt('untried', .075, 3., 1.2),
    Attempt('pad_escape', .05, 2.5, 1.3, fine_escape=3),
    Attempt('large_window', .075, 5., 1.4),
    Attempt('partial_links', .05, 3.5, 1.5),
    Attempt('fine_grid', .025, 2.5, 1.6, fine_escape=3),
    Attempt('cross_layer', .075, 4., 1.6, True),
    Attempt('hard_nets', .05, 5.5, 1.8, True),
    Attempt('shorten', .05, 3.5, 2.5),
    Attempt('final_pass', .025, 4.5, 2.0, True, 3),
)


@dataclass(frozen=True, slots=True)
class Measurement:
    spatial: BoardGeometry
    groups: dict
    report: object
    metrics: dict
    weak_contacts: tuple


def measure(board, targets, previous=None):
    spatial = BoardGeometry(board)
    targets = frozenset(targets)
    groups = connectivity(spatial, targets)
    pending = sum(max(0,len(group)-1) for group in groups.values())
    connected = sum(len(group) == 1 for group in groups.values())
    prior = (previous.spatial,previous.report) if previous is not None else None
    report = check_board(spatial, native_reference=False, previous=prior)
    wire_length = sum(line.length for f in board.features if f.kind=='track' for line in centerlines(f))
    contacts = tuple(inspect_pad_contacts(spatial, targets))
    weak = tuple(row for row in contacts if row['weak'])
    weak_nets = {row['net'] for row in weak}
    complete = sum(len(g)==1 and n not in weak_nets for n,g in groups.items())
    from ..pcb_trace_style import board_style
    style = board_style(board)
    metrics = {'route_style':style, 'target_nets':len(targets), 'connected_nets':complete, 'electrically_connected_nets':connected, 'open_connections':pending,
               'net_percent':round(100*complete/len(targets),2) if targets else 0,
               'track_length_mm':round(wire_length,6), 'track_count':sum(f.kind=='track' for f in board.features),
               'via_count':sum(f.kind=='via' for f in board.features), 'drc':report.as_dict()['checks'],
               'weak_pad_contacts':len(weak),
               'centered_pads':len({row['pad_id'] for row in contacts if row['centered']}),
               'poured_mm2':round(sum(c.shape.area for c in spatial.copper if c.feature.kind=='poured'),6)}
    return Measurement(spatial,groups,report,metrics,weak)


def _rank(measurement, profile, attempt, failures, skipped_nets):
    spatial = measurement.spatial
    groups = measurement.groups
    board_nets = {net.name:net for net in spatial.board.nets}
    lengths = Counter()
    for wire in airwires(spatial,groups):
        lengths[wire['net']] += dist(wire['start_mm'],wire['end_mm'])
    order, skipped = [], Counter()
    with_vias = profile.allow_vias and attempt.try_vias
    for net, islands in groups.items():
        if len(islands) <= 1:
            continue
        layers = tuple(layer for layer in profile.layers_for(net)
                       if layer in spatial.board.rules.get('net_rules',{}).get(net,{}).get('layers',{}))
        pair = board_nets[net].differential_pair
        if pair:
            peers = (spatial.board.rules.get('differential_pairs') or {}).get(pair,[])
            layers = tuple(l for l in layers if all(l in profile.layers_for(peer) for peer in peers))
        copper = [{spatial.copper[i].layer for i in island.copper_indices if spatial.copper[i].feature.kind in ('pad','track','via')}
                  for island in islands]
        options = [set(layers)&choices for choices in copper]
        common = set.intersection(*options)
        partial = attempt.mode in ('partial_links','final_pass') and any(sum(layer in o for o in options)>1 for layer in layers)
        if not (common or with_vias and all(options) or partial):
            skipped_nets[net] = ('no_route_layer' if not layers else 'pad_layer_disabled'
                                 if not all(options) else 'layer_transition_required')
            skipped[skipped_nets[net]] += 1
            continue
        if attempt.mode in ('hard_nets','cross_layer'):
            priority = (bool(common), failures[net], len(islands), lengths[net])
        else:
            priority = (not bool(common), failures[net] if attempt.mode!='short_simple' else 0, len(islands), lengths[net])
        order.append((priority,net,layers))
    return sorted(order), skipped


def _result_order(metrics, quality):
    design = metrics['via_count'], metrics['track_length_mm']
    if quality == 'shorter':
        design = design[::-1]
    return (metrics['connected_nets'], -metrics['open_connections'], -metrics['weak_pad_contacts'],
            metrics['centered_pads'], -metrics.get('route_style',{}).get('stair_steps',0),
            -metrics.get('route_style',{}).get('reversals',0), -metrics.get('route_style',{}).get('short_jogs',0), -design[0], -design[1], -metrics['track_count'], metrics['poured_mm2'])


_CAUSES = {
    'no legal grid path':'clearance_or_copper', 'pad escape blocked by clearance/grid':'pad_escape',
    '达到 CPU 搜索时限':'time_budget', 'bounded search timeout':'time_budget',
    '两端焊盘无法在允许层间连接':'layer_transition_required', '网格超过搜索容量':'grid_capacity',
    '候选铜皮未合并端点所在的岛':'connectivity', 'exact via clearance check failed':'via_clearance',
    '铺铜让线会移除过多的实填面积':'pour_area_guard', '铺铜让线会改变参考平面的焊盘连通分组':'pour_connectivity_guard',
    '走线端点未接入焊盘中心':'weak_pad_contact',
}


def network_failures(measurement, row):
    """Locate an open segment or pad. Never infer a collision point from a failed search."""
    wires = {}
    for wire in airwires(measurement.spatial,measurement.groups):
        wires.setdefault(wire['net'],wire)
    contacts = {r['net']:r for r in measurement.weak_contacts}
    outcomes = {r['net']:r for r in row['outcomes']}
    skipped = row.pop('skipped_nets',{})
    findings = []
    for net in sorted(wires.keys() | contacts.keys() | skipped.keys() | set(row['reverted_nets']) |
                      {n for n,r in outcomes.items() if r.get('remaining_islands') != 1}):
        outcome = outcomes.get(net,{})
        reason = skipped.get(net)
        if not reason:
            if net in row['reverted_nets'] or outcome.get('remaining_islands') == 1 and net in wires:
                reason = 'rejected_trial'
            elif net in contacts:
                reason = 'weak_pad_contact'
            elif not outcome:
                reason = 'time_budget'
            else:
                reason = _CAUSES.get(outcome.get('detail'),'input_coverage_or_policy'
                                     if outcome.get('remaining_islands') is None else 'no_legal_path')
        hint = {
            'no_route_layer':('roles','核对可布铜层及网络规则'),
            'pad_layer_disabled':('roles','核对焊盘可接入的铜层及其布线角色'),
            'layer_transition_required':('allow_vias','检查层角色、跨层和通孔许可'),
            'time_budget':('seconds','检查每轮时限与目标网络数量'),
            'via_clearance':('via_diameter_mm','在制板约束内核对孔径和外径'),
            'weak_pad_contact':('iterations','检查焊盘中心与修复轮次'),
            'rejected_trial':('quality','核对本轮回退原因、规则和优化目标'),
            'input_coverage_or_policy':('manufacturing_profile','核对采集缺项和制板规则'),
            'pour_area_guard':('rebuild_pours','核对铺铜边界及重铺限制'),
            'pour_connectivity_guard':('rebuild_pours','核对参考平面连通和重铺限制'),
        }.get(reason,('routing_mode','检查路径净空、拐角模式及可布层'))
        wire = wires.get(net) or {}
        contact = contacts.get(net) or {}
        anchor = measurement.spatial.features.get(contact.get('pad_id'))
        point = anchor.anchor_mm if anchor else wire.get('start_mm')
        findings.append(dict(net=net,reason=reason,detail=outcome.get('detail'),parameter=hint[0],suggestion=hint[1],
                             at_mm=point,end_mm=wire.get('end_mm') if not anchor else None,
                             pad_ids=[anchor.id] if anchor else wire.get('pad_ids',()),
                             layers=list(anchor.layers) if anchor else sorted({layer for uid in wire.get('pad_ids',())
                                            for layer in measurement.spatial.features[uid].layers})))
    return findings


def _shorten_trial(parent, start, profile):
    keep = {f.id for f in start.features}
    paired = {n.name for n in parent.nets if n.differential_pair}
    generated = [f for f in parent.features if f.net not in paired and f.label!='等长调谐' and f.id not in keep and f.kind in ('track','via') and not f.locked]
    lengths = Counter()
    for feature in generated:
        lengths[feature.net] += sum(line.length for line in centerlines(feature)) if feature.kind=='track' else 2
    if not lengths:
        return parent, None
    net = lengths.most_common(1)[0][0]
    candidate,_ = ripup(parent,ids=[f.id for f in generated if f.net==net])
    return candidate, (net,profile.layers_for(net))


def _center_trial(best, profile, failures):
    eligible = {net.name for net in best.spatial.board.nets if not net.differential_pair}
    options = []
    for row in best.weak_contacts:
        feature = best.spatial.features[row['track_id']]
        if (feature.net in eligible and feature.provenance == LOCAL_ROUTING and not feature.locked and not feature.owner_id
                and row['layer'] in profile.layers_for(feature.net)):
            options.append((failures[feature.id], row['overlap_mm2'], feature.id, feature))
    if not options:
        return best.spatial.board, None
    _, _, uid, track = min(options, key=lambda option: option[:3])
    # Reconnect a single local segment so a repair cannot dismantle an
    # otherwise-closed power or signal network before its turn.
    board, _ = ripup(best.spatial.board, ids=[uid])
    return board, (track.net, track.layers, uid)


def iterate(start, best, profile, targets, number, failures, *, progress, cancelled):
    from ..routing_telemetry import observe_round
    with observe_round() as sampled:
        trial,row=_iterate(start,best,profile,targets,number,failures,progress=progress,cancelled=cancelled)
    row['engines']=dict(sampled['engines'])
    row['stages_s']['repour']=round(sampled['repour_s'],4)
    row['stages_s']['route']=round(max(0,row['stages_s']['route']-sampled['repour_s']),4)
    return trial,row


def _iterate(start, best, profile, targets, number, failures, *, progress, cancelled):
    attempt = _STRATEGIES[(number-1)%len(_STRATEGIES)]
    rebuild = profile.rebuild_pours
    preview = profile.pour_preview and number > 3 and not rebuild
    started = monotonic()
    parent = best.spatial.board
    candidate = parent
    skipped_nets = {}
    order, findings = _rank(best,profile,attempt,failures,skipped_nets)
    jobs = [(name,layers) for _,name,layers in order]
    repair_uid = None
    if best.weak_contacts and (not jobs or attempt.mode == 'shorten'):
        candidate, repair = _center_trial(best, profile, failures)
        if repair:
            attempt = replace(attempt, mode='center_contacts', fine_escape=4, budget_net_s=min(profile.seconds, 6.))
            net, layers, repair_uid = repair
            jobs = [(net, layers)]
    if attempt.mode == 'shorten':
        candidate, reroute = _shorten_trial(parent,start,profile)
        if reroute:
            jobs = [reroute]
    routing_started=monotonic()
    results = []
    # Use successive runs with a single allowed layer set. A scope change must
    # rebuild its spatial index against the last accepted path in this trial.
    index = 0
    while index < len(jobs) and not cancelled():
        remaining = profile.seconds-(monotonic()-started)
        if remaining < .1:
            break
        layers = jobs[index][1]
        end = index+1
        while end < len(jobs) and jobs[end][1] == layers:
            end += 1

        def update(state):
            progress({'phase':'route', **state, 'net_index':index+state['net_index'], 'net_total':len(jobs)})

        try:
            recovery = attempt.mode in ('pad_escape', 'fine_grid', 'cross_layer', 'hard_nets', 'final_pass', 'center_contacts')
            costs = {layer: 1.25 for layer in layers if profile.roles[layer] in ('reference', 'power')}
            candidate, report = route(candidate,[net for net,_ in jobs[index:end]],layers=layers,
                                      mode=profile.routing_mode,allow_vias=profile.allow_vias and attempt.try_vias,
                                      via_diameter_mm=profile.via_diameter_mm,via_hole_mm=profile.via_hole_mm,
                                      rebuild_pours=rebuild,manufacturing_profile=profile.manufacturing_profile,
                                      step_mm=attempt.pitch_mm,timeout_s=remaining,
                                      effort=SearchEffort(attempt.budget_net_s, attempt.window_mm, attempt.fine_escape,
                                                          pour_preview=preview, use_copper_landings=recovery,
                                                          via_cost_mm=1.2 if recovery else 3., layer_costs=costs,
                                                          path_time_s=1.4 if recovery else .75,
                                                          tight_grid=recovery and attempt.pitch_mm <= .05,
                                                          use_minimum_width=attempt.mode in ('hard_nets','final_pass','center_contacts')),
                                      progress=update,cancelled=cancelled)
        except ValueError as error:
            findings['input_coverage_or_policy'] += end-index
            results.extend(dict(net=name,detail=str(error),initial_islands=None,remaining_islands=None)
                           for name,_ in jobs[index:end])
            index = end
            continue
        results.extend(report['nets'])
        index = end
    for outcome in results:
        initial, remaining = outcome['initial_islands'], outcome['remaining_islands']
        if remaining is not None and remaining > 1:
            findings[_CAUSES.get(outcome['detail'],'no_legal_path')] += 1
            if initial == remaining:
                failures[outcome['net']] += 1
    checking_started=monotonic()
    progress({'phase':'check'})
    trial = best if candidate == parent or cancelled() else measure(candidate,targets,best)
    regressions = electrical_regressions(best.report,trial.report)
    reverted = []
    if regressions and attempt.mode not in ('shorten', 'center_contacts') and not (preview or rebuild):
        added = {f.id:f for f in candidate.features if f.id not in best.spatial.features}
        offending = {added[uid].net for row in regressions for uid in row['feature_ids'] if uid in added}
        if offending:
            for members in parent.rules.get('differential_pairs',{}).values():
                if offending.intersection(members):
                    offending.update(members)
            reverted = sorted(offending)
            trimmed = replace(candidate,features=tuple(f for f in candidate.features if f.id not in added or f.net not in offending))
            trial = measure(trimmed,targets,best)
            regressions = electrical_regressions(best.report,trial.report)
    quality_regression = _result_order(trial.metrics,profile.quality) <= _result_order(best.metrics,profile.quality)
    manufacturing = []
    if profile.manufacturing_profile and trial is not best and not cancelled():
        manufacturing = finding_regressions(fabrication_findings(best.spatial), fabrication_findings(trial.spatial))
    rejected = bool(regressions or manufacturing)
    accepted = trial is not best and not rejected and not quality_regression and not cancelled()
    if repair_uid and not accepted:
        failures[repair_uid] += 1
    row = {'round':number, 'state':'accepted' if accepted else 'rejected' if rejected or reverted else 'unchanged',
           'strategy':{**asdict(attempt),'pour_preview':preview,'rebuild_pours':rebuild},
           'attempted_nets':len(results), 'planned_nets':len(jobs),
           'before':best.metrics, 'trial':trial.metrics, 'best':trial.metrics if accepted else best.metrics,
           'findings':dict(findings), 'skipped_nets':skipped_nets, 'reverted_nets':reverted, 'new_drc_errors':len(regressions),
           'new_manufacturing_errors':len(manufacturing), 'outcomes':results, 'elapsed_s':round(monotonic()-started,3)}
    row['stages_s']=dict(plan=round(routing_started-started,4),route=round(checking_started-routing_started,4),
                         check=round(monotonic()-checking_started,4))
    return (trial if accepted else best), row
