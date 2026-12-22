"""Derive a single native source edit from the current page's own verified markers."""
from collections import Counter, defaultdict
from copy import deepcopy
import json

from . import marker_conversion_layout as layout, schematic_live_inventory, schematic_wires
from .document_source import parse_source, content_fingerprint
from .net_expression import wire_net_display_violations
from .schematic_pose import _wire_model
from .source_handoff import _hydrate, _replace, _text
from .store import fingerprint
from .text_patch import source_records

MODE = 'convert_named_wires'
WORKFLOW = 'schematic-marker-conversion'
_ALLOWED = {'COMPONENT', 'ATTR', 'WIRE', 'LINE', 'TEXT', 'RECT', 'DOCHEAD', 'CANVAS'}


def _kind(name):
    return 'netflag' if name == 'GND' else 'netport'


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def model(page, parts, pins, wires, *, review_crossings=False):
    _check(not page['warnings'] and set(page['record_counts']) <= _ALLOWED,
           'Unsupported source objects in marker conversion')
    schematic_live_inventory.verify(page['source'], page['document']['id'], parts, pins, wires)
    _wire_model(page, wires, allow_points=True)
    terms = schematic_wires.terminals(parts, pins)
    geometry = schematic_wires.contacts(page, terms, allow_points=True)
    _check(review_crossings or not geometry['crossings'], 'Crossing wire groups need manual review')
    native = {c['PrimitiveId']: c for c in parts}
    names = {w['PrimitiveId']: w['Net'] for w in wires}
    attached, effective = {}, {}
    for key, ids in geometry['pins'].items():
        seen = [terms[tid] for tid in ids]
        _check(not any(t['no_connect'] for t in seen), 'A wire touches an NC pin')
        markers = [t for t in seen if t['component_type'] != 'part']
        _check(len(markers) <= 1, 'Multiple existing markers on one wire require review')
        name = names[key]
        if markers:
            m = markers[0]
            _check(not name or name == m['marker_net'], 'Wire and marker names disagree')
            name = m['marker_net']
            attached[key] = m['component_id']
        _check(isinstance(name, str) and len(name) <= 128 and name == name.strip()
               and not any(ord(c) < 32 for c in name), 'Invalid native network name')
        effective[key] = name
    marker_ids = {k for k, c in native.items() if c['ComponentType'] in ('netport', 'netflag')}
    _check(len(attached) == len(marker_ids) and set(attached.values()) == marker_ids,
           'Every existing marker must be bound to exactly one wire')
    for key, lines in geometry['lines'].items():
        # Each named group must be one physical island. A label may not be
        # removed when only one of several disjoint pieces has an anchor.
        if effective[key] and len(lines) > 1:
            edges = defaultdict(set)
            for line in lines:
                a, b = tuple(line[:2]), tuple(line[2:])
                edges[a].add(b)
                edges[b].add(a)
            reached, stack = set(), [a]
            while stack:
                item = stack.pop()
                if item not in reached:
                    reached.add(item)
                    stack.extend(edges[item] - reached)
            _check(reached == edges.keys(), 'Disconnected wire group needs separate markers')
    contacts = {k: sorted(tid for tid in ids if terms[tid]['component_type'] == 'part')
                for k, ids in geometry['pins'].items()}
    return dict(native=native, terms=terms, pins=pins, geometry=geometry, attached=attached,
                effective=effective, names=names, contacts=contacts)


def _eligible(group, part):
    ref = part['Component']
    fields = {r['properties']['key']: r['properties'].get('value') for r in group[1:]}
    props = group[0]['properties']
    return (set(props) <= {'partId', 'x', 'y', 'rotation', 'isMirror', 'attrs', 'zIndex', 'locked'}
        and set(props.get('attrs') or {}) <= {'DeviceName', 'FootprintName', 'Devices', 'Footprints'}
        and all((props.get('attrs') or {}).get(k) in (None, '[]', []) for k in ('Devices', 'Footprints'))
        and len(fields) == len(group)-1 and set(fields) <= {
        'Symbol', 'Device', 'Name', 'Global Net Name', 'Relevance', 'Description', 'Footprint',
        '3D Model', '3D Model Title', '3D Model Transform'}
        and fields.get('Relevance') in (None, '', '[]')
        and fields.get('Description') in (None, '', ref['name'])
        and all(not fields.get(k) for k in ('Footprint', '3D Model', '3D Model Title', '3D Model Transform'))
        and not part.get('UniqueId') and not part.get('Designator') and not part.get('Mirror')
        and not any(r['properties'].get('locked') or r['properties'].get('groupId') for r in group)
        and all(not r['properties'].get('keyVisible') and (r['properties'].get('key') == 'Name'
                or not r['properties'].get('valueVisible')) for r in group[1:]))


def _template(groups, native, kind, boxes, pins):
    ground = kind == 'netflag'
    wanted = 'Ground-GND' if ground else 'Netport-IN'
    for key in sorted(groups):
        part, group = native[key], groups[key]
        if (part['ComponentType'] != kind or _kind(part['Net']) != kind
                or part['Rotation'] != 0 or not _eligible(group, part)
                or part['Component'].get('name') != wanted or part['Symbol'].get('name') != wanted):
            continue
        fields = {r['properties']['key']: r['properties'] for r in group[1:]}
        if ground:
            if part['Net'] != 'GND' or fields.get('Global Net Name', {}).get('value') != 'GND':
                continue
        elif pins[key][0]['PinName'] != 'IN' or not fields['Name'].get('valueVisible'):
            continue
        x, y = part['X'], part['Y']
        left, low, right, high = layout._bounds(boxes[key])
        relative = (left-x, low-y, right-x, high-y)
        expected = (-10.5, -19.5, 10.5, -9.5) if ground else (-40.5, -5.5, -9.5, 5.5)
        if all(abs(a-b) <= 0.6 for a, b in zip(relative, expected)):
            return group
    raise ValueError(f'Need a verified unrotated {wanted} example on this page')


def _render(rows, templates, tasks, removed, seed):
    occupied = {r['key'][1] for r in rows}
    ticket = max(r['header'].get('ticket', 0) for r in rows)
    z = max((r['properties'].get('zIndex') or 0) for r in rows)
    output = [r for r in rows if r['key'][1] not in removed]
    _check(not any(r['properties'].get('parentId') in removed for r in output),
           'Dependent objects refer to a removed marker or label')

    def append(kind, props):
        nonlocal ticket
        ticket += 1
        key = fingerprint([seed, kind, ticket])[:16]
        _check(key not in occupied, 'Marker identifier collision')
        occupied.add(key)
        header = dict(type=kind, ticket=ticket, id=key)
        row = dict(header_text=json.dumps(header, separators=(',', ':')), properties=props)
        _replace(row)
        output.append(row)
        return key

    for task in tasks:
        name, kind = task['net'], task['kind']
        template = templates[kind]
        pose = deepcopy(template[0]['properties'])
        x, y = task['anchor']
        dx, dy = task['direction']
        # An interior attachment must be a real segment endpoint. Retain
        # the existing group and style, splitting one line without rerouting.
        for row in rows:
            line = row['properties']
            if row['key'][0] != 'LINE' or line.get('lineGroup') != task['wire']:
                continue
            a, b = (line['startX'], -line['startY']), (line['endX'], -line['endY'])
            if (x, y) in (a, b) or not layout._hits(layout._area(*a, *b), (x, y, x, y)):
                continue
            _check('split' not in task and not line.get('locked') and not line.get('groupId'),
                   'Interior attachment is ambiguous or locked')
            second = dict(line, startX=x, startY=-y)
            line.update(endX=x, endY=-y)
            _replace(row)
            task['split'] = [row['key'][1], append('LINE', second)]
        ox, oy = pose['x'], -pose['y']
        z += 1
        pose.update(x=x, y=-y, rotation=task['rotation'], zIndex=z)
        key = append('COMPONENT', pose)
        task.update(marker_id=key, template_id=template[0]['key'][1])
        for r in template[1:]:
            a = deepcopy(r['properties'])
            a['parentId'] = key
            if a.get('x') is not None and a.get('y') is not None:
                a.update(x=x+a['x']-ox, y=-y+a['y']+oy)
            if a['key'] == 'Name':
                if kind == 'netport':
                    offset = (45+layout._size(name)[0])/2 if dy else 45
                    a.update(value=name, x=x+offset*dx, y=-(y+offset*dy), rotation=90 if dy else 0,
                             align='CENTER_MIDDLE' if dy else 'LEFT_MIDDLE' if dx > 0 else 'RIGHT_MIDDLE',
                             keyVisible=False, valueVisible=True, fontSize=10)
                else:
                    a.update(value='GND', keyVisible=False, valueVisible=False)
            aid = append('ATTR', a)
            if a['key'] == 'Name':
                task['name_id'] = aid
    return _text(output)


def _inputs(page, before):
    native, names = before['native'], before['effective']
    source, caches = _hydrate(page['source'], list(native.values()), ())
    _check(not any(row['hydrated'] for row in caches), 'Resolve missing device caches before conversion')
    rows = source_records(source)
    displays = wire_net_display_violations(source)
    by_id = {r['key'][1]: r for r in rows}
    groups = {key: [by_id[key]] for key in before['attached'].values()}
    removed, labels = set(), Counter()
    for r in rows:
        if r['key'][0] != 'ATTR':
            continue
        a = r['properties']
        parent = a.get('parentId')
        if parent in groups:
            groups[parent].append(r)
        if a['key'] == 'NET' and (a.get('value') or a.get('keyVisible')):
            _check(parent in names and names[parent] and a['value'] == names[parent]
                   and not a.get('locked') and not by_id[parent]['properties'].get('locked'),
                   'A wire label is ambiguous or locked')
            removed.add(r['key'][1])
            labels[parent] += 1
    _check(set(labels) == {key for key, name in before['names'].items() if name},
           'Native named wires need exact source labels')
    tasks, retained = [], []
    for wire, name in sorted(names.items()):
        if not name:
            continue
        existing = before['attached'].get(wire)
        kind = _kind(name)
        if existing and native[existing]['ComponentType'] == kind:
            retained.append(existing)
            continue
        _check(not by_id[wire]['properties'].get('locked'), 'Cannot convert a locked wire')
        anchor = None
        if existing:
            part = native[existing]
            _check(_eligible(groups[existing], part), 'Existing marker has protected metadata or is locked')
            removed.update(r['key'][1] for r in groups[existing])
            anchor = [part['X'], part['Y']]
        tasks.append(dict(wire=wire, net=name, kind=kind, replace=existing, preferred=anchor))
    _check(len(tasks) <= 100 and len(labels) <= 100, 'At most 100 marker changes per page')
    return rows, groups, removed, labels, displays, tasks, retained


def build(page, parts, pins, wires, boxes):
    before = model(page, parts, pins, wires)
    native, names = before['native'], before['effective']
    _check(set(boxes) == set(layout.measure_ids(page, parts)), 'Incomplete measured obstacles')
    rows, groups, removed, labels, displays, tasks, retained = _inputs(page, before)
    failed = layout.arrange(page, before['geometry'], before['terms'], boxes, pins, tasks)
    summary = dict(named_wires=len(labels), ground_wires=sum(names[k] == 'GND' for k in labels),
                   visible_labels=len(displays), labels_removed=sum(labels.values()), markers_preserved=len(retained),
                   markers_added=sum(not t['replace'] for t in tasks), markers_replaced=sum(bool(t['replace']) for t in tasks),
                   flags=sum(n == 'GND' for n in names.values()), ports=sum(n not in ('', 'GND') for n in names.values()),
                   no_free_end=sum(not t['free_ends'] and not t['replace'] for t in tasks),
                   part_pins=sum(t['component_type'] == 'part' for t in before['terms'].values()),
                   wire_groups=len(wires), unnamed_wires=sum(not name for name in names.values()))
    if failed:
        return dict(state='blocked', blocked_wires=failed, summary=summary)
    if not removed and not tasks:
        return dict(state='already_converted', summary=summary)
    templates = {kind: _template(groups, native, kind, boxes, pins) for kind in sorted({t['kind'] for t in tasks})}
    target = _render(rows, templates, tasks, removed, page['fingerprint'])
    summary['line_splits'] = sum('split' in t for t in tasks)
    parsed = parse_source(target, page['document'], 'sch')
    _check(not wire_net_display_violations(target) and parsed['record_counts']['WIRE'] == len(wires),
           'Source delta changed wires or left duplicate labels')
    projected = project(before, tasks, parsed, wires)
    verify(before, projected, tasks, retained)
    return dict(state='planned', source=target, target_fingerprint=content_fingerprint(parsed),
                tasks=tasks, retained=retained, summary=summary)


def project(before, tasks, parsed, wires):
    """Test the proposed contact graph independently of the placement search."""
    remove = {t['replace'] for t in tasks}
    native = {k: c for k, c in before['native'].items() if k not in remove}
    pins = {k: v for k, v in before['pins'].items() if k not in remove}
    for t in tasks:
        k, original = t['marker_id'], t['template_id']
        x, y = t['anchor']
        native[k] = dict(before['native'][original], X=x, Y=y, Rotation=t['rotation'],
                         PrimitiveId=k, Net=t['net'], Name=t['net'])
        pin = before['pins'][original][0]
        pins[k] = [dict(pin, X=x, Y=y, PrimitiveId=k+pin['PrimitiveId'][len(original):])]
    lines = defaultdict(list)
    for row in parsed['line']:
        a = row['properties']
        lines[a['lineGroup']].extend([a['startX'], -a['startY'], a['endX'], -a['endY']])
    target = [dict(w, Line=lines[w['PrimitiveId']], Net='') for w in wires]
    return model(parsed, list(native.values()), pins, target)


def verify(before, after, tasks, retained):
    from .schematic_reopen import component_digest
    from .workflow_helpers import plain
    _check(before['contacts'] == after['contacts'] and before['effective'] == after['effective'],
           'Wire groups, terminal contacts or effective network names changed')
    _check(not any(after['names'].values()), 'Wire-owned names remain after conversion')
    new = {t['marker_id'] for t in tasks}
    prior = before['native'].keys() - {t['replace'] for t in tasks}
    _check(after['native'].keys() == prior | new and not prior & new
           and component_digest([before['native'][k] for k in prior])
           == component_digest([after['native'][k] for k in prior]),
           'Unrelated component or marker identity changed')
    def prior_pins(m):
        return plain({k: {row['PrimitiveId']: row for row in m['pins'][k]} for k in prior})
    _check(prior_pins(before) == prior_pins(after), 'Original pin identity, placement or NC state changed')
    _check(set(after['attached'].values()) == new | set(retained), 'Unexpected marker coverage')
    for wire, owner in after['attached'].items():
        _check(after['native'][owner]['ComponentType'] == _kind(after['effective'][wire]),
               'Wrong network expression type')
        if owner in retained:
            _check(before['attached'].get(wire) == owner, 'Retained marker contact changed')
    for task in tasks:
        key = task['marker_id']
        c, ref = after['native'][key], before['native'][task['template_id']]
        _check(after['attached'].get(task['wire']) == key and c['ComponentType'] == task['kind']
               and c['Name'] == c['Net'] == task['net'] and [c['X'], c['Y']] == task['anchor']
               and c['Rotation'] % 360 == task['rotation'] and not c['Mirror']
               and c['Component'] == ref['Component'] and c['Symbol'] == ref['Symbol'],
               'Converted marker lost its native identity, pose or wire association')
    # Verify the exact segment delta independently of the source serializer.
    for wire, original in before['geometry']['lines'].items():
        expected = []
        split = next((t['anchor'] for t in tasks if t['wire'] == wire and 'split' in t), None)
        for line in original:
            a, b = line[:2], line[2:]
            if split and split not in (a, b) and layout._hits(layout._area(*line), (*split, *split)):
                expected.extend([a+split, split+b])
            else:
                expected.append(line)
        _check(sorted(expected) == sorted(after['geometry']['lines'][wire]), 'Wire path changed')
