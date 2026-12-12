"""Normalize native DRC evidence without interpreting missing data as a pass."""
from collections import Counter
from copy import deepcopy


SEVERITIES = ('fatal', 'error', 'warning', 'info', 'unknown')
_ALIASES = {'fatalerror': 'fatal', 'fatal': 'fatal', 'error': 'error',
            'warn': 'warning', 'warning': 'warning', 'info': 'info'}


def severity(value):
    return _ALIASES.get(value.lower(), 'unknown') if isinstance(value, str) else 'unknown'


def _pcb_severity(node, inherited):
    explicit = severity(node.get('type'))
    if explicit != 'unknown':
        return explicit
    label = str(node.get('errorType', '')).lower()
    if 'fatal' in label:
        return 'fatal'
    if 'warn' in label:
        return 'warning'
    if 'error' in label:
        return 'error'
    return inherited


def normalize_drc(raw, kind='sch'):
    """Keep exact raw data; group counts validate children and never add to them.

    Counts are exact only when ``complete`` is true. ``observed_counts`` and
    ``reported_counts`` remain separate when native shapes overlap or conflict.
    A valid count-only response is complete count evidence, without item detail.
    """
    if kind not in ('sch', 'pcb'):
        raise ValueError('DRC kind must be sch or pcb')
    rows, issues = [], []
    observed, reported = Counter(), Counter()
    modes = set()
    recognized = False

    def issue(path, reason):
        issues.append({'path': path, 'reason': reason})

    def walk(node, groups, inherited, path, depth=0):
        nonlocal recognized
        if depth > 100:
            issue(path, 'DRC nesting exceeds supported depth')
            return 0
        if isinstance(node, list):
            if depth and not path.endswith('.list'):
                issue(path, 'Unexpected array inside native DRC records')
                return 0
            return sum(walk(item, groups, inherited, f'{path}[{index}]', depth + 1)
                       for index, item in enumerate(node))
        if not isinstance(node, dict):
            issue(path, 'Unrecognized native DRC value')
            return 0
        if 'list' in node:
            if not isinstance(node.get('name'), str) or not node['name']:
                issue(path, 'Unknown DRC group identity')
                return 0
            recognized = True
            if not isinstance(node['list'], list):
                issue(path, 'DRC group list is not an array')
                return 0
            label = node.get('name')
            parents = groups + [label] if isinstance(label, str) and label else groups
            group_severity = _pcb_severity({'errorType': label}, inherited)
            total = walk(node['list'], parents, group_severity, path + '.list', depth + 1)
            if 'count' in node and (type(node['count']) is not int or node['count'] < 0 or node['count'] != total):
                issue(path, 'Group count does not match recognized descendants')
            return total
        itemized_sch = 'rule' in node or 'primitives' in node
        itemized_pcb = 'explanation' in node and 'errorType' in node
        if itemized_sch or itemized_pcb:
            recognized = True
            modes.add('itemized')
            level = severity(node.get('type')) if itemized_sch else _pcb_severity(node, inherited)
            if level == 'unknown':
                issue(path, 'Unknown finding severity')
            if itemized_sch:
                primitives = node.get('primitives')
                if not isinstance(node.get('rule'), str) or not node['rule']:
                    issue(path, 'Missing schematic rule identity')
                if not isinstance(primitives, list) or any(not isinstance(p, dict) or
                    not isinstance(p.get('primitiveId'), str) or not p['primitiveId'] for p in primitives):
                    issue(path, 'Incomplete schematic primitive identities')
            if 'count' in node:
                issue(path, 'Finding combines an item and an aggregate count')
            row = deepcopy(node)
            # Preserve the old PCB finding fields, including absent nullable values.
            if itemized_pcb:
                for key in ('errorType', 'net', 'objs', 'explanation', 'globalIndex'):
                    row.setdefault(key, None)
            row.update(severity=level, groups=list(groups), finding_index=len(rows))
            rows.append(row)
            observed[level] += 1
            return 1
        level = severity(node.get('type'))
        if level != 'unknown' and type(node.get('count')) is int and node['count'] >= 0:
            recognized = True
            modes.add('summary_only')
            reported[level] += node['count']
            return node['count']
        issue(path, 'Unknown DRC record or invalid severity/count')
        return 0

    if isinstance(raw, list):
        recognized = not raw
        walk(raw, [], 'unknown', '$')
    elif raw is not None:
        issue('$', 'Verbose DRC did not return an array')
    if len(modes) > 1:
        issue('$', 'Mixed aggregate and itemized evidence may overlap')
    unavailable = raw is None
    complete = not unavailable and not issues
    counts = reported if modes == {'summary_only'} else observed
    total = sum(counts.values()) if complete else None
    detail = ('unavailable' if unavailable else 'unknown_format' if not recognized else
              'summary_only' if modes == {'summary_only'} else 'itemized')
    state = ('unavailable' if unavailable else 'incomplete' if not complete else
             'violations_found' if total else 'no_violations')
    return {
        'drc_schema_version': 1, 'kind': kind, 'raw': deepcopy(raw), 'state': state,
        'detail_level': detail, 'complete': complete, 'counts_complete': complete,
        'details_complete': complete and detail == 'itemized', 'completeness_issues': issues,
        'detail_reason': ('Host returned aggregate counts without individual findings' if detail == 'summary_only' else
                          'Native DRC returned no data' if unavailable else
                          'Native evidence is incomplete; inspect completeness_issues and raw data' if not complete else None),
        'errors': counts['error'] + counts['fatal'] if complete else None,
        'warnings': counts['warning'] if complete else None,
        'fatal_errors': counts['fatal'] if complete else None,
        'infos': counts['info'] if complete else None,
        'total_count': total, 'findings_count': len(rows),
        'count': len(rows),  # Legacy PCB field: number of itemized findings.
        'by_type': dict(Counter(str(r.get('errorType') or r.get('rule') or r.get('type')) for r in rows)),
        'observed_counts': {s: observed[s] for s in SEVERITIES},
        'reported_counts': {s: reported[s] for s in SEVERITIES},
        'findings': rows, 'requires_attention': state != 'no_violations', 'fully_accepted': False,
        'scope': 'Native DRC evidence only; not a complete design acceptance',
    }


def drc_needs_attention(value):
    """Support current evidence and persisted legacy PCB/count-only receipts."""
    if isinstance(value, list) or value is None:
        return normalize_drc(value)['requires_attention']
    if not isinstance(value, dict):
        return True
    if value.get('requires_attention') or value.get('state') in {'violations_found', 'incomplete', 'unavailable'}:
        return True
    if value.get('complete') is False or value.get('detail_level') in {'unknown_format', 'unavailable'}:
        return True
    for key in ('count', 'total_count', 'errors', 'warnings', 'fatal_errors'):
        if type(value.get(key)) is int and value[key] > 0:
            return True
    if isinstance(value.get('by_type'), dict) and any(type(v) is int and v > 0 for v in value['by_type'].values()):
        return True
    if 'raw' in value:
        return normalize_drc(value['raw'], value.get('kind', 'sch'))['requires_attention']
    if value.get('detail_level') == 'summary_only' and all(type(value.get(k)) is int and value[k] == 0 for k in ('errors', 'warnings')):
        return False
    return value.get('state') not in {'no_violations'} and 'count' not in value
