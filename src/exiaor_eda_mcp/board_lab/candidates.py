"""Offline three-way merge, electrical regression and exact candidate replay."""
from dataclasses import asdict, replace

from ..store import fingerprint
from .drc import check_board
from .ir import BoardSnapshot
from .spatial import BoardGeometry, COPPER_KINDS


def board_digest(board):
    return fingerprint(board.as_dict())


def changed_features(base, candidate, *, inspect_rebuild=False):
    comparable = replace(candidate, features=base.features)
    if inspect_rebuild:
        definitions = lambda board: tuple(replace(p, filled_ids=(), rebuilt=False) for p in board.copper_pours)
        if definitions(base) == definitions(candidate):
            comparable = replace(comparable, copper_pours=base.copper_pours)
    if comparable != base:
        raise ValueError('候选变更了源标识、规则或板级结构')
    old = {row.id: row for row in base.features}
    new = {row.id: row for row in candidate.features}
    return {key: (old.get(key), new.get(key)) for key in sorted(old.keys() | new.keys())
            if old.get(key) != new.get(key)}


def merge_candidates(ancestor, left, right):
    stale = {after.boundary_id for board in (left, right)
             for before, after in zip(ancestor.copper_pours, board.copper_pours)
             if before.boundary_id == after.boundary_id and before != after}
    if stale:
        return None, sorted(stale)
    changes = changed_features(ancestor, left)
    other = changed_features(ancestor, right)
    conflicts = sorted(key for key in changes.keys() & other.keys() if changes[key] != other[key])
    if conflicts:
        return None, conflicts
    changes.update(other)
    combined = [changes[f.id][1] if f.id in changes else f for f in ancestor.features]
    combined.extend(after for before, after in changes.values() if before is None)
    return replace(ancestor, features=tuple(row for row in combined if row is not None)), []


def electrical_regressions(previous, current):
    return finding_regressions(previous.findings, current.findings)


def finding_regressions(previous, current):
    def identity(row):
        return row.code, row.feature_ids, row.nets, row.layer

    def deviation(row):
        return abs(row.measured-row.required) if row.measured is not None and row.required is not None else 0

    known = {identity(row): row for row in previous if row.severity in ('fatal', 'error')}
    regressions = []
    for row in current:
        if row.severity not in ('fatal', 'error'):
            continue
        old = known.get(identity(row))
        if old is None or (row.severity == 'fatal' and old.severity != 'fatal') or deviation(row) > deviation(old)+.0005:
            regressions.append(asdict(row))
    return regressions


def pour_impacts(before, after, changes):
    """Report edits intersecting captured or unavailable pour areas, layer by layer."""
    result = []
    for pour in before.board.copper_pours:
        uid = pour.boundary_id
        boundary = before.features[uid]
        region = before.regions.get(uid)
        if region is None:
            continue
        for layer in boundary.layers:
            affected = set()
            proposed = set()
            for spatial, index in ((before, 0), (after, 1)):
                for key, pair in changes.items():
                    feature = pair[index]
                    if not feature or feature.kind not in COPPER_KINDS or layer not in feature.layers:
                        continue
                    copper = [spatial.copper[i].shape for i in spatial.copper_by_feature[key]
                              if spatial.copper[i].layer == layer]
                    if any(region.intersects(shape) for shape in copper):
                        affected.add(key)
                        if index == 1:
                            proposed.add(key)
            if affected:
                result.append({'boundary_id': uid, 'net': boundary.net, 'layer': layer,
                               'fill_state': 'captured' if pour.filled_ids else 'unavailable',
                               'affected_feature_ids': sorted(affected), 'proposed_feature_ids': sorted(proposed)})
    return result


def make_plan(base, candidate):
    changes = changed_features(base, candidate, inspect_rebuild=True)
    states = [BoardGeometry(board) for board in (base, candidate)]
    # The captured native ratlines only attest the original topology. Compare
    # both snapshots under the same local geometry rules for offline regression.
    old, new = (check_board(spatial, baseline=base, native_reference=False) for spatial in states)
    impacts = pour_impacts(*states, changes)
    regressions = electrical_regressions(old, new)
    guards = [row for row in impacts if row['fill_state'] == 'unavailable' and row['proposed_feature_ids']]
    changed_pour = sorted({key for key, pair in changes.items()
                           if any(f and f.kind in ('pour', 'poured') for f in pair)} |
                          {after.boundary_id for before, after in zip(base.copper_pours, candidate.copper_pours, strict=True)
                           if before != after})
    return {
        'base_sha256': board_digest(base), 'candidate_sha256': board_digest(candidate),
        'source_fingerprint': base.source.source_fingerprint, 'feature_order': [f.id for f in candidate.features],
        'edits': [{'id': key, 'before': fingerprint(asdict(before)) if before else None,
                   'after': asdict(after) if after else None} for key, (before, after) in changes.items()],
        'baseline_checks': old.as_dict()['checks'], 'candidate_checks': new.as_dict()['checks'],
        'regressions': regressions, 'pour_impacts': impacts, 'unavailable_fill_guards': guards,
        'changed_pours': changed_pour, 'ready_for_review': bool(changes) and not (regressions or guards or changed_pour),
        'scope': 'local_simulation', 'check_basis': 'local_geometry', 'eda_writes': 0,
    }


def replay_plan(base, plan):
    """Reconstruct on an immutable offline backup. Never accept a plan for another revision."""
    if board_digest(base) != plan['base_sha256'] or base.source.source_fingerprint != plan['source_fingerprint']:
        raise ValueError('离线提议的源指纹或基线内容已变化')
    rows = {feature.id: asdict(feature) for feature in base.features}
    for edit in plan['edits']:
        key = edit['id']
        before = fingerprint(rows[key]) if key in rows else None
        if before != edit['before']:
            raise ValueError('离线提议的图元前置哈希不一致')
        if edit['after'] is None:
            del rows[key]
        else:
            rows[key] = edit['after']
    order = plan['feature_order']
    if len(order) != len(rows) or rows.keys() != set(order):
        raise ValueError('离线提议的图元顺序不完整')
    result = BoardSnapshot.from_dict({**base.as_dict(), 'features': [rows[key] for key in order]})
    if board_digest(result) != plan['candidate_sha256']:
        raise ValueError('离线重放与待审候选的内容哈希不一致')
    return result
