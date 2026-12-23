"""Build a single reviewed schematic edit from measured parts, terminals and wire groups."""
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
import json
import math

from shapely import STRtree
from shapely.geometry import LineString, Point

from .connected_workflows import _point, _segments, route_pin_moves
from .document_refresh import _plain
from .document_source import content_fingerprint, parse_source
from .source_handoff import _hydrate, _replace, _text
from .store import fingerprint
from .text_patch import source_records
from .transform_workflows import check_transform_changes


def _number(value):
    if type(value) not in (int, float) or abs(value) > 1_000_000 or not math.isfinite(value):
        raise ValueError('Expected a bounded finite schematic coordinate')
    return int(value) if value == int(value) else value


def _angle(value):
    if _number(value) % 90:
        raise ValueError('Use quarter-turn schematic rotations')
    return int(value) % 360


def _pose(x, y, rotation, mirror):
    if type(mirror) is not bool:
        raise ValueError('Expected explicit native mirror state')
    return dict(x=_number(x), y=_number(y), rotation=_angle(rotation), mirror=mirror)


def _move_pin(pin, old, new):
    """In API coordinates V4 mirrors about the vertical axis after rotation."""
    dx, dy = _number(pin['X']) - old['x'], _number(pin['Y']) - old['y']
    angle = _angle(pin['Rotation'])
    if old['mirror']:
        dx, angle = -dx, 180 - angle
    turn = (new['rotation'] - old['rotation']) % 360
    for _ in range(turn // 90):
        dx, dy = -dy, dx
    angle += turn
    if new['mirror']:
        dx, angle = -dx, 180 - angle
    return {**pin, 'X': _number(round(new['x'] + dx, 9)), 'Y': _number(round(new['y'] + dy, 9)),
            'Rotation': angle % 360}


def _pin_map(pins):
    return {key: {pin['PrimitiveId']: pin for pin in values} for key, values in pins.items()}


def _contacts(snapshot, pins):
    """Include disconnected pins and pin-to-pin contacts in the invariant."""
    segments = _segments(snapshot, allow_points=True)
    owners, wires = defaultdict(list), {}
    tree = STRtree([s['shape'] for s in segments])
    for pid, pin in sorted(_pin_map(pins).items()):
        for aid, row in sorted(pin.items()):
            xy = _point(row['X'], row['Y'])
            owners[xy].append((pid, aid))
            point = Point(xy)
            wires[pid, aid] = sorted({segments[i]['wire'] for i in tree.query(point, predicate='intersects')})
    return fingerprint([sorted(wires.items()), sorted(owners.values())])


def _canonical_lines(lines):
    return sorted(tuple(sorted((_point(x, y), _point(x2, y2)))) for x, y, x2, y2 in lines)


def _wire_model(snapshot, wires, *, allow_points=False):
    """Independently compare primitive geometry to the source, retaining all native styles."""
    groups = defaultdict(list)
    for segment in _segments(snapshot, allow_points=allow_points):
        groups[segment['wire']].append((*segment['a'], *segment['b']))
    result = {}
    for row in wires:
        key, line = row['PrimitiveId'], row.get('Line')
        if isinstance(line, list) and line and all(isinstance(s, list) and len(s) == 4 for s in line):
            line = [value for segment in line for value in segment]
        if not isinstance(line, list) or not line or len(line) % 4:
            raise ValueError(f'Unverified native line representation on {key}')
        if _canonical_lines([line[i:i+4] for i in range(0, len(line), 4)]) != _canonical_lines(groups[key]):
            raise ValueError(f'Native wire disagrees with source on {key}')
        result[key] = {k: v for k, v in row.items() if k != 'Line'}
    if set(groups) != set(result) or len(result) != len(wires):
        raise ValueError('Incomplete native wire or line coverage')
    return fingerprint(_plain(result))


def _pin_model(pins):
    model = _plain(_pin_map(pins))
    for rows in model.values():
        for row in rows.values():
            for key in ('X', 'Y'):
                row[key] = _number(round(row[key], 6))
            row['Rotation'] = _angle(row['Rotation'])
    return fingerprint(model)


def evidence(snapshot, parts, pins, wires):
    return dict(components=fingerprint(_plain(parts)), pins=_pin_model(pins),
                wire_properties=_wire_model(snapshot, wires, allow_points=True), terminals=_contacts(snapshot, pins))


def _path_penalty(snapshot, pins):
    # Prefer approaches that leave the pin shaft clear and retain the original NET text anchor.
    stems, labels = [], defaultdict(list)
    for part in pins.values():
        for pin in part:
            length = _number(pin.get('PinLength', 0))
            if length > 0:
                x, y = pin['X'], pin['Y']
                dx, dy = [(1, 0), (0, 1), (-1, 0), (0, -1)][_angle(pin['Rotation']) // 90]
                stems.append(LineString([(x, y), (x - dx * length, y - dy * length)]))
    for row in snapshot.get('attr', []):
        a = row['properties']
        if (a.get('key') == 'NET' and a.get('valueVisible') is True
                and a.get('x') is not None and a.get('y') is not None):
            labels[a['parentId']].append(Point(_number(a['x']), -_number(a['y'])))

    def score(wire, candidate):
        overlap = sum(candidate.intersection(pin).length for pin in stems if candidate.intersects(pin))
        return overlap, sum(not candidate.covers(pt) for pt in labels[wire])

    return score


def _targets(snapshot, parts, pins, changes):
    if not isinstance(changes, list) or any(not isinstance(c, dict) or
            not isinstance(c.get('primitive_id'), str) for c in changes):
        raise ValueError('Specify explicit part IDs and geometry')
    check_transform_changes(changes, parts, markers=True)
    if snapshot.get('wire') and len(changes) > 20:
        raise ValueError('Select at most 20 parts on a connected page')
    selected = {c['primitive_id'] for c in changes}
    for row in snapshot['records']:
        props = row['properties']
        owner = str(props.get('parentId') or '')
        if props.get('locked') and (row['id'] in selected or any(
                owner == pid or owner.startswith(pid + '-') for pid in selected)):
            raise ValueError('Selected component or attribute is locked')
    moves, terminals = [], []
    expected_parts, expected_pins = deepcopy(parts), deepcopy(pins)
    source_parts = {r['id']: r['properties'] for r in snapshot.get('component', [])}
    for change in changes:
        pid = change['primitive_id']
        part, props = parts[pid], source_parts[pid]
        old = _pose(part['X'], part['Y'], part['Rotation'], part['Mirror'])
        if old != _pose(props.get('x'), -_number(props.get('y')), props.get('rotation'), props.get('isMirror')):
            raise ValueError(f'Native component pose disagrees with source on {pid}')
        new = _pose(**{k: change.get(k, v) for k, v in old.items()})
        if new == old:
            raise ValueError(f'Component {pid} already has this pose')
        dx, dy = new['x'] - old['x'], new['y'] - old['y']
        expected_parts[pid].update(X=new['x'], Y=new['y'], Rotation=new['rotation'], Mirror=new['mirror'])
        moves.append(dict(primitive_id=pid, before=old, after=new, delta=[dx, dy]))
        if part['ComponentType'] in ('netflag', 'netport'):
            moves[-1].update(marker=part['ComponentType'], net=part['Net'])
        if not pins.get(pid) or len({str(v.get('PinNumber')) for v in pins[pid]}) != len(pins[pid]):
            raise ValueError(f'Missing or ambiguous pin identities on {pid}')
        expected_pins[pid] = [_move_pin(pin, old, new) for pin in pins[pid]]
        for pin, moved in zip(pins[pid], expected_pins[pid], strict=True):
            terminals.append(dict(primitive_id=pid, pin_id=pin['PrimitiveId'], pin_number=str(pin['PinNumber']),
                                  before=list(_point(pin['X'], pin['Y'])), after=list(_point(moved['X'], moved['Y']))))
    return moves, terminals, expected_parts, expected_pins


def _wire_rows(rows, wires, namespace):
    edits = {w['primitive_id']: w['line'] for w in wires}
    if not edits:
        return [], []
    existing = {row['key'][1] for row in rows}
    grouped = defaultdict(list)
    for row in rows:
        kind, _ = row['key']
        props = row['properties']
        if kind == 'LINE' and props.get('lineGroup') in edits:
            grouped[props['lineGroup']].append(row)
        if props.get('parentId') in edits and props.get('locked'):
            raise ValueError('An affected wire attribute is locked')
    ticket = max(row['header'].get('ticket', 0) for row in rows)
    added, removed = [], []
    for key, lines in edits.items():
        old = grouped[key]
        shape_fields = {'startX', 'startY', 'endX', 'endY'}
        if not old or len({fingerprint({k: v for k, v in row['properties'].items()
                                       if k not in shape_fields}) for row in old}) != 1:
            raise ValueError('Affected wire has missing segments or multiple stroke styles')
        for i, (x1, y1, x2, y2) in enumerate(lines):
            if i < len(old):
                row = old[i]
            else:
                ticket += 1
                ident = sha256(f'{namespace}:{key}:{i}'.encode()).hexdigest()[:16]
                if ident in existing:
                    raise ValueError('New line ID collides with a source record')
                existing.add(ident)
                row = deepcopy(old[0])
                row['key'] = ('LINE', ident)
                row['header'].update(id=ident, ticket=ticket)
                row['header_text'] = json.dumps(row['header'], ensure_ascii=False, separators=(',', ':'))
                rows.append(row)
                added.append(ident)
            row['properties'].update(startX=_number(x1), startY=_number(-y1), endX=_number(x2), endY=_number(-y2))
            _replace(row)
        removed.extend(r['key'][1] for r in old[len(lines):])
    if removed:
        discard = set(removed)
        if any(r['properties'].get('parentId') in discard for r in rows):
            raise ValueError('Cannot discard a line segment with attached attributes')
        rows[:] = [r for r in rows if r['key'][1] not in discard]
    return added, removed


def _reversed_leads(snapshot, parts, pins, geometry):
    """A straight marker lead may cross its fixed part pin only to point outward."""
    markers = {m['primitive_id'] for m in geometry['changes'] if m.get('marker')}
    if not markers or not geometry['wires']:
        return []
    from .marker_contacts import pin_axis
    segments = _segments(snapshot, allow_points=True)
    anchors = defaultdict(list)
    for owner, rows in pins.items():
        for pin in rows:
            anchors[_point(pin['X'], pin['Y'])].append((owner, pin))
    repairs = []
    for move in geometry['pin_moves']:
        if move['primitive_id'] not in markers:
            continue
        start, end = tuple(move['before']), tuple(move['after'])
        for edge in segments:
            if start not in (edge['a'], edge['b']):
                continue
            fixed = edge['b'] if edge['a'] == start else edge['a']
            if fixed == end or not LineString([start, end]).contains(Point(fixed)):
                continue
            wire = edge['wire']
            proposed = geometry['wires']
            if (len(geometry['changes']) != 1 or len(anchors[fixed]) != 1 or len(anchors[start]) != 1
                    or len(proposed) != 1 or proposed[0]['primitive_id'] != wire
                    or _canonical_lines(proposed[0]['line']) != [tuple(sorted((fixed, end)))]
                    or sum(s['wire'] == wire for s in segments) != 1):
                raise ValueError('Reverse only one isolated marker lead with one fixed part pin')
            owner, pin = anchors[fixed][0]
            if (parts[owner]['ComponentType'] != 'part' or pin.get('NoConnected') is not False
                    or anchors[start][0][1].get('NoConnected') is not False
                    or sum(d * (b-a) for d, a, b in zip(pin_axis(pin), fixed, end)) <= 0):
                raise ValueError('Reversed marker lead must extend outward from an enabled part pin')
            repairs.append(dict(wire_id=wire, marker_id=move['primitive_id'], fixed_pin_id=pin['PrimitiveId'],
                                fixed=list(fixed), before=list(start), after=list(end)))
    return repairs


def _rewrite(rows, geometry, namespace):
    changes = {m['primitive_id']: m for m in geometry['changes']}
    deltas = {k: v['delta'] for k, v in changes.items()}
    for pin in geometry['pin_moves']:
        deltas[pin['pin_id']] = [a - b for a, b in zip(pin['after'], pin['before'], strict=True)]
    moved_attrs = []
    reversed_leads = {r['wire_id']: r for r in geometry.get('reversed_leads', [])}
    for row in rows:
        kind, ident = row['key']
        props = row['properties']
        if kind == 'COMPONENT' and ident in changes:
            pose = changes[ident]['after']
            props.update(x=pose['x'], y=-pose['y'], rotation=pose['rotation'], isMirror=pose['mirror'])
            _replace(row)
        if kind != 'ATTR':
            continue
        owner = props.get('parentId')
        if owner in reversed_leads and props.get('key') == 'NET':
            lead = reversed_leads[owner]
            if props.get('value') != '' or props.get('keyVisible') is not False:
                raise ValueError('Cannot reverse a lead with an independent network label')
            # Keep an empty host-generated midpoint on the same segment.
            if props.get('x') is not None or props.get('y') is not None:
                def midpoint(side):
                    return [(a+b)/2 for a, b in zip(lead['fixed'], lead[side])]
                if [props.get('x'), -_number(props.get('y'))] != midpoint('before'):
                    raise ValueError('Unexpected empty network label position on reversed lead')
                x, y = midpoint('after')
                props.update(x=_number(x), y=_number(-y))
                _replace(row)
                moved_attrs.append(ident)
            continue
        if owner not in deltas:
            if any(str(owner).startswith(k + '-') for k in changes):
                raise ValueError('Unverified pin attribute owner')
            continue
        if props.get('x') is None and props.get('y') is None:
            continue
        dx, dy = deltas[owner]
        movement = changes.get(owner, {})
        if movement.get('marker') and props.get('key') == 'Name':
            old, new = movement['before'], movement['after']
            x, y = _number(props.get('x')) - old['x'], -_number(props.get('y')) - old['y']
            turns = (new['rotation'] - old['rotation']) % 360 // 90
            for _ in range(turns):
                x, y = -y, x
            dx, dy = new['x'] + x - props['x'], new['y'] + y + props['y']
        if dx or dy:
            # Keep user-placed text upright and move it with its exact owner.
            props.update(x=_number(round(_number(props.get('x')) + dx, 9)),
                         y=_number(round(_number(props.get('y')) - dy, 9)))
            _replace(row)
            moved_attrs.append(ident)
    added, removed = _wire_rows(rows, geometry['wires'], namespace)
    geometry.update(attribute_ids=moved_attrs, added_line_ids=added, removed_line_ids=removed)
    return _text(rows)


def build(snapshot, components, pins, wires, proof, changes, routing):
    """Return the exact source to submit, geometry preview and expected native readback."""
    if snapshot.get('warnings') or snapshot.get('kind') != 'sch' or routing not in ('chains', 'tails'):
        raise ValueError('A complete native schematic and supported routing mode are required')
    if any('BUS' in row['type'] for row in snapshot['records']):
        raise ValueError('A page containing buses needs bus-aware routing')
    from .schematic_net_display import guard
    guard(source_records(snapshot['source']), proof)
    ids = [r['key'][1] for r in source_records(snapshot['source']) if r['key'][1] is not None]
    if len(ids) != len(set(ids)):
        raise ValueError('Source identity is reused across record types')
    parts = {c['PrimitiveId']: c for c in components}
    frames = {key for key, c in parts.items() if c['ComponentType'] == 'sheet'}
    if (len(parts) > 500 or sum(map(len, pins.values())) > 5000 or set(parts) != set(pins)
            or frames != set(proof.get('frame_ids', [])) or any(pins[pid] != [] for pid in frames)
            or any(c['ComponentType'] not in ('part', 'netport', 'netflag', 'sheet') for c in components)):
        raise ValueError('Require measured parts, ports, flags and verified zero-pin frames on this page')
    original = evidence(snapshot, parts, pins, wires)
    moves, terminals, future_parts, future_pins = _targets(snapshot, parts, pins, changes)
    geometry = route_pin_moves(snapshot, pins, moves, terminals, routing=routing, require_wires=False,
                               path_penalty=_path_penalty(snapshot, future_pins), preserve_points=True)
    namespace = fingerprint([snapshot['fingerprint'], moves, routing])
    geometry['reversed_leads'] = _reversed_leads(snapshot, parts, pins, geometry)
    source, references = _hydrate(snapshot['source'], components, proof['embedded_ids'])
    geometry['device_cache_ids'] = sorted(r['primitive_id'] for r in references if r['hydrated'])
    candidate = _rewrite(source_records(source), geometry, namespace)
    source_records(candidate)  # Apply the same size and duplicate checks to the complete edit.
    parsed = parse_source(candidate, snapshot['document'], 'sch')
    contacts = _contacts(parsed, future_pins)
    if contacts != original['terminals']:
        raise ValueError('The proposed route would change pin-to-wire or pin-to-pin connectivity')
    wanted = {**original, 'pins': _pin_model(future_pins), 'components': fingerprint(_plain(future_parts))}
    return candidate, geometry, wanted, content_fingerprint(parsed)
