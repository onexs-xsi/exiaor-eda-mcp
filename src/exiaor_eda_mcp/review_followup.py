"""Stable review comparison and explicit, freshness-checked finding navigation."""
from collections import defaultdict


def checked_report(value):
    if not isinstance(value, dict) or 'rule_set_version' not in value or not isinstance(value.get('findings'), list):
        raise ValueError('Expected a saved independent design review')
    return value


def compare_reviews(before, after, offset=0, limit=10):
    before, after = checked_report(before), checked_report(after)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError('offset >= 0 and limit 1..10 required')
    identity = lambda r: (r['document'].get('project_id'), r['document'].get('id'))
    if identity(before) != identity(after) or not all(identity(before)):
        raise ValueError('Reviews must belong to the same explicit project and document')
    compatible = before['rule_set_version'] == after['rule_set_version'] and before.get('constraints') == after.get('constraints')
    incomplete = after.get('state') == 'incomplete' or any(f.get('severity') == 'unknown' for f in after['findings'])
    def grouped(report):
        rows = defaultdict(list)
        for finding in report['findings']:
            key = tuple(str(finding.get(k) or '') for k in ('rule', 'ref', 'pin', 'net', 'source'))
            rows[key].append(finding)
        return rows
    old, new = grouped(before), grouped(after)
    rows = []
    for key in sorted(old.keys() | new.keys()):
        left, right = old.get(key, []), new.get(key, [])
        ambiguous = len(left) > 1 or len(right) > 1
        for index in range(max(len(left), len(right))):
            a = left[index] if index < len(left) else None
            b = right[index] if index < len(right) else None
            if not compatible or ambiguous:
                status = 'undetermined'
            elif a and b:
                status = 'persisting'
            elif b:
                status = 'new'
            elif incomplete or a.get('severity') == 'unknown':
                status = 'undetermined'
            else:
                status = 'resolved'
            rows.append({'status': status, 'before': a, 'after': b})
    counts = {key: sum(r['status'] == key for r in rows) for key in ('resolved', 'persisting', 'new', 'undetermined')}
    return {'state': 'compared', 'document': after['document'], 'before_fingerprint': before['fingerprint'],
            'after_fingerprint': after['fingerprint'], 'comparable_rules': compatible,
            'counts': counts, 'total': len(rows), 'offset': offset, 'items': rows[offset:offset+limit],
            'next_offset': offset+limit if offset+limit < len(rows) else None,
            'native_drc': {'before': before.get('native_drc'), 'after': after.get('native_drc'), 'itemized_resolution': 'unknown'},
            'limits': ['Resolution only covers identical declared rules and captured page data; native count changes do not identify resolved objects.']}


def compare_saved(w, p):
    return compare_reviews(w.store.get(p['before_review_id']), w.store.get(p['after_review_id']), p.get('offset', 0), p.get('limit', 10))


async def focus_finding(w, p):
    report = checked_report(w.store.get(p['review_id']))
    document = report['document']
    if document.get('id') != p['document_id'] or document.get('project_id') != p['project_id']:
        raise ValueError('Finding belongs to a different project/document')
    findings = [f for f in report['findings'] if f.get('id') == p['finding_id']]
    if len(findings) != 1:
        raise ValueError('Finding ID is missing or ambiguous')
    finding = findings[0]
    graph = w.store.get(report['graph_id'])
    ids = {finding['primitive_id']} if finding.get('primitive_id') else set()
    if not ids and finding.get('net'):
        for node in graph['nets'].get(finding['net'], []):
            part = graph['parts'].get(node['id'], {})
            if part.get('primitive_id'):
                ids.add(part['primitive_id'])
            else:
                ids.update(part.get('pins', {}).get(node.get('pin'), {}).get('primitive_ids', []))
    if not ids:
        return {'state': 'unlocatable', 'finding_id': p['finding_id'], 'reason': 'No unambiguous page primitive is associated with this finding'}
    if len(ids) > 100:
        return {'state': 'unlocatable', 'finding_id': p['finding_id'], 'reason': 'More than 100 primitives; query a smaller target first', 'primitive_count': len(ids)}
    await w.check_target(p)
    if (await w.capture(p))['fingerprint'] != report['fingerprint']:
        raise ValueError('Page changed since review; run review again before locating')
    selected = await w.api(p, 'sch_SelectControl.doSelectPrimitives', [sorted(ids)])
    if selected is not True:
        return {'state': 'unsupported', 'reason': 'Host did not confirm selection', 'primitive_ids': sorted(ids)}
    region = await w.api(p, 'dmt_EditorControl.zoomToSelectedPrimitives')
    return {'state': 'focused' if isinstance(region, dict) else 'selected', 'finding_id': p['finding_id'],
            'document_id': p['document_id'], 'primitive_ids': sorted(ids), 'region': region,
            'source_fingerprint': report['fingerprint'], 'changes': 'selection and viewport only'}
