"""Guarded replacement of ordinary schematic instances without an editor-wide save."""
import asyncio
from collections import Counter
from hashlib import sha256
import math
import re

from . import switch_replacement as switches
from .document_source import component_content, parse_source
from .jobs import JobCancelled
from .layout_workflows import normalize_wire_attribute_order
from .replacement_topology import LINE_COORDINATES, contact_signature, plan_terminal_lines, point, source_wires
from .store import fingerprint
from .text_patch import source_records


NATIVE_PATH = 'sch_SourcePrimitiveComponent.replace'
PLAN_KIND = 'schematic-component-replacement'
PRESERVED = ('Designator', 'UniqueId', 'X', 'Y', 'Rotation', 'Mirror', 'AddIntoBom', 'AddIntoPcb')
SELECTOR = ('primitive_id', 'library_uuid', 'device_uuid')


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'Replacement requires {label}')
    return value


def _reference(value, label):
    if not isinstance(value, dict):
        raise ValueError(f'Replacement cannot resolve {label}')
    return {key: _text(value.get(key), f'{label} {key}') for key in ('uuid', 'libraryUuid')}


def _pin_positions(rows, number, coordinates):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 256:
        raise ValueError('Replacement requires a complete bounded pin inventory')
    result = {}
    for row in rows:
        pin = _text(row.get(number), 'an explicit pin number')
        position = [row.get(key) for key in coordinates]
        if pin in result or any(type(value) not in (int, float) or not math.isfinite(value) for value in position):
            raise ValueError('Replacement pin numbers or geometry are ambiguous')
        result[pin] = [round(value, 6) for value in position]
    return result


async def _geometry(w, p, owner, ref, extra=(), *, cached=False):
    args = [ref['uuid'], ref['libraryUuid'], *extra]
    value = await w.api(p, f'{owner}.getGeometry', args)
    if value is None and cached and ref['libraryUuid'] != 'project':
        value = await w.api(p, f'{owner}.getGeometry', [ref['uuid'], 'project', *extra])
    if not isinstance(value, dict) or value.get('uuid') != ref['uuid']:
        raise ValueError(f'Replacement cannot verify exact {owner} geometry')
    return value


def _footprint_signature(geometry):
    return fingerprint({'body': geometry.get('bodyBBox'), 'full': geometry.get('fullBBox'),
                        'pads': sorted(({k: v for k, v in pad.items() if k != 'padId'} for pad in geometry['pads']),
                                       key=lambda pad: pad['padNumber'])})


async def _component(w, p, primitive):
    result = await w.api(p, 'sch_PrimitiveComponent.get', [primitive])
    if not isinstance(result, dict) or result.get('PrimitiveId') != primitive or result.get('ComponentType') != 'part':
        raise ValueError('Replacement requires exactly one ordinary component on the target page')
    for key in ('Designator', 'UniqueId', 'SubPartName'):
        _text(result.get(key), key)
    return result


async def _instance_pins(w, p, primitive):
    rows = await w.api(p, 'sch_PrimitiveComponent.getAllPinsByPrimitiveId', [primitive])
    positions = _pin_positions(rows, 'PinNumber', ('X', 'Y'))
    no_connects = {row['PinNumber']: row.get('NoConnected') for row in rows}
    if any(type(value) is not bool for value in no_connects.values()):
        raise ValueError('Replacement requires native No-Connect readback for every pin')
    pin_ids = {row['PinNumber']: row.get('PrimitiveId') for row in rows}
    if (any(not isinstance(key, str) or not key.startswith(primitive + '-') for key in pin_ids.values())
            or len(set(pin_ids.values())) != len(rows)):
        raise ValueError('Replacement cannot resolve native pin ownership')
    return positions, no_connects, pin_ids


def _verify_nc_records(snapshot, positions, no_connects, pin_ids):
    numbers = {identity: number for number, identity in pin_ids.items()}
    seen, marked = set(), set()
    for row in snapshot['records']:
        props = row['properties']
        number = numbers.get(props.get('parentId')) if row['type'] == 'ATTR' and props.get('key') == 'NO_CONNECT' else None
        if number is None:
            continue
        if (number in seen or props.get('value') not in ('yes', 'no')
                or point(props.get('x'), -props['y'] if type(props.get('y')) in (int, float) else None)
                != tuple(positions[number])):
            raise ValueError('Replacement cannot verify the original or restored NC source marker')
        seen.add(number)
        if props['value'] == 'yes':
            marked.add(number)
    if marked != {number for number, enabled in no_connects.items() if enabled}:
        raise ValueError('Replacement NC source markers differ from native pin flags')


def _new_anchors(component, old, new, actual):
    if old == new:
        return actual
    if any(old[n][2] % 360 != new[n][2] % 360 for n in old):
        raise ValueError('Replacement changes the local orientation of a numbered pin')
    origin = point(component.get('X'), component.get('Y'))
    # Infer the mapping from measured absolute pins, including mirrored or
    # rotated instances. Collinear pins must still determine the new positions.
    candidates = set()
    for x_axis, y_axis in ((0, 1), (1, 0)):
        for x_sign, y_sign in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            def absolute(pin):
                return point(origin[0] + x_sign * pin[x_axis], origin[1] + y_sign * pin[y_axis])
            if all(absolute(pin) == tuple(actual[n]) for n, pin in old.items()):
                candidates.add(tuple((n, absolute(pin)) for n, pin in sorted(new.items())))
    if len(candidates) != 1:
        raise ValueError('Replacement cannot determine the target pin positions from the measured instance pose')
    return {n: list(anchor) for n, anchor in candidates.pop()}


async def _preflight_item(w, p):
    primitive = _text(p.get('primitive_id'), 'primitive_id')
    component = await _component(w, p, primitive)
    library = _text(p.get('library_uuid'), 'library_uuid')
    device_id = _text(p.get('device_uuid'), 'device_uuid')
    replacement = await w.api(p, 'lib_Device.get', [device_id, library])
    if not isinstance(replacement, dict) or replacement.get('uuid') != device_id or replacement.get('libraryUuid') != library:
        raise ValueError('Replacement device does not resolve to the exact specified library and UUID')
    name = _text(replacement.get('name'), 'the replacement device name')
    parts = replacement.get('subPartNames')
    if not isinstance(parts, list) or len(parts) != 1:
        raise ValueError('Replacement requires an unambiguous single-unit target device')
    subpart = _text(parts[0], 'target subpart name')
    association = replacement.get('association') or {}
    symbol = _reference(association.get('symbol'), 'target symbol')
    footprint = _reference(association.get('footprint'), 'target footprint')
    old_symbol = _reference(component.get('Symbol'), 'source instance symbol')
    old_geometry = await _geometry(w, p, 'lib_Symbol', old_symbol, (component['SubPartName'],), cached=True)
    new_geometry = await _geometry(w, p, 'lib_Symbol', symbol, (subpart,))
    old_pins = _pin_positions(old_geometry.get('pins'), 'pinNumber', ('x', 'y', 'rotation'))
    new_pins = _pin_positions(new_geometry.get('pins'), 'pinNumber', ('x', 'y', 'rotation'))
    package_geometry = await _geometry(w, p, 'lib_Footprint', footprint)
    pads = _pin_positions(package_geometry.get('pads'), 'padNumber', ('x', 'y'))
    actual_pins, no_connects, pin_ids = await _instance_pins(w, p, primitive)
    if old_pins.keys() != new_pins.keys() or actual_pins.keys() != old_pins.keys() or pads.keys() != new_pins.keys():
        return {'state': 'blocked', 'reason': 'Replacement requires the same numbered symbol pins and target pads',
                'source_pin_count': len(actual_pins), 'target_pin_count': len(new_pins),
                'target_pad_count': len(pads)}
    switch = None
    try:
        if 'switch_contacts' in p:
            switch = switches.plan(p['switch_contacts'], component, replacement, old_geometry, new_geometry,
                                   old_pins, new_pins, actual_pins, no_connects)
            anchors = switches.pin_positions(actual_pins)
        else:
            anchors = _new_anchors(component, old_pins, new_pins, actual_pins)
    except ValueError as error:
        return {'state': 'blocked', 'reason': str(error)}
    allow_staged_same_anchor = p.get('allow_staged_same_anchor', False)
    if allow_staged_same_anchor and anchors != actual_pins:
        return {'state': 'blocked', 'reason': 'The explicitly reviewed staged path requires every numbered pin anchor to match'}
    props = replacement.get('property') or {}
    expected = {key: props[name] for key, name in (('ManufacturerId', 'manufacturerId'), ('SupplierId', 'supplierId'))
                if isinstance(props.get(name), str) and props[name]}
    package = await w.api(p, 'lib_Footprint.get', [footprint['uuid'], footprint['libraryUuid']])
    if (not isinstance(package, dict) or package.get('uuid') != footprint['uuid']
            or package.get('libraryUuid') != footprint['libraryUuid']):
        raise ValueError('Replacement cannot resolve the exact target footprint name')
    family = re.fullmatch(r'([RC])[0-9]+', component['Designator'], flags=re.I)
    target_family = str(props.get('designator', '')).upper().rstrip('?')
    passive_fallback = (family is not None and family[1].upper() == target_family
                        and set(new_pins) == {'1', '2'} and not any(no_connects.values()))
    stage_supported = ((allow_staged_same_anchor or passive_fallback or switch is not None)
                       and all(type(component.get(key)) is bool for key in ('AddIntoBom', 'AddIntoPcb')))
    return {'state': 'planned', 'primitive_id': primitive, 'original': {key: component.get(key) for key in PRESERVED},
            'pin_positions': actual_pins, 'symbol_pins': new_pins, 'pads': pads,
            'target_pin_positions': anchors, 'no_connects': no_connects, 'stage_supported': stage_supported,
            **({'switch': switch} if switch else {}),
            **({'allow_staged_same_anchor': True} if allow_staged_same_anchor else {}),
            **({'nc_pin_ids': pin_ids} if any(no_connects.values()) else {}),
            'footprint_signature': _footprint_signature(package_geometry),
            'target': {'uuid': device_id, 'library_uuid': library, 'name': name, 'subpart': subpart,
                       'footprint': footprint, 'footprint_name': _text(package.get('name'), 'target footprint name'),
                       'identity_properties': expected}}


async def _terminal_inventory(w, p, snapshot, selected, aliases=None, *, switches_by_id=None, replaced=False, context=None):
    if context is None:
        context = await w.native_measurements(p, snapshot, include_boxes=False)
    if switches_by_id:
        await switches.check_networks(w, p, snapshot, context, switches_by_id, replaced=replaced)
    terminals = {}
    for primitive, rows in context['all_component_pins'].items():
        original = (aliases or {}).get(primitive, primitive)
        for row in rows:
            key = (original, row['PinNumber'] if original in selected else row['PrimitiveId'])
            if key in terminals:
                raise ValueError('Replacement cannot uniquely identify every native terminal')
            terminals[key] = (point(row['X'], row['Y']), row['NoConnected'])
    return terminals


def _require_isolated_nc(signature, selected):
    associations, joined = signature
    mapped = {identity: groups for identity, groups, _ in associations}
    if (any(identity not in mapped or mapped[identity] for identity in selected)
            or any(selected.intersection(peers) for peers in joined)):
        raise ValueError('Replacement NC anchors must be isolated from wires and other pins')


async def _preflight(w, p, requests):
    await w.check_target(p)
    before = await w.capture(p)
    if before.get('kind') not in ('sch', 'schematic') or before.get('warnings'):
        raise ValueError('Replacement requires a complete native schematic source')
    items = []
    for selection in requests:
        item = await _preflight_item(w, {**p, **selection})
        if item['state'] == 'blocked':
            return {**item, 'primitive_id': selection['primitive_id'], 'requires_attention': True}
        items.append({**item, 'line_edits': []})
    if len({item['original']['UniqueId'] for item in items}) != len(items):
        raise ValueError('Replacement batch contains ambiguous Unique IDs')
    reviewed = {item['primitive_id']:item['switch'] for item in items if 'switch' in item}
    if reviewed and len(reviewed) != len(items):
        raise ValueError('Use a separate batch for explicitly reviewed switches')
    prior = None
    context = None
    if 'previous_switch_job_id' in p:
        if len(items) != 1 or not reviewed:
            raise ValueError('Select only the remaining switch')
        context = await w.native_measurements(p, before, include_boxes=False)
    elif 'expected_fingerprint' in p and p['expected_fingerprint'] != before['fingerprint']:
        raise ValueError('Stale replacement page')
    moves = {(item['primitive_id'], number): tuple(target)
             for item in items if 'switch' not in item for number, target in item['target_pin_positions'].items()
             if target != item['pin_positions'][number]}
    nc = {(item['primitive_id'], number) for item in items for number, enabled in item['no_connects'].items() if enabled}
    if moves or nc:
        selected = {item['primitive_id'] for item in items}
        terminals = await _terminal_inventory(w, p, before, selected, switches_by_id=reviewed, context=context)
        wires = source_wires(before)
        modified = set()
        try:
            if nc:
                _require_isolated_nc(contact_signature(wires, terminals), nc)
                for item in items:
                    if 'nc_pin_ids' in item:
                        _verify_nc_records(before, item['pin_positions'], item['no_connects'], item['nc_pin_ids'])
            if moves:
                # Check the prospective graph for the whole batch and its individual edits.
                plan_terminal_lines(wires, terminals, moves)
                for item in items:
                    selected_moves = {key: target for key, target in moves.items() if key[0] == item['primitive_id']}
                    edits = plan_terminal_lines(wires, terminals, selected_moves)
                    if modified.intersection(edit['line_id'] for edit in edits):
                        raise ValueError('Replacement batch contains a shared terminal line')
                    modified.update(edit['line_id'] for edit in edits)
                    item['line_edits'] = edits
        except ValueError as error:
            return {'state': 'blocked', 'reason': str(error), 'requires_attention': True}
    if context is not None:
        from . import switch_recovery
        prior = await switch_recovery.verify(w, p, before, items, context)
    if (await w.capture(p))['fingerprint'] != before['fingerprint']:
        raise ValueError('Schematic changed during replacement preflight')
    result = {'state': 'planned', 'document': before['document'], 'fingerprint': before['fingerprint'], 'items': items}
    if prior:
        result['verified_previous'] = prior
    if reviewed:
        from .schematic_source_job import _identity
        from .schematic_replacement_receipt import _original
        _original(before, set(reviewed), reviewed)
        result['identity'] = _identity(w.service, p)
    return result


def _selections(p):
    if 'switch_contacts' in p:
        raise ValueError('Supply switch_contacts on each item in the reviewed batch')
    items = p.get('items')
    single = {key: p.get(key) for key in SELECTOR}
    opt_in = p.get('allow_staged_same_anchor', False)
    if type(opt_in) is not bool:
        raise ValueError('allow_staged_same_anchor must be a boolean')
    if items is None:
        items = [{**single, 'allow_staged_same_anchor': opt_in}]
    elif opt_in or any(value is not None for value in single.values()):
        raise ValueError('Supply one replacement or a batch of replacements')
    required = set(SELECTOR)
    allowed = required | {'allow_staged_same_anchor', 'switch_contacts'}
    if (not isinstance(items, list) or not 1 <= len(items) <= 20
            or any(not isinstance(item, dict) or not required <= item.keys() <= allowed
                   or type(item.get('allow_staged_same_anchor', False)) is not bool for item in items)):
        raise ValueError('Replacement requires 1–20 exact device selections')
    for item in items:
        if 'switch_contacts' in item:
            switches.validate(item['switch_contacts'])
            if item.get('allow_staged_same_anchor'):
                raise ValueError('Switch contact review cannot be combined with generic staging')
    selections = [{**{key: _text(item[key], key) for key in SELECTOR},
                   **({'switch_contacts':item['switch_contacts']} if 'switch_contacts' in item else {}),
                   **({'allow_staged_same_anchor': True} if item.get('allow_staged_same_anchor') else {})}
                  for item in items]
    if len({item['primitive_id'] for item in selections}) != len(selections):
        raise ValueError('Replacement selections must use distinct component IDs')
    return selections


async def replacement_plan(w, p):
    evidence = await _preflight(w, p, _selections(p))
    if evidence['state'] != 'planned':
        return evidence
    key = w.store.save(PLAN_KIND, evidence)
    items = [{'primitive_id': item['primitive_id'], 'designator': item['original']['Designator'],
              'target': item['target'], 'pin_count': len(item['pin_positions']), 'line_edits': item['line_edits'],
              'nc_pins': sorted(number for number, enabled in item.get('switch', {}).get('target_nc', item['no_connects']).items() if enabled),
              **({'switch_contacts': item['switch'], 'target_pin_positions': item['target_pin_positions'],
                  'method':'staged_switch_half_turn'} if 'switch' in item else {}),
              **({'allow_staged_same_anchor': True} if item.get('allow_staged_same_anchor') else {})}
             for item in evidence['items']]
    return {'state': 'planned', 'plan_id': key, 'fingerprint': evidence['fingerprint'],
            **({'verified_previous':evidence['verified_previous']} if 'verified_previous' in evidence else {}),
            'items': items, **(items[0] if len(items) == 1 else {})}


def _source_guard(source):
    first_line, separator, body = source.partition('\n')
    records = parse_source(first_line, {}, 'sch')['records']
    if not separator or len(records) != 1 or records[0]['type'] != 'DOCHEAD':
        raise ValueError('Replacement requires a distinct native DOCHEAD record')
    head = records[0]
    properties = {key: value for key, value in head['properties'].items()
                  if key not in ('client', 'updateTime', 'version')}
    return {'source_body_sha256': sha256(body.encode('utf-8')).hexdigest(),
            'source_head': {'header': head['header'], 'properties': properties}}


def _matches_reference(actual, expected):
    return isinstance(actual, dict) and all(actual.get(key) == expected[key] for key in ('uuid', 'libraryUuid'))


def _protected_records(snapshot, replaced):
    def owned(identity):
        return isinstance(identity, str) and any(identity == item or identity.startswith(item + '-') for item in replaced)

    records = {}
    for row in snapshot['records']:
        kind, identity, props = row['type'], row['id'], row['properties']
        if (kind == 'DOCHEAD' or kind == 'COMPONENT' and identity in replaced
                or kind == 'ATTR' and owned(props.get('parentId'))):
            continue
        key = kind, identity
        if key in records:
            raise ValueError('Replacement encountered duplicate source record identities')
        records[key] = component_content(props, row.get('attributes')) if kind == 'COMPONENT' else props.copy()
    return records


def _zero_length_wire_records(snapshot):
    groups = {row['id'] for row in snapshot.get('wire', [])}
    ids = {row['id'] for row in snapshot.get('line', []) if row['properties'].get('lineGroup') in groups
           and all(row['properties'][f'start{axis}'] == row['properties'][f'end{axis}'] for axis in ('X', 'Y'))}
    if not ids:
        return {}
    # Removing an instance can renumber source tickets. Keep all other header
    # fields and the original wire payload bytes in the comparison.
    return {row['key'][1]: ({k: v for k, v in row['header'].items() if k != 'ticket'},
                            row['raw'][len(row['header_text']):]) for row in source_records(snapshot['source'])
            if row['key'][0] == 'LINE' and row['key'][1] in ids}


def _verify_source_changes(before, after, original, replacement, edits):
    if _zero_length_wire_records(before) != _zero_length_wire_records(after):
        raise ValueError('Replacement changed an existing zero-length wire source record')
    expected = _protected_records(before, {original})
    observed = _protected_records(after, {replacement})
    groups = {edit['wire_id'] for edit in edits}
    for edit in edits:
        key = 'LINE', edit['line_id']
        if key not in expected:
            raise ValueError('A planned terminal line lost its original source identity')
        edited = dict(expected[key])
        axis = edit['end']
        edited[axis + 'X'], edited[axis + 'Y'] = edit['after'][0], -edit['after'][1]
        expected[key] = edited
    if groups:
        def group_lines(records):
            shapes = Counter()
            for key in list(records):
                line = records[key]
                if key[0] != 'LINE' or line.get('lineGroup') not in groups:
                    continue
                start, end = point(line['startX'], line['startY']), point(line['endX'], line['endY'])
                style = {name: value for name, value in line.items() if name not in (*LINE_COORDINATES, 'zIndex')}
                shapes[(tuple(sorted((start, end))), fingerprint(style))] += 1
                records.pop(key)
            return shapes
        if group_lines(expected) != group_lines(observed):
            raise ValueError('Replacement changed a terminal line beyond its planned endpoint or style')
        # The current editor gives a touched wire one hidden, empty Relevance
        # attribute and reindexes its unchanged NET sibling. Preserve every
        # payload and display field, allowing only those measured defaults.
        empty_fields = ('x', 'y', 'rotation', 'color', 'fontFamily', 'fontSize', 'fontWeight',
                        'italic', 'underline', 'align', 'keyVisible', 'valueVisible', 'fillColor')
        for group in groups:
            if any(key[0] == 'ATTR' and row.get('parentId') == group and row.get('key') == 'Relevance'
                   for key, row in expected.items()):
                continue
            added = [(key,row) for key,row in observed.items() if key[0] == 'ATTR' and key not in expected
                     and row.get('parentId') == group and row.get('key') == 'Relevance']
            if len(added) == 1:
                key, row = added[0]
                empty = {**dict.fromkeys(empty_fields), 'parentId':group, 'key':'Relevance', 'value':'[]'}
                if (type(row.get('zIndex')) is int and 0 <= row['zIndex'] <= 1000
                        and {name:value for name,value in row.items() if name != 'zIndex'} == empty):
                    expected[key] = row.copy()
        normalize_wire_attribute_order(expected, observed, groups)
    if expected != observed:
        raise ValueError('Replacement changed source wiring records or unrelated schematic content')


def _wire_updates(snapshot, edits):
    wires = source_wires(snapshot)
    updated = dict(wires)
    groups = set()
    for edit in edits:
        key = edit['line_id']
        if key not in wires or wires[key][0] != edit['wire_id']:
            raise ValueError('Planned terminal-line identity is missing after component replacement')
        group, start, end = wires[key]
        fixed, moved = (end, start) if edit['end'] == 'start' else (start, end)
        target = tuple(edit['after'])
        if fixed != tuple(edit['fixed']) or moved not in (tuple(edit['before']), target):
            raise ValueError('Planned terminal-line anchors changed after component replacement')
        updated[key] = (group, target, fixed) if edit['end'] == 'start' else (group, fixed, target)
        groups.add(group)
    return [{'wire_id': group,
             'before': [[*a, *b] for wire, a, b in wires.values() if wire == group],
             'after': [[*a, *b] for wire, a, b in updated.values() if wire == group]} for group in sorted(groups)]


async def _verify_readback(w, p, plan, primitive, *, identity=True, allow_lost_nc=False):
    target = plan['target']
    for attempt in range(7):
        component = await _component(w, p, primitive)
        device = component.get('Component')
        if isinstance(device, dict) and device.get('libraryUuid') == target['library_uuid'] and device.get('name') == target['name']:
            break
        if attempt == 6:
            raise ValueError('Replacement device did not materialize in native readback')
        await asyncio.sleep(.2)
    preserved = PRESERVED if identity else ('X', 'Y', 'Rotation', 'Mirror')
    expected = dict(plan['original'])
    if 'switch' in plan:
        expected['Rotation'] = plan['switch']['rotation']
    if any(component.get(key) != expected[key] for key in preserved):
        raise ValueError('Replacement changed the reference, unique ID, pose or assembly flags')
    if any(component.get(key) != value for key, value in target['identity_properties'].items()):
        raise ValueError('Replacement manufacturer or supplier identity differs')
    if component.get('SubPartName') != target['subpart']:
        raise ValueError('Replacement subpart differs from the verified library item')
    footprint = component.get('Footprint')
    if not isinstance(footprint, dict) or footprint.get('name') != target['footprint_name']:
        raise ValueError('Replacement footprint name differs from the verified library item')
    symbol = _reference(component.get('Symbol'), 'readback symbol')
    symbol_geometry = await _geometry(w, p, 'lib_Symbol', symbol, (component['SubPartName'],), cached=True)
    footprint_geometry = await _geometry(w, p, 'lib_Footprint', _reference(footprint, 'readback footprint'), cached=True)
    positions, no_connects, pin_ids = await _instance_pins(w, p, primitive)
    if (_pin_positions(symbol_geometry.get('pins'), 'pinNumber', ('x', 'y', 'rotation')) != plan['symbol_pins']
            or _pin_positions(footprint_geometry.get('pads'), 'padNumber', ('x', 'y')) != plan['pads']
            or _footprint_signature(footprint_geometry) != plan['footprint_signature']
            or positions != plan['target_pin_positions']):
        raise ValueError('Replacement symbol, footprint or absolute pin anchors differ')
    expected_nc = plan.get('switch', {}).get('target_nc', plan['no_connects'])
    lost = sorted(n for n, enabled in expected_nc.items() if enabled and not no_connects[n])
    if any(enabled and not expected_nc[n] for n, enabled in no_connects.items()):
        raise ValueError('Replacement created an unexpected NC mark')
    if lost and not allow_lost_nc:
        raise ValueError('Replacement lost one or more original NC marks')
    return {'device': device, 'footprint': footprint, 'pin_count': len(positions), 'pin_positions': positions,
            'add_into_bom': component.get('AddIntoBom'), 'add_into_pcb': component.get('AddIntoPcb'),
            'unique_id': component['UniqueId'], 'no_connects': no_connects, 'lost_nc': lost, 'pin_ids': pin_ids,
            'exact_footprint_ref': _matches_reference(footprint, target['footprint'])}


async def _canvas_ready(w, p, *, record_check=None):
    # After a confirmed source replacement, a timed-out canvas waiter permits
    # one further read-only check. Staged writes still require immediate proof.
    for _ in range(2 if record_check else 1):
        check = (await w.schematic_native(p, 'canvas'))['canvas']
        state = check.get('state', 'unavailable')
        if record_check:
            record_check({'state': state, 'elapsed_ms': check.get('elapsed_ms')})
        if state == 'ready':
            return
        if state != 'timeout':
            break
    raise ValueError(f'Native schematic did not reconcile after the scoped operation ({state})')


async def _stage_replacement(w, p, item, before, invoke):
    original = item['original']
    source_id = item['primitive_id']
    target = item['target']
    base = {'primitive_id': source_id, 'designator': original['Designator'], 'unique_id': original['UniqueId']}

    async def phase(name, path, snapshot, **fields):
        reply = await invoke('schematic.component.replace_stage', snapshot, phase=name, path=path, **base, **fields)
        if not isinstance(reply, dict) or reply.get('ok') is not True:
            raise ValueError(f'Staged replacement {name} did not confirm success: {reply}')
        await _canvas_ready(w, p)
        return reply.get('value') or {}

    placed = await phase('add', 'sch_SourcePrimitiveComponent.add', before, new_library_uuid=target['library_uuid'],
                         new_device_name=target['name'], x=original['X'], y=original['Y'], rotation=original['Rotation'],
                         mirror=original['Mirror'], **({'switch_half_turn': True} if 'switch' in item else {}))
    staged = _text(placed.get('primitiveId'), 'staged instance ID')
    reference = _text(placed.get('designator'), 'staged designator')
    if staged == source_id or reference == original['Designator']:
        raise ValueError('Replacement staged an ambiguous instance')
    await _verify_readback(w, p, item, staged, identity=False, allow_lost_nc=True)
    with_stage = await w.capture(p)
    if _protected_records(before, set()) != _protected_records(with_stage, {staged}):
        raise ValueError('Staging the replacement altered content outside the new instance')
    removed_info = await phase('remove_original', 'sch_SourcePrimitiveComponent.remove', with_stage,
                               stage_id=staged, stage_ref=reference)
    if removed_info.get('primitiveId') != source_id or removed_info.get('removedWires') != 0:
        raise ValueError('Original removal did not confirm the expected instance and zero deleted wires')
    removed = await w.capture(p)
    expected = _protected_records(with_stage, {source_id})
    observed = _protected_records(removed, set())
    # The editor can reindex NET attributes as it detaches pins from the
    # original instance, before either terminal line is moved.
    normalize_wire_attribute_order(expected, observed, {edit['wire_id'] for edit in item['line_edits']})
    if (expected != observed
            or any(row['type'] == 'COMPONENT' and row['id'] == source_id for row in removed['records'])):
        raise ValueError('Removing the original altered content outside the old instance')
    transferred = await phase('transfer', 'sch_PrimitiveComponent.modify', removed, stage_id=staged, stage_ref=reference,
                              add_into_bom=original['AddIntoBom'], add_into_pcb=original['AddIntoPcb'])
    if transferred.get('primitiveId') != staged or transferred.get('designator') != original['Designator']:
        raise ValueError('Staged replacement did not confirm the original designator on the new instance')
    return staged


async def _replace_item(w, p, item, before, entry, write_receipt, stage_available):
    original = item['primitive_id']
    variant = item['target_pin_positions'] != item['pin_positions']
    verify_contacts = variant or 'nc_pin_ids' in item or item.get('allow_staged_same_anchor')
    if verify_contacts:
        old_terminals = await _terminal_inventory(w, p, before, {original})
        if 'switch' in item:
            old_terminals = switches.mapped_terminals(old_terminals, original)
        old_contacts = contact_signature(source_wires(before), old_terminals)
    target = item['target']
    async def invoke(action, snapshot, **args):
        if 'switch' in item:
            from .document_close_control import require_exclusive_editor_control
            from .schematic_source_job import _identity
            if (_identity(w.service, p) != p['_switch_identity']
                    or require_exclusive_editor_control(w.service, p)['lease_id'] != p['_switch_lease']):
                raise ValueError('Original switch owner, window or lease changed')
            await w.check_target(p)
        step = {'action': action, 'path': args['path'], 'phase': args.get('phase'),
                'state': 'attempted', 'before_fingerprint': snapshot['fingerprint']}
        entry.setdefault('steps', []).append(step)
        write_receipt()
        outcome = await w.service.call(p['session'], action, {'project_id': p['project_id'],
            'document_id': p['document_id'], **args, **_source_guard(snapshot['source'])})
        step.update(state='returned', response=outcome)
        write_receipt()
        return outcome

    if 'switch' in item:
        # Native replace would temporarily connect the wrong terminals. Add the
        # rotated symbol first and verify every anchor before removing anything.
        primitive = await _stage_replacement(w, p, item, before, invoke)
        route = 'staged_switch_half_turn'
    else:
        reply = await invoke('schematic.component.replace', before, path=NATIVE_PATH,
            primitive_id=original, unique_id=item['original']['UniqueId'], designator=item['original']['Designator'],
            new_library_uuid=target['library_uuid'], new_device_name=target['name'])
        route = 'source_replace'
    if 'switch' not in item and (not isinstance(reply, dict) or reply.get('ok') is not True):
        error = reply.get('error') if isinstance(reply, dict) else None
        if not isinstance(error, dict) or error.get('code') != 'REPLACE_REJECTED':
            raise ValueError(f'Native replacement result is unconfirmed: {error}')
        unchanged = await w.capture(p)
        if unchanged['fingerprint'] != before['fingerprint'] or _source_guard(unchanged['source']) != _source_guard(before['source']):
            raise ValueError('Native replacement rejection changed the source')
        if not stage_available or not item['stage_supported']:
            return {'state': 'blocked', 'reason': 'Native replacement rejected without a source change', 'host_error': error}
        primitive = await _stage_replacement(w, p, item, unchanged, invoke)
        route = 'staged_same_anchor_replacement' if item.get('allow_staged_same_anchor') else 'staged_passive_replacement'
    elif 'switch' not in item:
        value = reply.get('value') or {}
        primitive = _text(value.get('primitiveId'), 'native replacement result ID')
        if value.get('designator') != item['original']['Designator']:
            raise ValueError('Native replacement returned another reference')
        def record_canvas(check):
            entry['steps'][-1].setdefault('canvas_checks', []).append(check)
            write_receipt()
        await _canvas_ready(w, p, record_check=record_canvas)
    observed = await _verify_readback(w, p, item, primitive, allow_lost_nc=True)
    if item['line_edits']:
        after_replace = await w.capture(p)
        updated = await invoke('schematic.component.replace_tails', after_replace, path='sch_PrimitiveWire.modify',
                               wire_updates=_wire_updates(after_replace, item['line_edits']))
        if not isinstance(updated, dict) or updated.get('ok') is not True:
            raise ValueError('Native short-line update was not confirmed')
        await _canvas_ready(w, p)
    after = await w.capture(p)
    _verify_source_changes(before, after, original, primitive, item['line_edits'])
    restored = observed['lost_nc']
    if verify_contacts:
        new_terminals = await _terminal_inventory(w, p, after, {original}, {primitive: original})
        for number in restored:
            key = original, number
            current_position, flag = new_terminals[key]
            if flag is not False:
                raise ValueError('Replacement NC state changed while verifying contacts')
            new_terminals[key] = current_position, True
        if contact_signature(source_wires(after), new_terminals) != old_contacts:
            raise ValueError('Replacement changed page terminal contacts')
    for number in restored:
        x, y = observed['pin_positions'][number]
        pin_id = observed['pin_ids'][number]
        returned = await invoke('pin.no_connect', after, path='ISCH_PrimitivePin.setState_NoConnected',
                                component_id=primitive, pin_number=number, expected_pin_id=pin_id, previous=False,
                                designator=item['original']['Designator'], unique_id=item['original']['UniqueId'],
                                x=x, y=y, value=True)
        if (not isinstance(returned, dict) or returned.get('PrimitiveId') != pin_id
                or returned.get('PinNumber') != number or returned.get('NoConnected') is not True):
            raise ValueError('Native NC restoration did not confirm the exact pin')
        await _canvas_ready(w, p)
        after = await w.capture(p)
        _verify_source_changes(before, after, original, primitive, item['line_edits'])
    if restored:
        observed = await _verify_readback(w, p, item, primitive)
        new_terminals = await _terminal_inventory(w, p, after, {original}, {primitive: original})
        if contact_signature(source_wires(after), new_terminals) != old_contacts:
            raise ValueError('NC restoration changed page terminal contacts')
    if 'nc_pin_ids' in item:
        _verify_nc_records(after, observed['pin_positions'], observed['no_connects'], observed['pin_ids'])
    if 'switch' in item:
        context = await w.native_measurements(p, after, include_boxes=False)
        await switches.check_networks(w, p, after, context, {primitive:item['switch']}, replaced=True)
        observed.update(switch_contacts=item['switch'], target_rotation=180, effective_names_verified=True)
    observed.pop('pin_ids')
    observed.pop('lost_nc')
    return {**observed, 'state': 'replaced', 'primitive_id': primitive, 'fingerprint': after['fingerprint'],
            'line_edits': item['line_edits'], 'connectivity_verified': True,
            'connectivity_basis': 'native_pin_positions_and_source_wiring', 'save_all_used': False, 'method': route,
            'restored_nc_pins': restored}


async def replacement_apply(w, p):
    plan_id = p['plan_id']
    plan = w.store.get(plan_id, kind=PLAN_KIND)
    if (plan['document']['id'], plan['document']['project_id']) != (p['document_id'], p['project_id']):
        raise ValueError('Replacement plan belongs to another page or project')
    key = 'schematic-component-replacement:' + plan_id
    prior = w.store.operation_receipt(key)
    if prior is not None:
        return {**prior, 'replayed': False}
    if not isinstance(plan.get('items'), list) or not plan['items']:
        raise ValueError('Use a fresh replacement plan with current source-connectivity evidence')
    capability = await w.service.call(p['session'], 'api.capabilities', {'paths': [NATIVE_PATH]})
    if not isinstance(capability, dict) or capability.get('scoped_component_replacement') is not True:
        raise ValueError('Connected runtime does not expose the guarded native replacement action')
    if any('switch' in item for item in plan['items']):
        from .document_close_control import require_exclusive_editor_control
        if (not p.get('_job_id') or capability.get('scoped_switch_half_turn') is not True
                or capability.get('scoped_component_replacement_stage') is not True):
            raise ValueError('Reviewed switches require the guarded half-turn adapter and a persistent job')
        p = dict(p, _switch_identity=plan['identity'],
                 _switch_lease=require_exclusive_editor_control(w.service, p)['lease_id'])
    if any(item['line_edits'] for item in plan['items']) and capability.get('scoped_component_replacement_tails') is not True:
        raise ValueError('Connected runtime does not expose the guarded terminal-line update')
    if (any(any(item['no_connects'].values()) for item in plan['items'])
            and capability.get('scoped_component_replacement_nc') is not True):
        raise ValueError('Connected runtime does not expose guarded NC preservation')
    if 'verified_previous' in plan:
        p = dict(p, previous_switch_job_id=plan['verified_previous']['job_id'], expected_fingerprint=plan['fingerprint'])
    fresh = await _preflight(w, p, [{'primitive_id': item['primitive_id'], 'library_uuid': item['target']['library_uuid'],
                                    'device_uuid': item['target']['uuid'],
                                    **({'switch_contacts':item['switch']['request']} if 'switch' in item else {}),
                                    **({'allow_staged_same_anchor': True} if item.get('allow_staged_same_anchor') else {})}
                                   for item in plan['items']])
    if fresh != plan:
        raise ValueError('Replacement plan, page or library data is stale')
    job = p.get('_job_id')
    if job:
        from .schematic_persistence_review import window_key
        w.service.jobs.update(job, replacement_window_digest=window_key(w.service, p),
                              replacement_plan_id=plan_id)
    result = {'state': 'attempted', 'plan_id': plan_id, 'items': [], 'replayed': False, 'save_all_used': False}
    if 'verified_previous' in plan:
        result['previous_switch_job_id'] = plan['verified_previous']['job_id']
    expected = plan['fingerprint']
    for item in plan['items']:
        entry = {'state': 'checking', 'designator': item['original']['Designator'], 'original_primitive_id': item['primitive_id']}
        result['items'].append(entry)
        try:
            if 'switch' in item:
                from .document_persistence import _current_save_scope
                require_exclusive_editor_control(w.service, p)
                _, opened = await _current_save_scope(w, p)
                if len(opened) != 1:
                    raise ValueError('Switch replacement requires the only editable schematic page for subsequent save')
            backup = await w.backup(p)
            if backup['fingerprint'] != expected:
                raise ValueError('Schematic changed before replacement backup')
            before = w.store.get(backup['backup_id'])
            entry.update(state='attempted', backup_id=backup['backup_id'], before_fingerprint=expected)
            result.setdefault('backup_id', backup['backup_id'])
            if job and len(result['items']) == 1:
                w.service.jobs.update(job, backup=backup)
            w.store.operation_receipt(key, result)
            entry.update(await _replace_item(w, p, item, before, entry, lambda: w.store.operation_receipt(key, result),
                                             capability.get('scoped_component_replacement_stage') is True))
            if entry['state'] != 'replaced':
                break
            expected = entry['fingerprint']
            if job and len(result['items']) == len(plan['items']):
                from .schematic_reopen import component_digest
                native = await w.api(p, 'sch_PrimitiveComponent.getAll')
                if (await w.capture(p))['fingerprint'] != expected:
                    raise ValueError('Schematic changed during final replacement readback')
                w.service.jobs.update(job, replacement_component_digest=component_digest(native))
                result['after_fingerprint'] = expected
        except BaseException as error:
            entry.update(state='needs_review', error=str(error))
            result.update(state='needs_review', requires_attention=True)
            w.store.operation_receipt(key, result)
            if isinstance(error, JobCancelled) or not isinstance(error, Exception):
                raise
            break
        w.store.operation_receipt(key, result)
    completed = sum(item['state'] == 'replaced' for item in result['items'])
    state = ('replaced' if completed == len(plan['items']) else 'partial' if completed else result['items'][-1]['state'])
    if len(plan['items']) == 1:
        result.update(result['items'][0])
    result.update(state=state, completed_count=completed, planned_count=len(plan['items']),
                  requires_attention=state != 'replaced', connectivity_verified=state == 'replaced',
                  current_state_verified=state == 'replaced')
    w.store.operation_receipt(key, result)
    return result
