"""Rename an isolated network marker once, with independent field and terminal proof."""
from copy import deepcopy
from shapely.geometry import Point

from . import embedded_devices, marker_contacts
from .document_refresh import _plain
from .document_source import content_fingerprint, parse_source
from .engineering_values import canonical_net
from .schematic_net_rename import _markers
from .schematic_reopen import component_digest
from .source_handoff import _text
from .text_patch import source_records


async def _inspect(w, p, snapshot):
    key = p['primitive_id']
    rows = source_records(snapshot['source'])
    native = await w.api(p, 'sch_PrimitiveComponent.getAll')
    parts = embedded_devices._unique(native, 'PrimitiveId', 'component coverage')
    heads = [r['properties'] for r in rows if r['key'][0] == 'DOCHEAD']
    if (len(heads) != 1 or heads[0].get('uuid') != p['document_id'] or heads[0].get('docType') != 'SCH_PAGE'
            or {r['key'][1] for r in rows if r['key'][0] == 'COMPONENT'} != parts.keys()):
        raise ValueError('The marker source does not match the active schematic')
    if parts.get(key, {}).get('ComponentType') not in embedded_devices.MARKERS:
        raise ValueError('Target must be a network flag or port')
    if parts[key].get('Locked') or any(
            any(r['properties'].get(field) for field in ('groupId','locked','isLocked'))
            for r in rows if r['key'][1] == key or r['properties'].get('parentId') == key):
        raise ValueError('Marker or attached attribute is locked or grouped')
    model = await marker_contacts.read(w, p, snapshot['source'], rows, native)
    embedded_devices.marker_pins(rows, {key: parts[key]}, model['pins'])
    point = Point(parts[key]['X'], parts[key]['Y'])
    if (any(line['shape'].covers(point) for line in model['segments'])
            or sum(point.equals(Point(pin['point'])) for pin in model['terms'].values()) != 1):
        raise ValueError('For a connected marker, review the full network with schematic_wire_plan and action=rename')
    if (await w.capture(p))['fingerprint'] != snapshot['fingerprint']:
        raise ValueError('Schematic changed during marker inspection')
    return parts, rows, model


async def modify(w, p):
    key = p['primitive_id']
    new = p['new_net']
    if not canonical_net(new):
        raise ValueError('Choose a nonempty network name')
    backup = await w.backup(p)
    before = w.store.get(backup['backup_id'])
    if (before['fingerprint'] != backup['fingerprint']
            or before['fingerprint'] != p.get('expected_fingerprint', before['fingerprint'])):
        raise ValueError('The reviewed marker snapshot is stale')
    parts, rows, model = await _inspect(w, p, before)
    old = parts[key]['Net']
    if old != p.get('expected_net', old) or canonical_net(old) == canonical_net(new):
        raise ValueError('Review the exact old marker name and choose a different new name')
    others = [r.get('Net') for r in model['wires'].values()] + [
        v.get('Net') for k, v in parts.items() if k != key and v.get('ComponentType') in embedded_devices.MARKERS]
    if any(canonical_net(name) in (canonical_net(old), canonical_net(new)) for name in others if name):
        raise ValueError('Refusing to split or merge networks. Use schematic_wire_plan for a complete network')
    expected = deepcopy(list(parts.values()))
    _markers(expected, {key}, old, new, rows)
    target = content_fingerprint(parse_source(_text(rows), before['document'], 'sch'))
    attr = next(r['key'][1] for r in rows if r['key'][0] == 'ATTR'
                and r['properties'].get('parentId') == key and r['properties'].get('key') == 'Name')
    result = dict(**backup, old_net=old, new_net=new, primitive_id=key, persistence_verified=False)
    await w.check_target(p)
    try:
        await w.api(p, 'sch_PrimitiveAttribute.modify', [attr, {'value': new}])
        after = await w.capture(p)
        result['after_fingerprint'] = after['fingerprint']
        current, _, actual = await _inspect(w, p, after)
        if (after['fingerprint'] != target or component_digest(list(current.values())) != component_digest(expected)
                or _plain(actual['wires']) != _plain(model['wires']) or _plain(actual['pins']) != _plain(model['pins'])):
            raise ValueError('Marker readback differs from the reviewed fields, pins or wires')
        result.update(marker=_plain(current[key]), network_names_verified=True, contacts_verified=True)
        review = await w.visual_review({**p, 'primitive_ids': [], 'max_objects': 1000})
        if (await w.capture(p))['fingerprint'] != target:
            raise ValueError('Schematic changed during marker layout review')
        return dict(**result, state='completed' if review['state'] == 'clear' else 'needs_layout', visual_review=review)
    except Exception as exc:
        return dict(**result, state='partial', error=str(exc), recovery='Inspect the current source and backup before any further edit')
