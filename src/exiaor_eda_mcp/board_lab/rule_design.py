"""Human-directed, local placement and routing proposals on an immutable board."""
from collections import Counter
from dataclasses import asdict
from math import ceil

from .candidates import electrical_regressions, finding_regressions
from .constraints import BoardRules
from .drc import check_board
from .keyboard import KeyBoard, xy
from .layout import _component_rows, finite_number, place
from .manufacturing import fabrication_findings, profile_enabled
from .routing import _via_spec, route
from .spatial import BoardGeometry, connectivity


def _arrange(board, p):
    ids, spec = p.get('component_ids'), p.get('placement_rules')
    parts = _component_rows(board, ids)
    if not isinstance(spec, dict) or set(spec) - {
            'origin_mm', 'columns', 'pitch_x_mm', 'pitch_y_mm', 'gap_mm', 'edge_mm'}:
        raise ValueError('需要列数、中心距、器件间隙与板边距离等摆放规则')
    if any(p.get(k) for k in ('dx_mm', 'dy_mm', 'rotation_deg', 'grid_mm', 'key_positions_mm', 'mechanical')):
        raise ValueError('规则摆放不能叠加其他移动、旋转或键位坐标')
    cols = spec.get('columns')
    if type(cols) is not int or not 1 <= cols <= 250:
        raise ValueError('每行须为 1 至 250 个器件')
    gap = finite_number(spec.get('gap_mm'), '器件间隙')
    edge = finite_number(spec.get('edge_mm'), '板边距离')
    if not (0 <= gap <= 20 and 0 <= edge <= 20):
        raise ValueError('器件与板边间隙须在 0 到 20 mm')
    origin = xy(spec.get('origin_mm', parts[0].anchor_mm))
    physical = KeyBoard(board.features, board.layers)
    if not set(ids) <= set(physical.switches):
        raise ValueError('仅支持有定位点和焊盘的顶层器件')
    if physical.parts.keys() - physical.bodies.keys():
        raise ValueError('缺少顶层器件外形，请重新读取 PCB')
    if physical.locked.intersection(ids):
        raise ValueError('所选器件或所属图元已锁定')
    # Include off-centre origins and protruding pads of differently sized packages.
    def pitch(axis, name):
        value = finite_number(spec.get(name, 0), '中心距')
        if not 0 <= value <= 200000:
            raise ValueError('中心距超出允许范围')
        if value:
            return value
        bounds = [(physical.envelopes[f.id].bounds, f.anchor_mm[axis]) for f in parts]
        extent = max(b[axis+2]-a for b,a in bounds) - min(b[axis]-a for b,a in bounds)
        return ceil((extent + max(.001, gap)) * 1000) / 1000

    dx, dy = pitch(0, 'pitch_x_mm'), pitch(1, 'pitch_y_mm')
    targets = {u: (origin[0] + i%cols*dx, origin[1] - i//cols*dy) for i,u in enumerate(ids)}
    # Native coordinate quantization can put an unchanged row a few nm off-grid.
    for f in parts:
        targets[f.id] = tuple(a if abs(a-b) < 1e-5 else b for a,b in zip(f.anchor_mm, targets[f.id]))
    conflicts = physical.check(targets, gap, edge=edge, require_models=False)
    messages = [f'{physical.name(uid)} 间隙冲突 · {"、".join(reasons)}' for uid,reasons in conflicts.items()]
    candidate, changes = place(board, ids, 'rule_place', key_positions_mm=targets)
    return candidate, dict(component_deltas=changes, messages=messages, placement_rules=dict(
        columns=cols, origin_mm=origin, pitch_x_mm=dx, pitch_y_mm=dy, gap_mm=gap, edge_mm=edge,
        component_ids=ids, basis='top_xy_envelopes_and_pads'))


def _route(old, p, manufacturing):
    board, nets = old.board, p.get('nets')
    pads = Counter(f.net for f in board.features if f.kind == 'pad' and f.net.strip())
    if not any(v >= 2 for v in pads.values()):
        raise ValueError('没有至少连接两个焊盘的网络，请先在 EDA 分配网络并重新读取 PCB')
    if (not isinstance(nets, (tuple,list)) or not 1 <= len(nets) <= 8
            or not all(isinstance(n,str) and n in pads and pads[n] >= 2 for n in nets)
            or len(set(nets)) != len(nets)):
        raise ValueError('请选择 1 至 8 个不同的网络，每个网络至少有两个焊盘')
    if any(p.get(k) is not None for k in ('width_mm','via_diameter_mm','via_hole_mm','guide',
                                          'routing_mode','corners','group')) or p.get('rebuild_pours'):
        raise ValueError('规则布线使用工程首选尺寸与 45° 走线，其他选项请使用专项布线')
    layers = old.layers if p.get('layers') is None else p['layers']
    if not layers or not all(l in old.layers for l in layers):
        raise ValueError('请选择有效的铜层')
    vias = p.get('allow_vias', False)
    if type(vias) is not bool:
        raise ValueError('换层须为布尔值')
    rules = BoardRules(board)
    known = {n.name:n for n in board.nets}
    groups = connectivity(old, nets)
    evidence, pending = [], []
    for n in nets:
        if n not in known:
            raise ValueError(f'{n} 缺少工程网络定义')
        if known[n].differential_pair or any(n in m for m in (board.rules.get('differential_pairs') or {}).values()):
            raise ValueError(f'{n} 属于差分对，请使用差分布线')
        if len(groups[n]) == 1:
            continue
        if len(groups[n]) < 2:
            raise ValueError(f'{n} 没有可连接的焊盘铜皮')
        policy = rules.net_rules.get(n) or {}
        enabled = [l for l in layers if l in policy.get('layers', {})]
        if not policy.get('routing_enabled') or not enabled:
            raise ValueError(f'{n} 在所选铜层缺少可用的工程布线规则')
        via = None
        if vias and len(enabled) > 1:
            via = _via_spec(rules, n, old.layers)
            if not via:
                raise ValueError(f'{n} 缺少完整过孔规则，请关闭换层或补采规则')
        for layer in enabled:
            limits = rules.layer(n, layer).get('track_width') or {}
            edge = rules.edge('track', layer, n)
            pad = rules.clearance('trackToPad', layer, n)
            track = rules.clearance('trackToTrack', layer, n)
            if not (edge and pad and track and all(limits.get(k) for k in
                                                    ('minimum_mm','preferred_mm','maximum_mm'))):
                raise ValueError(f'{n} · {layer} 缺少线宽、净空或板边规则')
            evidence.append(dict(net=n, layer=layer, preferred_mm=limits['preferred_mm'],
                                 pad_mm=pad, track_mm=track, edge_mm=edge, via_mm=via[:2] if via else None))
        pending.append(n)
    if not pending:
        return board, dict(messages=['所选网络已连通，保留原有走线'], nets=[], rule_evidence=[])
    candidate, info = route(board, pending, layers=layers, allow_vias=vias, corners=45,
                            manufacturing_profile=manufacturing, timeout_s=8)
    added = set(info['added_ids'])
    info['actual_widths_mm'] = sorted({s.width_mm for f in candidate.features
                                       if f.id in added and f.kind == 'track' for s in f.geometry})
    messages = [f"{r['net']} · {r['detail'] or '未完全连通'}" for r in info['nets'] if r['remaining_islands'] != 1]
    return candidate, dict(info, messages=messages, rule_evidence=evidence,
                           skipped_connected=[n for n in nets if n not in pending])


def _contacts(spatial, pad):
    from .spatial import CONTACT_MM
    contacts = set()
    for i in spatial.copper_by_feature.get(pad.id, ()):
        copper = spatial.copper[i]
        for j in spatial.nearby(copper.layer, copper.shape, CONTACT_MM):
            f = spatial.copper[j].feature
            if f.net == pad.net and f.kind in ('track', 'via'):
                contacts.add(f.id)
    return contacts


def propose(board, p, manufacturing=None):
    old = BoardGeometry(board)
    old.require_editable_copper()
    if p['action'] == 'rule_place':
        candidate, result = _arrange(board, p)
    else:
        candidate, result = _route(old, p, manufacturing)
    result.update(ready=False, eda_writes=0, manufacturing_profile=manufacturing)
    if candidate == board:
        blocked = bool(result.get('nets') or (result.get('placement_rules') and result['messages']))
        return 'blocked' if blocked else 'no_change', result, []
    new = BoardGeometry(candidate)
    if 'component_deltas' in result:
        moved = {r['id'] for r in result['component_deltas']}
        for f in board.features:
            if f.kind == 'pad' and f.owner_id in moved and f.net:
                if _contacts(old, f) - _contacts(new, f):
                    result['messages'].append(f'{old.features[f.owner_id].ref} · {f.net} 会脱离原有走线或过孔')
    before = check_board(old, native_reference=False)
    after = check_board(new, native_reference=False, previous=(old, before))
    problems = electrical_regressions(before, after)
    if profile_enabled(manufacturing):
        problems += finding_regressions(fabrication_findings(old), fabrication_findings(new))
    if problems:
        result['messages'].append('新增或加重的检查错误 · ' + '、'.join(sorted({r['code'] for r in problems})))
    result.update(regressions=problems, ready=not result['messages'])
    geometry = [dict(id=uid, before=asdict(old.features[uid]) if uid in old.features else None,
                     after=asdict(feature)) for uid,feature in new.features.items() if old.features.get(uid) != feature]
    if not result['ready']:
        return 'blocked', result, geometry
    return candidate, result, geometry
