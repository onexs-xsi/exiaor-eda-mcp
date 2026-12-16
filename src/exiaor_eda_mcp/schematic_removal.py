"""Remove reviewed, unconnected schematic instances without deleting library assets."""
import asyncio
from collections import Counter

from . import embedded_devices, schematic_source_job as common
from .document_source import content_fingerprint, parse_source
from .schematic_graphics import _guard
from .schematic_pose import _pin_model, _wire_model
from .schematic_reopen import component_digest
from .schematic_wires import contacts, terminals
from .source_handoff import _hydrate, _text
from .store import fingerprint
from .text_patch import source_records

WORKFLOW = 'schematic-component-remove'


def _prune(rows, remove, pins):
    """Only directly owned attributes may disappear with a reviewed component."""
    owned = {r['key'][1] for r in rows if r['key'][0] == 'ATTR' and r['properties'].get('parentId') in remove}
    deleted = remove | owned
    links = deleted | pins
    result = []
    for row in rows:
        kind, key = row['key']
        props = row['properties']
        if 'BUS' in kind or kind in ('NETLABEL', 'PORT', 'GROUP', 'BLOCK'):
            raise ValueError('Cannot establish all component dependencies on this page')
        if key in deleted:
            if (kind != ('COMPONENT' if key in remove else 'ATTR') or props.get('locked') or props.get('isLocked')
                    or props.get('groupId') or props.get('key') == 'Relevance' and props.get('value') not in ('', '[]')
                    or key in remove and props.get('parentId')):
                raise ValueError('Component or attached record is locked, grouped or referenced')
            continue
        if any(props.get(k) in links for k in ('parentId', 'componentId', 'groupId', 'lineGroup')):
            raise ValueError('Additional records depend on a component, its pins or attributes')
        result.append(row)
    return _text(result)


def _model(parts, pins, page, wires):
    return dict(components=component_digest(parts), pins=_pin_model(pins),
                wires=_wire_model(page, wires), contacts=fingerprint(contacts(page, terminals(parts, pins))))


def build(page, parts, pins, wires, proof, requested):
    if (not isinstance(requested, list) or not 1 <= len(requested) <= 32
            or any(not isinstance(v, str) or not v.strip() for v in requested)
            or len(set(requested)) != len(requested)):
        raise ValueError('Specify 1..32 distinct component primitive IDs')
    remove = set(requested)
    terms = terminals(parts, pins)
    if not remove <= pins.keys():
        raise ValueError('An instance does not belong to this page')
    geometry = contacts(page, terms)
    _wire_model(page, wires)
    occupied = {pin for ids in geometry['pins'].values() for pin in ids}
    locations = Counter(tuple(term['point']) for term in terms.values())
    refs = Counter(c.get('Designator') for c in parts if c['ComponentType'] == 'part')
    preview, removed_pins = [], set()
    for part in parts:
        key = part['PrimitiveId']
        if key not in remove:
            continue
        ref, kind = part.get('Designator'), part['ComponentType']
        if kind == 'sheet':
            raise ValueError('A sheet frame is never a removal target')
        if part.get('Locked') or part.get('IsLocked') or not pins[key]:
            raise ValueError('A locked instance or one without verified pins cannot be removed')
        if kind == 'part' and (not ref or refs[ref] != 1):
            raise ValueError('Cannot remove a multi-unit or ambiguous designator')
        ids = sorted(pin['PrimitiveId'] for pin in pins[key])
        for pin in ids:
            if pin in occupied or locations[tuple(terms[pin]['point'])] != 1:
                raise ValueError('Disconnect reviewed wires or coincident pins before removing this instance')
            if terms[pin]['no_connect'] is not False:
                raise ValueError('NC marks need a separate review before component removal')
        removed_pins.update(ids)
        preview.append(dict(primitive_id=key, component_type=kind, designator=ref, name=part.get('Name'),
                            unique_id=part.get('UniqueId'), device=(part.get('Component') or {}).get('uuid'),
                            marker_net=part.get('Net') if kind in embedded_devices.MARKERS else None,
                            terminal_ids=ids))
    source, _ = _hydrate(page['source'], parts, proof['embedded_ids'])
    rows = source_records(source)
    doc = page['document']['id']
    _guard(rows, doc)
    source = _prune(rows, remove, removed_pins)
    _guard(source_records(source), doc)
    parsed = parse_source(source, page['document'], 'sch')
    remaining = [part for part in parts if part['PrimitiveId'] not in remove]
    wanted = _model(remaining, {k: v for k, v in pins.items() if k not in remove}, parsed, wires)
    if wanted['contacts'] != fingerprint(geometry):
        raise ValueError('Removal changed electrical contacts')
    preview.sort(key=lambda item: item['primitive_id'])
    return source, preview, wanted, content_fingerprint(parsed)


async def preview(service, p):
    w = service.workflows
    p, identity, group, opened, before, parts, proof, pins, wires = await common.inspect(w, p)
    _, changes, wanted, target = await asyncio.to_thread(build, before, parts, pins, wires, proof, p.get('primitive_ids'))
    await common.check_preview(w, p, identity, group, opened, before)
    sibling_ids = [doc for doc, _ in opened if doc != p['document_id']]
    plan = dict(sibling_ids=sibling_ids, workflow=WORKFLOW, identity=identity, fingerprint=before['fingerprint'], proof=proof,
                remove=changes, target_fingerprint=target, wanted=wanted)
    return dict(state='planned', sibling_ids=sibling_ids, plan_id=w.store.save(WORKFLOW, plan), fingerprint=before['fingerprint'],
                schematic_id=group, remove=changes, remaining_components=len(parts) - len(changes),
                wire_count=len(wires), scope='Only the listed page instances. Review BOM and cross-sheet nets separately.')


def prepare(service, p):
    if p.get('allow_remove') is not True or 'primitive_ids' in p:
        raise ValueError('Confirm the exact preview with allow_remove=true. Do not send replacement IDs')
    return common.prepare(service, p, WORKFLOW)


async def apply(w, p, before, components, group, checkpoint, exact_scope, progress):
    plan = common.load(w.service, p, WORKFLOW)
    proof, pins, wires = await embedded_devices.measure(w, p, before['source'], components)
    if proof != plan['proof']:
        raise ValueError('Electrical model changed after removal review')
    ids = [item['primitive_id'] for item in plan['remove']]
    source, changes, wanted, target = await asyncio.to_thread(build, before, components, pins, wires, proof, ids)
    if plan['target_fingerprint'] != target or plan['remove'] != changes or plan['wanted'] != wanted:
        raise ValueError('Removal preview no longer matches the schematic')
    remaining = [c for c in components if c['PrimitiveId'] not in ids]
    after, defaults, receipt = await common.write(w, p, before, group, checkpoint, exact_scope, progress,
                                                  source, WORKFLOW, 'component_remove', components=remaining)
    current = await w.api(p, 'sch_PrimitiveComponent.getAll')
    result, pins, wires = await embedded_devices.measure(w, p, after['source'], current)
    if (result['project_digest'] != proof['project_digest'] or result['wire_digest'] != proof['wire_digest']
            or _model(current, pins, after, wires) != wanted):
        raise ValueError('Surviving components, pins or wires differ from the reviewed model')
    details = dict(plan_id=p['plan_id'], edit_backup_id=progress['edit_backup_id'],
                   original_fingerprint=plan['fingerprint'], removed=changes, empty_wire_attributes=defaults,
                   remaining_components=len(current), surviving_pins_and_wires_unchanged=True)
    w.store.operation_receipt(receipt, dict(job_id=p['_job_id'], state='read_back', **details))
    return after, current, result, details


async def check_disk(w, p, group, parts, details):
    """Independently require tombstoned instances and their attributes to be gone."""
    index = await w.service.cli_host.active_index(p)
    doc = p['document_id']
    docs = await asyncio.to_thread(embedded_devices._saved, index, group, doc, p.get('_page_cache'))
    page = docs['SCH_PAGE'][doc]
    gone = {item['primitive_id'] for item in details['removed']}
    if (set(page.get('COMPONENT', {})) != {part['PrimitiveId'] for part in parts}
            or any(r.get('parentId') in gone for r in page.get('ATTR', {}).values())
            or index != await w.service.cli_host.active_index(p)):
        raise ValueError('Saved component inventory or removed attribute ownership differs from the edit')
    details['removal_on_disk_verified'] = True
