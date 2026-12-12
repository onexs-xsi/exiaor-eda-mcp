"""Selectable placement population followed by geometry-checked local routing trials."""
from time import monotonic

import numpy as np

from .candidates import changed_features, electrical_regressions, pour_impacts
from .drc import check_board
from .layout import finite_number, place
from .routing import route
from .scoring import score_board
from .spatial import BoardGeometry


def _alternate_placements(board, component_ids, population, radius):
    if not component_ids:
        return np.zeros((1, 2)), 1
    selected = {f.id for f in board.features if f.kind == 'component' and f.id in component_ids and f.anchor_mm}
    if set(component_ids) != selected or any(f.locked for f in board.features if f.id in selected or f.owner_id in selected):
        raise ValueError('探索器件不存在、缺少坐标或处于锁定状态')
    extent = int(radius/.025)
    generator = np.random.default_rng(0)
    side = 2*extent+1
    size = side*side
    center = extent*side+extent
    count = min(population, size)
    sample = generator.choice(size-1, count-1, replace=False) if count > 1 else np.empty(0, np.intp)
    indices = np.r_[center, sample + (sample >= center)]
    offsets = (np.column_stack(np.divmod(indices, side))-extent)*.025

    # Coarse HPWL ranks the population. Exact DRC and scoring decide which candidates survive.
    cost = np.linalg.norm(offsets, axis=1)*.05
    by_net = {}
    for pad in board.features:
        if pad.kind == 'pad' and pad.net and pad.anchor_mm:
            moving, fixed = by_net.setdefault(pad.net, ([], []))
            (moving if pad.owner_id in selected else fixed).append(pad.anchor_mm)
    for moving, fixed in by_net.values():
        if moving and fixed:
            lo = np.minimum(np.min(moving, axis=0)+offsets, np.min(fixed, axis=0))
            hi = np.maximum(np.max(moving, axis=0)+offsets, np.max(fixed, axis=0))
            cost += (hi-lo).sum(axis=1)
    order = np.argsort(cost, kind='stable')
    return offsets[order], count


def explore(board, *, nets=(), component_ids=(), population=256, radius_mm=.25, top=4, timeout_s=12, preset='general'):
    if (type(population) is not int or population < 1 or type(top) is not int or top < 1
            or not isinstance(nets, (tuple, list)) or not isinstance(component_ids, (tuple, list))):
        raise ValueError('布局样本和复验候选数须为正整数，请提供器件及网络列表')
    nets = tuple(dict.fromkeys(nets))
    if not (component_ids or nets):
        raise ValueError('请选择要探索的器件或网络')
    if set(nets)-{n.name for n in board.nets}:
        raise ValueError('探索网络不在候选中')
    radius = finite_number(radius_mm, '探索半径')
    budget = finite_number(timeout_s, '探索时限')
    if radius <= 0 or budget <= 0:
        raise ValueError('探索半径和时间须为正数')
    started = monotonic()
    deadline = started+budget
    reference = BoardGeometry(board)
    reference_report = check_board(reference, baseline=board, native_reference=False)
    baseline_score = score_board(reference, reference_report, preset=preset)
    offsets, seeded = _alternate_placements(board, component_ids, population, radius)
    trials, candidates = [], []
    choices = max(len(nets), 1) if len(offsets) == 1 else len(offsets)
    for index in range(min(top, choices)):
        dx, dy = offsets[index % len(offsets)]
        remaining = deadline-monotonic()
        if remaining < .1:
            break
        proposal = board
        if component_ids:
            proposal, _ = place(board, component_ids, dx_mm=float(dx), dy_mm=float(dy))
        rotation = index % max(len(nets), 1)
        net_order = nets[rotation:]+nets[:rotation]
        detail = None
        if net_order:
            try:
                proposal, detail = route(proposal, net_order, timeout_s=remaining / max(1, min(top, choices)-index))
            except ValueError as error:
                trials.append({'dx_mm': dx, 'dy_mm': dy, 'nets': net_order, 'state': 'routing_unavailable',
                               'detail': str(error)})
                continue
        trial = {'dx_mm': dx, 'dy_mm': dy, 'nets': net_order, 'routing': detail}
        changes = changed_features(board, proposal)
        if not changes:
            trials.append({**trial, 'state': 'no_change'})
            continue
        spatial = BoardGeometry(proposal)
        report = check_board(spatial, baseline=board, native_reference=False, previous=(reference, reference_report))
        regressions = electrical_regressions(reference_report, report)
        guards = [row for row in pour_impacts(reference, spatial, changes)
                  if row['fill_state'] == 'unavailable' and row['proposed_feature_ids']]
        measured = score_board(spatial, report, baseline=board, preset=preset)
        trial.update(state='rejected' if regressions or guards else 'checked', regressions=len(regressions),
                     unavailable_fill_guards=len(guards), score=measured['score'], raw_score=measured['raw_score'],
                     gates=measured['gates'], airwires=len(report.ratlines))
        trials.append(trial)
        if not regressions and not guards:
            candidates.append((proposal, trial))
    candidates.sort(key=lambda value: (sum(value[1]['gates'].values()), value[1]['airwires'], -(value[1]['raw_score'] or 0)))
    result = {'population_requested': population, 'population_sampled': seeded, 'distinct_placements': len({tuple(row) for row in offsets}),
              'trials': trials, 'baseline_score': baseline_score['score'], 'work_seconds': monotonic()-started,
              'budget_exhausted': monotonic() >= deadline, 'eda_writes': 0}
    return candidates, result
