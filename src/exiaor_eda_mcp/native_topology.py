"""Complete current-host terminal topology and explicit native-worker handoff.

Source coordinates have the opposite Y sign to measured native coordinates.
Auxiliary source edits retain their own evidence; they are not native effects.
"""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
import json
import math

from shapely.geometry import LineString, Point

from .document_source import content_fingerprint, parse_source
from .text_patch import source_records

EPS = 1e-6


def _require(value, message):
    if not value:
        raise ValueError(message)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _finite(value):
    _require(type(value) in (int, float) and math.isfinite(value) and abs(value) <= 1e7, 'Finite bounded native coordinates required')
    return value


def _point(pin):
    return round(_finite(pin['X']), 6), round(_finite(pin['Y']), 6)


def _bound(snapshot):
    document = snapshot.get('document', {})
    _require(snapshot.get('kind') in ('sch', 'schematic') and not snapshot.get('warnings')
        and isinstance(document.get('id'), str) and document['id']
        and isinstance(document.get('project_id'), str) and document['project_id'], 'Complete exact schematic project/document required')
    rows = source_records(snapshot.get('source'))
    source_ids = [r['key'][1] for r in rows if r['key'][1] is not None]
    _require(len(source_ids) == len(set(source_ids)), 'Source primitive identity is reused across types')
    parsed = parse_source(snapshot['source'], document, 'sch')
    _require(not parsed['warnings'] and len(parsed['dochead']) == 1
        and parsed['dochead'][0]['properties'].get('uuid') == document['id']
        and content_fingerprint(parsed) == snapshot.get('fingerprint'), 'Complete native source/document/fingerprint differs')
    projection = lambda records: [{'header': r['header'], 'properties': r['properties']} for r in records]
    _require(_json(projection(snapshot['records'])) == _json(projection(parsed['records'])), 'Full snapshot records differ from source')
    components = snapshot.get('_independent_native_components')
    all_pins = snapshot.get('all_component_pins')
    source_components = {r['id']: r['properties'] for r in parsed.get('component', [])}
    _require(isinstance(components, dict) and isinstance(all_pins, dict) and source_components
        and set(components) == set(all_pins) == set(source_components), 'Complete native component/pin coverage required')
    native_pins = {}
    for pid, component in components.items():
        _require(component.get('PrimitiveId') == pid and component.get('PrimitiveType') == 'Component', 'Native component identity differs')
        source = source_components[pid]
        _require(abs(_finite(source['x']) - _finite(component['X'])) <= EPS
            and abs(-_finite(source['y']) - _finite(component['Y'])) <= EPS
            and source['rotation'] == component['Rotation'] and source['isMirror'] is component['Mirror'], 'Native component/source pose differs')
        items = all_pins[pid]
        _require(isinstance(items, list), 'Complete native pin lists required')
        for pin in items:
            ident = pin.get('PrimitiveId')
            _require(isinstance(ident, str) and ident and (pid, ident) not in native_pins
                and ident.startswith(pid + '-') and pin.get('PrimitiveType') == 'ComponentPin'
                and isinstance(pin.get('NoConnected'), bool), 'Duplicate or incomplete native pin identity/NoConnected')
            _point(pin)
            native_pins[pid, ident] = pin
    return parsed, rows, components, native_pins


def _groups(parsed):
    wires = {w['id'] for w in parsed.get('wire', [])}
    lines, shapes = defaultdict(list), defaultdict(list)
    for row in parsed.get('line', []):
        p = row['properties']
        if p.get('lineGroup') in wires:
            a = _finite(p['startX']), -_finite(p['startY'])
            b = _finite(p['endX']), -_finite(p['endY'])
            lines[p['lineGroup']].append(row)
            shapes[p['lineGroup']].append(LineString([a, b]))
    return wires, lines, shapes


def verify_line_order(before, after, *, new_line_ids):
    """Check only reserialization of LINEs established by a caller's lineage.

    The caller must derive this set from the immutable baseline and completed
    worker/auxiliary source chain. This proof alone is not layout acceptance.
    Every original header/order and every payload remains exact.
    """
    from .native_attribute_position import _bound_source
    left_doc, _, left = _bound_source(before)
    right_doc, _, right = _bound_source(after)
    _require((left_doc['id'], left_doc['project_id']) == (right_doc['id'], right_doc['project_id']), 'Source order target differs')
    old, new, proof = _record_order(left, right, new_line_ids)
    for ident, row in old.items():
        _require(_json(row['properties']) == _json(new[ident]['properties']), 'Source order proof changed a payload')
    return {**proof, 'all_payloads_equal': True}


def _record_order(left, right, new_line_ids):
    """Prove headers/order separately from each caller's payload contract."""
    _require(isinstance(new_line_ids, (set, list, tuple)) and all(isinstance(v, str) and v for v in new_line_ids), 'Explicit established new LINE identities required')
    allowed = set(new_line_ids)
    _require(len(allowed) == len(new_line_ids), 'New LINE identities are ambiguous')
    key = lambda r: (r['header']['type'], r['header'].get('id'))
    old = {key(r): r for r in left}
    new = {key(r): r for r in right}
    _require(set(old) == set(new) and {('LINE', ident) for ident in allowed} <= set(old), 'Source order primitive coverage differs')
    selected = lambda r: r['header']['type'] == 'LINE' and r['header'].get('id') in allowed
    _require(_json([r['header'] for r in left if not selected(r)]) == _json([r['header'] for r in right if not selected(r)]),
        'An original primitive header/order changed')
    tickets, changes = [], []
    for rows in (left, right):
        values = [r['header'].get('ticket') for r in rows if selected(r)]
        _require(all(type(v) is int and v >= 0 for v in values) and len(set(values)) == len(values), 'New LINE tickets are malformed or duplicate')
        existing_tickets = {r['header'].get('ticket') for r in rows if not selected(r)}
        _require(not set(values) & existing_tickets, 'New LINE ticket collides with an original record')
        tickets.append(sorted(values))
    _require(tickets[0] == tickets[1], 'New LINE ticket set changed')
    for ident, row in old.items():
        other = new[ident]
        if selected(row):
            a, b = dict(row['header']), dict(other['header'])
            at, bt = a.pop('ticket'), b.pop('ticket')
            _require(_json(a) == _json(b), 'New LINE header changed outside ticket')
            if at != bt:
                changes.append({'id': ident[1], 'before_ticket': at, 'after_ticket': bt})
    return old, new, {'record_count': len(left), 'new_line_ids': sorted(allowed),
        'new_line_header_ticket_changes': changes, 'all_existing_headers_and_order_equal': True}


def verify_materialization(candidate, observed, phase):
    """Rebuild the exact source submission's narrowly observed host defaults."""
    from .native_attribute_position import _bound_source
    proposed = parse_source(candidate['source'], candidate['document'], 'sch')
    _require(phase in ('topology_handoff', 'topology_cleanup'), 'Unknown auxiliary source phase')
    _require(content_fingerprint(proposed) == candidate['target_fingerprint']
        and proposed['document'] == observed['document'], 'Auxiliary candidate/source target differs')
    _, _, wanted = _bound_source(proposed)
    _, _, actual = _bound_source(observed)
    old, new, _ = _record_order(wanted, actual, candidate.get('added_line_ids', []))
    owned_attributes = {tuple(row['key']) for row in candidate.get('original_net_attributes', [])}
    owned_nets = {(row['wire_id'], row['net']) for row in candidate.get('wire_bindings', [])
        if isinstance(row.get('net'), str) and row['net']}
    defaults = []
    for key, left in old.items():
        right = new[key]
        a, b = deepcopy(left['properties']), right['properties']
        if (phase == 'topology_handoff' and left['header']['type'] == 'ATTR' and a.get('key') == 'NET'
                and key in owned_attributes and (a.get('parentId'), a.get('value')) in owned_nets
                and a.get('valueVisible') is False and b.get('valueVisible') is True):
            a['valueVisible'] = True
            defaults.append({'id': left['header']['id'], 'field': 'valueVisible', 'before': False, 'after': True})
        _require(_json(a) == _json(b), 'Auxiliary source materialization changed an unapproved payload')
    return defaults


def topology_input(snapshot):
    """Associate every original terminal, wire group and original NET attribute."""
    parsed, rows, components, pins = _bound(snapshot)
    part_count = sum(c.get('ComponentType') == 'part' for c in components.values())
    _require(len(components) <= 250 and 1 <= part_count <= 100,
             'Native layout/routing supports up to 250 component records and 1..100 ordinary devices')
    wires, lines, shapes = _groups(parsed)
    netlist = snapshot.get('project_netlist', {}).get('components')
    _require(isinstance(netlist, dict), 'Full manufacturing netlist required')
    part_nets = {}
    for pid, component in components.items():
        if component['ComponentType'] != 'part':
            continue
        part = netlist.get(component.get('UniqueId'))
        measured = {str(pin.get('PinNumber')): (key, pin) for key, pin in pins.items() if key[0] == pid}
        _require(isinstance(part, dict) and part.get('props', {}).get('Designator') == component.get('Designator')
            and isinstance(part.get('pinInfoMap'), dict) and measured
            and len(measured) == len(snapshot['all_component_pins'][pid])
            and set(measured) == set(part['pinInfoMap']), 'Complete exact manufacturing/native terminal coverage required')
        for number, (key, pin) in measured.items():
            net = part['pinInfoMap'][number].get('net')
            _require(net is None or isinstance(net, str), 'Manufacturing terminal net must be a string or null')
            part_nets[key] = net or ''
            _require(not pin['NoConnected'] or not part_nets[key], 'NoConnected pin has a manufacturing connection')
    attributes = defaultdict(list)
    nets = defaultdict(set)
    terminals = defaultdict(list)
    connected = set()
    for row in rows:
        p = row['properties']
        if row['key'][0] == 'ATTR' and p.get('parentId') in wires and p.get('key') == 'NET':
            _require(isinstance(p.get('value'), str), 'Wire NET attribute value must be a string')
            attributes[p['parentId']].append(deepcopy(row))
            if p['value']:
                nets[p['parentId']].add(p['value'])
    for (pid, ident), pin in pins.items():
        at = Point(pin['X'], pin['Y'])
        hits = [wire for wire, segments in shapes.items() if any(segment.distance(at) <= EPS for segment in segments)]
        if not hits:
            _require(not part_nets.get((pid, ident)), 'Manufacturing connection lacks complete measured wire topology')
            continue
        _require(pin['NoConnected'] is False, 'A NoConnected pin touches an original wire')
        component = components[pid]
        number = str(pin.get('PinNumber'))
        if component['ComponentType'] == 'part':
            net = part_nets[pid, ident]
        else:
            net = component.get('Net')
        _require(isinstance(net, str) and net, 'Connected native terminal lacks an unambiguous network')
        connected.add((pid, ident))
        for wire in hits:
            nets[wire].add(net)
            terminals[wire].append({'primitive_id': pid, 'pin_id': ident, 'pin_number': number, 'before': list(_point(pin))})
    # Endpoint junctions connect groups. Interior/interior crossings do not.
    parent = {wire: wire for wire in wires}

    def root(wire):
        while parent[wire] != wire:
            parent[wire] = parent[parent[wire]]
            wire = parent[wire]
        return wire

    ids = sorted(wires)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            joined = any(any(Point(pt).distance(right) <= EPS for pt in left.coords)
                or any(Point(pt).distance(left) <= EPS for pt in right.coords)
                for left in shapes[a] for right in shapes[b])
            if joined:
                parent[root(b)] = root(a)
    joined_nets = defaultdict(set)
    for wire in wires:
        joined_nets[root(wire)].update(nets[wire])
    bindings = []
    for wire in sorted(wires):
        known = joined_nets[root(wire)]
        _require(len(known) <= 1, 'Contradictory network identities on an original wire junction')
        _require(attributes[wire], 'Every original wire needs its complete NET attributes')
        bindings.append({'wire_id': wire, 'line_ids': [r['id'] for r in lines[wire]],
            'net': next(iter(known)) if known else None, 'terminals': terminals[wire], 'junction_group': root(wire)})
    return {'document': deepcopy(snapshot['document']), 'fingerprint': snapshot['fingerprint'],
        'wire_bindings': bindings, 'original_net_attributes': [row for wire in sorted(wires) for row in attributes[wire]],
        'original_line_ids': sorted(row['id'] for row in parsed.get('line', [])),
        'native_components': deepcopy(components),
        'native_pins': [{'key': list(key), 'properties': deepcopy(pin)} for key, pin in sorted(pins.items())],
        'native_pin_count': len(pins), 'connected_terminal_count': len(connected)}


def _same_native(before, after):
    _, _, old_components, old_pins = _bound(before)
    _, _, new_components, new_pins = _bound(after)
    _require(set(old_components) == set(new_components) and set(old_pins) == set(new_pins), 'Native component/pin coverage changed')
    without = lambda row, fields: {k: v for k, v in row.items() if k not in fields}
    for pid in old_components:
        _require(_json(without(old_components[pid], ('X', 'Y', 'Rotation', 'Mirror')))
            == _json(without(new_components[pid], ('X', 'Y', 'Rotation', 'Mirror'))), 'Native component identity changed')
    for key in old_pins:
        _require(_json(without(old_pins[key], ('X', 'Y', 'Rotation')))
            == _json(without(new_pins[key], ('X', 'Y', 'Rotation'))), 'Native pin identity or NoConnected changed')
    return new_pins


def _verify_identity(topology, components, pins):
    original = {tuple(row['key']): row['properties'] for row in topology['native_pins']}
    _require(set(original) == set(pins) and set(topology['native_components']) == set(components), 'Complete native topology identity coverage differs')
    without = lambda row, fields: {k: v for k, v in row.items() if k not in fields}
    for pid, component in components.items():
        _require(_json(without(component, ('X', 'Y', 'Rotation', 'Mirror')))
            == _json(without(topology['native_components'][pid], ('X', 'Y', 'Rotation', 'Mirror'))), 'Native topology component identity changed')
    for key, pin in pins.items():
        _require(_json(without(pin, ('X', 'Y', 'Rotation'))) == _json(without(original[key], ('X', 'Y', 'Rotation'))),
            'Native topology pin identity or NoConnected changed')


def anchor_source(before, placed, *, namespace):
    _require(isinstance(namespace, str) and namespace and len(namespace) <= 200
        and before['document'] == placed['document'], 'Exact project/page and bounded namespace required')
    topology = topology_input(before)
    moved_pins = _same_native(before, placed)
    initial, _, _, _ = _bound(before)
    current, rows, _, _ = _bound(placed)
    old_wires = {r['id']: r['properties'] for r in initial.get('wire', [])}
    new_wires = {r['id']: r['properties'] for r in current.get('wire', [])}
    _require(_json(old_wires) == _json(new_wires), 'Native layout changed original wire group identity/content')
    old_lines = {r['id']: r['properties'] for r in initial.get('line', []) if r['properties'].get('lineGroup') in old_wires}
    lines = {r['id']: r['properties'] for r in current.get('line', []) if r['properties'].get('lineGroup') in old_wires}
    _require(_json(old_lines) == _json(lines), 'Native layout changed wire geometry before handoff')
    by_key = {r['key']: r for r in rows}
    existing = {r['key'][1] for r in rows if r['key'][1] is not None}
    ticket = max(r['header'].get('ticket', 0) for r in rows)
    updates, additions = {}, []
    for index, attr in enumerate(topology['original_net_attributes']):
        _require(attr['key'] in by_key, 'Original wire NET disappeared during layout')
        current_attr = by_key[attr['key']]
        without_index = lambda p: {k: v for k, v in p.items() if k != 'zIndex'}
        _require(_json(without_index(attr['properties'])) == _json(without_index(current_attr['properties'])), 'Original wire NET changed during layout')
        # Actual native placement changes NET stacking indices. This is already
        # part of the layout's own source trace. Restore the exact pre-handoff
        # attribute, including that index, after the explicit auxiliary edits.
        topology['original_net_attributes'][index] = deepcopy(current_attr)
    for binding in topology['wire_bindings']:
        wire, ids, terminals, net = (binding[k] for k in ('wire_id', 'line_ids', 'terminals', 'net'))
        for terminal in terminals:
            terminal['after'] = list(_point(moved_pins[terminal['primitive_id'], terminal['pin_id']]))
        if net is None or not ids:
            continue  # Keep a genuinely floating original group untouched.
        for original in topology['original_net_attributes']:
            if original['properties']['parentId'] == wire:
                updates[original['key']] = {**original['properties'], 'value': net, 'keyVisible': False, 'valueVisible': False}
        anchors = [tuple(terminal['after']) for terminal in terminals]
        if not anchors:
            # A junction-only group has no component pin. Retain its measured
            # original endpoint nodes as explicit same-net routing input.
            anchors = list(dict.fromkeys((p['startX'], -p['startY']) for p in (lines[key] for key in ids)))
        for index in range(max(len(ids), len(anchors))):
            x, y = anchors[index % len(anchors)]
            props = {**lines[ids[min(index, len(ids) - 1)]], 'startX': x, 'endX': x, 'startY': -y, 'endY': -y}
            if index < len(ids):
                updates['LINE', ids[index]] = props
            else:
                ident = sha256((namespace + ':' + wire + ':' + str(index)).encode()).hexdigest()[:16]
                _require(ident not in existing, 'New auxiliary line identity collides')
                existing.add(ident)
                ticket += 1
                additions.append({'header': {**by_key['LINE', ids[0]]['header'], 'id': ident, 'ticket': ticket}, 'properties': props})
    source = '|\n'.join([row['header_text'] + '||' + _json(updates[row['key']]) if row['key'] in updates else row['raw'] for row in rows]
        + [_json(row['header']) + '||' + _json(row['properties']) for row in additions]) + '|\n'
    parsed = parse_source(source, placed['document'], 'sch')
    result = {**topology, 'source': source, 'placed_fingerprint': placed['fingerprint'],
        'target_fingerprint': content_fingerprint(parsed), 'added_line_ids': [r['header']['id'] for r in additions], 'namespace': namespace}
    verify_contacts({**placed, **parsed, 'fingerprint': result['target_fingerprint']}, result)
    return result


def verify_contacts(snapshot, handoff):
    _require(snapshot['document'] == handoff['document'], 'Exact native topology document required')
    parsed, _, components, pins = _bound(snapshot)
    _verify_identity(handoff, components, pins)
    _, _, shapes = _groups(parsed)
    expected = defaultdict(set)
    for binding in handoff['wire_bindings']:
        for terminal in binding['terminals']:
            expected[terminal['primitive_id'], terminal['pin_id']].add(binding['wire_id'])
    original_pins = {tuple(row['key']): row['properties'] for row in handoff['native_pins']}
    _require(set(original_pins) == set(pins), 'Full native topology terminal identity coverage differs')
    for key, pin in pins.items():
        _require(pin['NoConnected'] is original_pins[key]['NoConnected'], 'Native topology NoConnected changed')
        point = Point(pin['X'], pin['Y'])
        actual = {wire for wire, segments in shapes.items() if any(segment.distance(point) <= EPS for segment in segments)}
        _require(actual == expected.get(key, set()), 'Exact full native terminal topology differs')
    return {'native_pin_count': len(pins), 'connected_terminal_count': len(expected),
        'existing_geometry_eps': EPS, 'full_terminal_topology_verified': True}


def finish_source(snapshot, handoff, *, max_adjustment=0.001):
    _, _, components, full_pins = _bound(snapshot)
    _verify_identity(handoff, components, full_pins)
    _require(type(max_adjustment) in (int, float) and 0 < max_adjustment <= .001, 'Endpoint adjustment bound must not exceed0.001 drawing units')
    _require(snapshot['document'] == handoff['document'] and not snapshot['warnings'], 'Exact complete current project/page required')
    rows = source_records(snapshot['source'])
    heads = [r for r in rows if r['key'][0] == 'DOCHEAD']
    _require(len(heads) == 1 and heads[0]['properties']['uuid'] == snapshot['document']['id'], 'Exact source document required')
    parsed = parse_source(snapshot['source'], snapshot['document'], 'sch')
    _require(not parsed['warnings'] and content_fingerprint(parsed) == snapshot['fingerprint'], 'Complete current source fingerprint required')
    by_key = {r['key']: r for r in rows}
    wires = {r['key'][1] for r in rows if r['key'][0] == 'WIRE'}
    groups = defaultdict(list)
    for row in rows:
        if row['key'][0] == 'LINE' and row['properties'].get('lineGroup') in wires:
            groups[row['properties']['lineGroup']].append(row)
    allpins = snapshot['all_component_pins']
    _require(set(allpins) == set(snapshot['_independent_native_components']), 'Complete native pin-set coverage required')
    pins = {}
    for pid, items in allpins.items():
        _require(len({p['PrimitiveId'] for p in items}) == len(items), 'Duplicate native pin identity')
        for pin in items:
            _finite(pin['X']); _finite(pin['Y'])
            pins[(pid, pin['PrimitiveId'])] = pin
    maps, adjustments, expected = {}, [], defaultdict(set)
    for binding in handoff['wire_bindings']:
        wire = binding['wire_id']
        if not binding['line_ids'] and not binding['terminals']:
            _require(wire in wires, 'Original empty native wire group disappeared')
            continue
        _require(wire in groups and wire not in maps, 'Exact distinct native wire group required')
        vertices = set()
        for row in groups[wire]:
            p = row['properties']
            vertices.add((_finite(p['startX']), _finite(p['startY'])))
            vertices.add((_finite(p['endX']), _finite(p['endY'])))
        xmap, ymap = {}, {}
        for terminal in binding['terminals']:
            key = terminal['primitive_id'], terminal['pin_id']
            _require(key in pins and str(pins[key]['PinNumber']) == terminal['pin_number']
                and pins[key].get('NoConnected') is False, 'Exact connected native pin/NoConnected identity required')
            pin = pins[key]
            exact = (round(pin['X'], 6), -round(pin['Y'], 6))
            near = [(math.dist(old, exact), old) for old in vertices if math.dist(old, exact) <= max_adjustment]
            _require(len(near) == 1, 'Native terminal needs one bounded unambiguous route endpoint')
            distance, old = near[0]
            for table, oldvalue, newvalue in ((xmap, old[0], exact[0]), (ymap, old[1], exact[1])):
                _require(oldvalue not in table or table[oldvalue] == newvalue, 'Conflicting measured endpoints on the same native route axis')
                table[oldvalue] = newvalue
            expected[key].add(wire)
            adjustments.append({'primitive_id': key[0], 'pin_id': key[1], 'wire_id': wire,
                'observed_source_endpoint': list(old), 'proposed_source_endpoint': list(exact), 'distance': distance})
        for axis, table in ((0, xmap), (1, ymap)):
            values = sorted({p[axis] for p in vertices})
            changed = [table.get(v, v) for v in values]
            _require(all(a < b for a, b in zip(changed, changed[1:])), 'Endpoint reseating would collapse or reverse route coordinates')
        maps[wire] = xmap, ymap
    updates = {}
    for wire, (xmap, ymap) in maps.items():
        for row in groups[wire]:
            p = deepcopy(row['properties'])
            for field in ('startX', 'endX'):
                p[field] = xmap.get(p[field], p[field])
            for field in ('startY', 'endY'):
                p[field] = ymap.get(p[field], p[field])
            updates[row['key']] = p
    restored = []
    nets = {b['wire_id']: b['net'] for b in handoff['wire_bindings']}
    for original in handoff['original_net_attributes']:
        key = tuple(original['key'])
        _require(key in by_key, 'Original NET attribute identity missing after native routing')
        old, current = original['properties'], by_key[key]['properties']
        wire = old['parentId']
        _require(wire in nets and old['key'] == current.get('key') == 'NET' and current.get('parentId') == wire,
            'NET cleanup owner/key drift')
        different = {k for k in old.keys() | current.keys() if _json(old.get(k)) != _json(current.get(k))}
        _require(different <= {'value', 'keyVisible', 'valueVisible'} and current.get('value') in (old.get('value'), nets[wire]),
            'Wire NET changed outside the explicit handoff')
        updates[key] = deepcopy(old)
        restored.append({'attribute_id': key[1], 'wire_id': wire, 'before': current, 'restored': old})
    _require(len(restored) == len(handoff['original_net_attributes']), 'Every handed-off NET attribute must be restored')
    output = [r['header_text'] + '||' + _json(updates[r['key']]) if r['key'] in updates else r['raw'] for r in rows]
    source = '|\n'.join(output) + '|\n'
    result = parse_source(source, snapshot['document'], 'sch')
    _require(not result['warnings'], 'Incomplete explicit cleanup source')
    original_line_ids = handoff.get('original_line_ids')
    current_line_ids = {row['id'] for row in parsed['line']}
    _require(isinstance(original_line_ids, list) and len(original_line_ids) == len(set(original_line_ids))
        and all(isinstance(ident, str) and ident for ident in original_line_ids)
        and set(original_line_ids) <= current_line_ids, 'Complete original LINE identities required for cleanup')
    shapes = defaultdict(list)
    for row in result['line']:
        p = row['properties']
        if p.get('lineGroup') in wires:
            shapes[p['lineGroup']].append(LineString([(p['startX'], -p['startY']), (p['endX'], -p['endY'])]))
    for key, pin in pins.items():
        point = Point(pin['X'], pin['Y'])
        actual = {wire for wire, segments in shapes.items() if any(s.distance(point) <= EPS for s in segments)}
        _require(actual == expected.get(key, set()), 'Exact full native terminal topology differs after proposed cleanup')
    return {'source': source, 'document': deepcopy(snapshot['document']), 'fingerprint': snapshot['fingerprint'],
        'target_fingerprint': content_fingerprint(result), 'terminal_adjustments': adjustments,
        'added_line_ids': sorted(current_line_ids - set(original_line_ids)),
        'restored_net_attributes': restored, 'verified_native_pin_count': len(pins), 'existing_geometry_eps': EPS,
        'scope': 'Explicit new bounded source edit; historical endpoint data stays unchanged; native worker success not claimed'}
