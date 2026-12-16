"""Review the existing network expression before creating ports, flags or leads."""
from . import marker_contacts
from .net_expression import wire_net_display_violations
from .schematic_reopen import component_digest
from .store import fingerprint
from .text_patch import source_records


def policy(p):
    selected = p.get('network_expression', 'strict')
    if selected not in ('strict', 'preserve'):
        raise ValueError('Choose strict or preserve network expression')
    if selected == 'preserve' and not p.get('expected_fingerprint'):
        raise ValueError('Preserve requires the reviewed schematic_snapshot fingerprint')
    return selected


def _labels(rows):
    return {r['key'][1]: fingerprint(r['properties']) for r in rows
            if r['key'][0] == 'ATTR' and r['properties'].get('key') == 'NET'}


async def review(w, p, backup, allow_flags, prepared):
    selected = policy(p)
    before = w.store.get(backup['backup_id'])
    key = before['fingerprint']
    if not key or backup['fingerprint'] != key or p.get('expected_fingerprint', key) != key:
        raise ValueError('Schematic changed before marker placement. No marker was created')
    rows = source_records(before['source'])
    heads = [r['properties'] for r in rows if r['key'][0] == 'DOCHEAD']
    if (len(heads) != 1 or heads[0].get('docType') != 'SCH_PAGE'
            or heads[0].get('uuid') != p['document_id']):
        raise ValueError('Marker backup must identify the exact active schematic page')
    displays = wire_net_display_violations(before['source'])
    if displays and selected == 'strict':
        raise ValueError('Existing visible wire NET labels conflict with strict marker placement. '
                         'Review the snapshot and use network_expression=preserve to retain them')
    ids = {row['key'][1] for row in rows if row['key'][0] == 'COMPONENT'}
    await w.check_target(p)
    parts = await w.api(p, 'sch_PrimitiveComponent.getAll') if ids else []
    if (not isinstance(parts, list) or len(parts) != len(ids)
            or {row.get('PrimitiveId') for row in parts} != ids):
        raise ValueError('Marker preflight lacks native/source component coverage')
    flags = sorted(row['PrimitiveId'] for row in parts if row.get('ComponentType') == 'netflag')
    if selected == 'strict' and not allow_flags and flags:
        raise ValueError('Existing flags conflict with ports-only placement. Review the snapshot and use '
                         'network_expression=preserve to retain them')
    model = await marker_contacts.read(w, p, before['source'], rows, parts)
    targets = marker_contacts.check(model, prepared, p['placements'])
    if (await w.capture(p))['fingerprint'] != key:
        raise ValueError('Schematic changed during marker preflight')
    return dict(ids=ids, model=model, targets=targets, components=component_digest(parts), labels=_labels(rows),
                visible_ids=sorted(item['attribute_id'] for item in displays), flags=flags,
                preserve=selected == 'preserve')


def audit(before, native, created, records, displays):
    if set(created) & before['ids'] or set(native) != before['ids'] | set(created):
        raise ValueError('Marker creation changed native component coverage outside the request')
    if component_digest([native[key] for key in before['ids']]) != before['components']:
        raise ValueError('An existing component changed during marker placement')
    if before['preserve']:
        actual = _labels(records)
        if (any(actual.get(key) != value for key, value in before['labels'].items())
                or before['visible_ids'] != sorted(item['attribute_id'] for item in displays)):
            raise ValueError('A prior NET label changed or a new visible wire display was introduced')
        return dict(policy='preserve', preserved_label_ids=sorted(before['labels']),
                    preserved_visible_ids=before['visible_ids'], preserved_flag_ids=before['flags'])
    if displays:
        raise ValueError('Network expression audit found visible wire NET attributes')
    return {}
