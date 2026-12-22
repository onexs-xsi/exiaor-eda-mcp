"""Persistent semantic capture and side-effect-free schematic part inventory."""
import json

from .check_recovery import _strict_source_comparison
from .host_receipts import NativeResultUnconfirmed
from .native_workflows import native_delta
from .schematic_documents import _metadata
from .schematic_netlist import guarded_schematic_netlist
from .store import fingerprint


SEMANTIC_SNAPSHOT = 'schematic.semantic_snapshot'
NATIVE_NETLIST = 'sch_ManufactureData.getNetlistFile'
NETLIST_WAIT = 120


def save_snapshot(w, snapshot):
    key = w.store.save('snapshot', snapshot)
    return {'snapshot_id': key, 'fingerprint': snapshot['fingerprint'], 'document': snapshot['document'],
            'counts': snapshot['record_counts'], 'warnings': snapshot.get('warnings', []), 'sections': list(snapshot),
            'devices': len(snapshot.get('devices', [])),
            'project_netlist_components': len(snapshot.get('project_netlist', {}).get('components', {}))}


async def read_exact_page(w, p, document_id):
    target = {**p, 'document_id': document_id, 'kind': 'sch'}
    await w.service.activate_target(p['session'], p['project_id'], document_id)
    await w.check_target(target)
    snapshot = await w.capture(target)
    if snapshot.get('warnings') or snapshot['document'].get('project_id') != p['project_id']:
        raise ValueError('Complete source from the selected schematic project is required')
    records = _strict_source_comparison(snapshot['source'], document_id)
    return target, snapshot, records


def _designator_changes(before, after):
    def parts(snapshot):
        return {row['id']: row.get('attributes', {}) for row in snapshot.get('component', [])}

    old, new = parts(before), parts(after)
    return [{'primitive_id': key, 'unique_id': old[key].get('Unique ID'),
             'before': old[key].get('Designator'), 'after': new[key].get('Designator')}
            for key in sorted(old.keys() & new.keys()) if old[key].get('Designator') != new[key].get('Designator')]


async def _observe_sources(w, p, audit):
    observed = {}
    try:
        for document_id, backup_id in audit['backup_ids'].items():
            before = w.store.get(backup_id, kind='document-backup')
            if (before['fingerprint'] != audit['source_before'][document_id]
                    or before['document']['id'] != document_id or before['document']['project_id'] != p['project_id']):
                raise ValueError('Original native netlist backup does not match its dispatch scope')
            _, after, records = await read_exact_page(w, p, document_id)
            changed = (records != _strict_source_comparison(before['source'], document_id)
                       or after['fingerprint'] != before['fingerprint'])
            observed[document_id] = {'before_fingerprint': before['fingerprint'], 'after_fingerprint': after['fingerprint'],
                                     'backup_id': backup_id, 'changed': changed}
            if changed:
                observed[document_id].update(after_snapshot_id=w.store.save('snapshot-native-source-after', after),
                                             records=native_delta(before, after),
                                             designator_changes=_designator_changes(before, after))
                defaults = audit.get('verified_layer_defaults')
                if (defaults and defaults['document_id'] == document_id
                        and defaults['before_fingerprint'] == before['fingerprint']
                        and defaults['after_fingerprint'] == after['fingerprint']
                        and defaults['before_digest'] == fingerprint(json.loads(_strict_source_comparison(before['source'], document_id)))
                        and defaults['after_digest'] == fingerprint(json.loads(records))):
                    observed[document_id]['verified_layer_defaults'] = defaults
    finally:
        await w.service.activate_target(p['session'], p['project_id'], p['document_id'])
    return observed


async def run_semantic_snapshot(w, p):
    p = {**p, 'kind': 'sch', 'semantic': True}
    audit = {'state': 'not_dispatched', 'request_replayed': False}
    job_id = p['_job_id']

    def prepared(dispatch):
        audit.update(dispatch, state='prepared')
        key = w.store.save('snapshot-native-dispatch', audit)
        w.service.jobs.checkpoint(job_id, stage='native_netlist', native_netlist_dispatch_id=key)

    async def call_native(target, path, args):
        try:
            value = await w.api(target, path, args, timeout=NETLIST_WAIT)
        except NativeResultUnconfirmed as error:
            audit.update(state='awaiting_host', request_id=error.request_id)
            raise
        except (RuntimeError, ValueError, TimeoutError):
            audit['state'] = 'native_error'
            raise
        audit['state'] = 'returned'
        return value

    async def netlist_reader(target):
        result, evidence = await guarded_schematic_netlist(w, target, netlist_call=call_native, observe_dispatch=prepared)
        audit['export_artifact_id'] = evidence['artifact_id']
        scope = evidence.get('scope', {}).get('netlist_verification') or {}
        defaults = scope.get('verified_layer_defaults')
        if defaults:
            audit['verified_layer_defaults'] = defaults
        if scope.get('component_identities_match') is True and scope.get('omitted_non_pcb'):
            audit['omitted_non_pcb'] = scope['omitted_non_pcb']
        return result

    result = {'state': 'captured', 'current_state_verified': False}
    snapshot = None
    try:
        snapshot = await w.semantic_snapshot(p, netlist_reader=netlist_reader, layer_audit=audit)
    except (RuntimeError, ValueError, TimeoutError) as error:
        result.update(state='needs_review', error=str(error))

    if audit['state'] == 'awaiting_host':
        result.update(state='incomplete', source_effects={'state': 'unverified', 'reason': 'The original native request has no confirmed result.'})
    elif audit.get('backup_ids'):
        try:
            pages = await _observe_sources(w, p, audit)
            changed = [doc for doc, proof in pages.items() if proof['changed']]
            designators = [{'document_id': doc, **change} for doc in changed for change in pages[doc]['designator_changes']]
            result['source_effects'] = {'state': 'changed' if changed else 'unchanged', 'changed_pages': changed,
                                        'designator_changes': designators[:10], 'designator_change_count': len(designators),
                                        'artifact_id': w.store.save('snapshot-native-source-effects', {'pages': pages, 'native_netlist': audit})}
            reconciled = (snapshot is not None and len(pages) == 1 and changed == [p['document_id']] and not designators
                          and pages[changed[0]].get('verified_layer_defaults')
                          and snapshot['fingerprint'] == pages[changed[0]]['after_fingerprint'])
            if audit.get('verified_layer_defaults') and not reconciled:
                result.update(state='needs_review', error='Source changed again after netlist layer verification.')
                snapshot = None
            elif reconciled:
                result['source_effects'].update(state='verified_layer_defaults',
                                                verified_layer_defaults=audit['verified_layer_defaults'])
                result['current_state_verified'] = True
            elif changed:
                result.update(state='needs_review', error='Source changed during semantic capture. Inspect the original native receipt and page changes.')
                snapshot = None
            else:
                result['current_state_verified'] = True
        except (RuntimeError, ValueError, TimeoutError) as error:
            result.update(state='needs_review', source_effects={'state': 'unverified', 'error': str(error)})
            snapshot = None
    if snapshot is not None:
        result.update(save_snapshot(w, snapshot))
        if snapshot.get('warnings') or 'project_netlist' not in snapshot:
            result['state'] = 'needs_review'
    result.update(native_netlist=audit, request_replayed=False,
                  recovery='Query this job and its evidence. Inspect any observed changes before starting another capture.')
    return result


def attach_host_receipt(service, status):
    """Read the receipt of the original native request, including after its deadline."""
    progress = status.get('progress') or {}
    result = status.get('result')
    audit = result.get('native_netlist', {}) if isinstance(result, dict) else {}
    key = audit.get('request_id') or progress.get('native_request_id')
    if key is None:
        return status
    request = service.host_receipts.get(key) or {}
    expected = (status['id'], status.get('session'), status.get('project_id'), status.get('document_id'), NATIVE_NETLIST)
    if expected != tuple(request.get(field) for field in ('snapshot_job_id', 'session', 'project_id', 'document_id', 'path')):
        return status
    receipt = request.get('receipt') or {}
    return {**status, 'native_receipt': {'state': 'received' if receipt else 'awaiting_host', 'request_id': key,
                                        'artifact_id': receipt.get('artifact_id'), 'request_replayed': False}}


def _inventory_parts(snapshot, rows):
    records = snapshot.get('component', [])
    source = {row['id']: row.get('attributes', {}) for row in records}
    if (len(source) != len(records) or not isinstance(rows, list)
            or any(not isinstance(row, dict) for row in rows) or len(rows) != len(source)
            or {row.get('PrimitiveId') for row in rows} != set(source)):
        raise ValueError('Part inventory requires complete native/source component coverage')

    parts = []
    for row in rows:
        if row.get('ComponentType') != 'part':
            continue
        pid = row['PrimitiveId']
        attrs = source[pid]
        ref, uid = row.get('Designator'), row.get('UniqueId')
        bom, pcb = row.get('AddIntoBom'), row.get('AddIntoPcb')
        if any(attrs.get(field) not in (None, '', native) for field, native in [('Designator', ref), ('Unique ID', uid)]):
            raise ValueError(f'Part inventory source and native identity differ for {pid}')
        if not isinstance(bom, bool) or not isinstance(pcb, bool):
            raise ValueError(f'Part inventory cannot establish both assembly flags for {pid}')
        parts.append({'primitive_id': pid, 'document_id': snapshot['document']['id'], 'designator': ref, 'unique_id': uid,
                      'subpart': row.get('SubPartName'), 'manufacturer': row.get('Manufacturer') or attrs.get('Manufacturer'),
                      'manufacturer_part': row.get('ManufacturerId') or attrs.get('Manufacturer Part'),
                      'supplier': row.get('Supplier') or attrs.get('Supplier'), 'supplier_part': row.get('SupplierId') or attrs.get('Supplier Part'),
                      'add_into_bom': bom, 'add_into_pcb': pcb})
    return parts


async def capture_part_inventory(w, p):
    metadata = await _metadata(w, p)
    selected = metadata['detail']['page']
    max_pages = p.get('max_pages', 20)
    if type(max_pages) is not int or not 1 <= max_pages <= 50 or len(selected) > max_pages:
        raise ValueError('All schematic pages must fit max_pages (1..50); no partial inventory')
    pages, parts, sources = [], [], {}
    try:
        for page in selected:
            document_id = page['uuid']
            target, snapshot, records = await read_exact_page(w, p, document_id)
            rows = await w.api(target, 'sch_PrimitiveComponent.getAll')
            page_parts = _inventory_parts(snapshot, rows)
            parts.extend(page_parts)
            pages.append({'document_id': document_id, 'name': page.get('name'), 'fingerprint': snapshot['fingerprint'],
                          'part_count': len(page_parts)})
            sources[document_id] = records
        for page in pages:
            _, snapshot, records = await read_exact_page(w, p, page['document_id'])
            if snapshot['fingerprint'] != page['fingerprint'] or records != sources[page['document_id']]:
                raise ValueError('Source changed during read-only part inventory')
    finally:
        await w.service.activate_target(p['session'], p['project_id'], p['document_id'])
    if await _metadata(w, p) != metadata:
        raise ValueError('Schematic page inventory changed during read-only part capture')
    summary = {'state': 'inventoried', 'project_id': p['project_id'], 'schematic_id': p['schematic_id'],
               'pages': pages, 'part_count': len(parts), 'fingerprint': fingerprint(pages),
               'bom_count': sum(row['add_into_bom'] for row in parts), 'pcb_count': sum(row['add_into_pcb'] for row in parts),
               'current_state_verified': True, 'source_read_only': True, 'manufacturing_export_used': False}
    return {**summary, 'artifact_id': w.store.save('schematic-part-inventory', {**summary, 'parts': parts}),
            'read_hint': 'Read part rows with artifact_slice path ["parts"].'}
