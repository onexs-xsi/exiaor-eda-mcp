"""Bounded, cross-page index using manufacturing identity rather than label guesses."""
from collections import defaultdict
import re

from .page_workflows import selected_schematic
from .store import fingerprint


def expand_bus(name):
    """Only unambiguous bracket ranges; membership is separately matched to native nets."""
    match = re.fullmatch(r'([A-Za-z_][A-Za-z0-9_]*)\[(\d+):(\d+)\]', str(name))
    if not match:
        return None
    start, end = int(match[2]), int(match[3])
    if abs(end-start) >= 256:
        return None
    step = 1 if end >= start else -1
    return [match[1]+str(i) for i in range(start, end+step, step)]


def build_project_index(snapshots, project_id, schematic_id):
    if not snapshots or len(snapshots) > 50:
        raise ValueError('A bounded set of 1..50 schematic pages is required')
    parts, warnings, pages, buses = {}, [], [], []
    baseline = snapshots[0].get('project_netlist', {}).get('components')
    if not isinstance(baseline, dict):
        raise ValueError('Native manufacturing netlist is missing')
    netlist_hash = fingerprint(baseline)
    for snapshot in snapshots:
        document = snapshot['document']
        if document.get('project_id') != project_id:
            raise ValueError('Snapshot belongs to a different project')
        if any(page['document_id'] == document['id'] for page in pages):
            raise ValueError('Duplicate page capture')
        if fingerprint(snapshot.get('project_netlist', {}).get('components')) != netlist_hash:
            raise ValueError('Manufacturing netlist changed across page captures')
        pages.append({'document_id': document['id'], 'fingerprint': snapshot['fingerprint']})
        warnings.extend(snapshot.get('warnings', []))
        source_ids = {row.get('id') for row in snapshot.get('records', []) if row.get('type') == 'COMPONENT'}
        runtime_ids = {row.get('PrimitiveId') for row in snapshot.get('components_runtime', snapshot.get('devices', []))}
        if source_ids != runtime_ids:
            warnings.append(f'Source/runtime component coverage differs on page {document["id"]}')
        for component in snapshot.get('devices', []):
            if component.get('PrimitiveId') not in source_ids:
                warnings.append(f'Runtime component absent from source on page {document["id"]}: {component.get("PrimitiveId")}')
                continue
            uid = component.get('UniqueId')
            native = baseline.get(uid)
            if not uid or not native or native.get('props', {}).get('Designator') != component.get('Designator'):
                warnings.append(f'Unmapped identity on page {document["id"]}: {component.get("PrimitiveId")}')
                continue
            row = parts.setdefault(uid, {'id': uid, 'ref': component.get('Designator', ''),
                'manufacturer_part': native.get('props', {}).get('Manufacturer Part', ''), 'instances': [], 'pins': {}})
            pins = component.get('pins', [])
            numbers = [str(pin['PinNumber']) for pin in pins if pin.get('PinNumber') is not None]
            instance = {'document_id': document['id'], 'primitive_id': component['PrimitiveId'],
                        'subpart': component.get('SubPartName'), 'pin_numbers': numbers}
            row['instances'].append(instance)
            if not numbers:
                warnings.append(f'No measured pin ownership for {component.get("Designator")} / {component["PrimitiveId"]}')
            for number in numbers:
                native_pin = native.get('pinInfoMap', {}).get(number)
                if native_pin is None:
                    warnings.append(f'Pin {number} absent from manufacturing identity {uid}')
                    continue
                pin = row['pins'].setdefault(number, {'number': number, 'name': native_pin.get('name', ''),
                    'net': native_pin.get('net') or '', 'locations': []})
                pin['locations'].append({k: instance[k] for k in ('document_id', 'primitive_id', 'subpart')})
        for bus in snapshot.get('buses', []):
            name = bus.get('BusName', '')
            members = expand_bus(name)
            buses.append({'document_id': document['id'], 'primitive_id': bus.get('PrimitiveId'), 'name': name,
                          'members': members, 'interpretation': 'bracket_range' if members else 'unknown'})
    nets = defaultdict(list)
    for uid, part in parts.items():
        for number, pin in part['pins'].items():
            if pin['net']:
                nets[pin['net']].append({'id': uid, 'ref': part['ref'], 'pin': number, 'locations': pin['locations']})
    for bus in buses:
        bus['unresolved_members'] = [name for name in bus['members'] or [] if name not in nets]
        bus['connectivity_verified'] = False  # name expansion alone cannot prove bus taps/entry geometry
    for uid, part in parts.items():
        missing = sorted(set(baseline[uid].get('pinInfoMap', {}))-set(part['pins']))
        if missing:
            warnings.append(f'Manufacturing pins not assigned to captured units for {part["ref"]}: {", ".join(missing[:20])}')
    unmapped = sorted(set(baseline)-set(parts))
    if unmapped:
        warnings.append(f'{len(unmapped)} manufacturing component identities could not be located in captured pages')
    return {'artifact_type': 'schematic-project-index', 'state': 'incomplete' if warnings else 'indexed',
            'project_id': project_id, 'schematic_id': schematic_id, 'scope': 'selected_schematic_all_pages',
            'pages': pages, 'parts': parts, 'nets': dict(nets), 'buses': buses,
            'fingerprint': fingerprint({'pages': pages, 'netlist': netlist_hash}), 'netlist_fingerprint': netlist_hash,
            'warnings': sorted(set(warnings)), 'unmapped_component_ids': unmapped,
            'limits': ['Native manufacturing nets determine connectivity; equal label text is not independently merged.',
                       'Hierarchy and bus entry connectivity are not proven by names. Bus ranges expose declared members only.',
                       'Captures are sequential and revalidated, not an atomic host transaction.']}


def query_index(index, refs=None, nets=None, offset=0, limit=10, include_pins=False):
    if index.get('artifact_type') != 'schematic-project-index':
        raise ValueError('Expected a schematic project index')
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError('offset >=0 and limit 1..10 required')
    refs, nets = set(refs or []), set(nets or [])
    selected = {uid for uid, part in index['parts'].items() if part['ref'] in refs}
    for net in nets:
        selected.update(peer['id'] for peer in index['nets'].get(net, []))
    if not refs and not nets:
        selected = set(index['parts'])
    ordered = sorted(selected, key=lambda uid: (index['parts'][uid]['ref'], uid))
    rows = []
    for uid in ordered[offset:offset+limit]:
        part = index['parts'][uid]
        row = {k: v for k, v in part.items() if k not in ('pins', 'instances')}
        row.update(instances=part['instances'][:20], instances_total=len(part['instances']),
                   pin_count=len(part['pins']), nets=sorted({pin['net'] for pin in part['pins'].values() if pin['net']})[:50])
        if include_pins:
            row['pins'] = list(part['pins'].values())[:100]
            row['pins_truncated'] = len(part['pins']) > 100
        rows.append(row)
    return {'state': index['state'], 'project_id': index['project_id'], 'schematic_id': index['schematic_id'],
            'fingerprint': index['fingerprint'], 'freshness': 'stored_snapshot', 'total': len(ordered), 'offset': offset,
            'items': rows, 'next_offset': offset+limit if offset+limit < len(ordered) else None,
            'missing_refs': sorted(refs-{part['ref'] for part in index['parts'].values()}),
            'missing_nets': sorted(nets-set(index['nets'])), 'warnings': index['warnings'][:10],
            'warnings_total': len(index['warnings']), 'limits': index['limits']}


async def capture_index(w, p):
    await w.check_target(p)
    boards = await w.api(p, 'dmt_Board.getAllBoardsInfo')
    schematic = selected_schematic(boards, p['project_id'], p['schematic_id'], p['document_id'])
    page_ids = [page['uuid'] for page in schematic['page']]
    max_pages = p.get('max_pages', 20)
    if type(max_pages) is not int or not 1 <= max_pages <= 50 or not 1 <= len(page_ids) <= max_pages:
        raise ValueError('All schematic pages must fit max_pages (1..50); no silent partial index')
    snapshots = []
    error = None
    try:
        for page_id in page_ids:
            w.service.jobs.checkpoint(p.get('_job_id'), stage='capture_project_pages', completed_pages=len(snapshots), total_pages=len(page_ids))
            q = {**p, 'document_id': page_id, 'kind': 'sch', 'semantic': True, 'include_pins': True}
            await w.service.activate_target(p['session'], p['project_id'], page_id)
            snapshot = await w.semantic_snapshot(q)
            snapshot['buses'] = await w.api(q, 'sch_PrimitiveBus.getAll')
            if not isinstance(snapshot['buses'], list):
                raise ValueError('Host did not return a bus list')
            snapshots.append(snapshot)
        for snapshot in snapshots:
            page_id = snapshot['document']['id']
            await w.service.activate_target(p['session'], p['project_id'], page_id)
            if (await w.capture({**p, 'document_id': page_id}))['fingerprint'] != snapshot['fingerprint']:
                raise ValueError('Page changed during project indexing; retry on stable pages')
        if (await w.api({**p, 'document_id': page_ids[-1]}, 'dmt_Board.getAllBoardsInfo')) != boards:
            raise ValueError('Page inventory changed during project indexing')
        last = await w.netlist({**p, 'document_id': page_ids[-1]})
        if fingerprint(last['components']) != fingerprint(snapshots[-1].get('project_netlist', {}).get('components')):
            raise ValueError('Manufacturing netlist changed during final validation')
    except BaseException as exc:
        error = exc
        raise
    finally:
        try:
            await w.service.activate_target(p['session'], p['project_id'], p['document_id'])
        except Exception:
            if error is None:
                raise
    index = build_project_index(snapshots, p['project_id'], p['schematic_id'])
    key = w.store.save('schematic-project-index', index)
    return {'index_id': key, **query_index(index), 'page_count': len(index['pages']),
            'net_count': len(index['nets']), 'bus_count': len(index['buses']), 'buses': index['buses'][:10],
            'bus_details': 'Use eda_artifact_slice with index_id and path ["buses"] for remaining buses.'}


def query_saved(w, p):
    return {'index_id': p['index_id'], **query_index(w.store.get(p['index_id']), p.get('refs'), p.get('nets'),
                                                    p.get('offset', 0), p.get('limit', 10), p.get('include_pins', False))}
