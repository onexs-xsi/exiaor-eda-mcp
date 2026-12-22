"""Check electrical contacts before editing ordinary orthogonal schematic wires."""
from collections import Counter, defaultdict
import json

from shapely import STRtree
from shapely.geometry import LineString, Point

from .connected_workflows import _point, _segments
from .document_refresh import _plain
from .document_source import content_fingerprint, parse_source
from .engineering_values import canonical_net
from .mcp_models import WireEdit, payload
from .schematic_graphics import _guard
from .schematic_pose import _number, _wire_model, _wire_rows
from .source_handoff import _hydrate, _replace, _text
from .store import fingerprint
from .text_patch import source_records


def terminals(components, pins):
    by_id = {c['PrimitiveId']: c for c in components}
    if (len(by_id) != len(components) or by_id.keys() != pins.keys()
            or any(c.get('ComponentType') not in ('part', 'netport', 'netflag', 'sheet') for c in components)):
        raise ValueError('Require complete native part and marker pins')
    items = {}
    for pid, rows in pins.items():
        if by_id[pid]['ComponentType'] == 'sheet' and rows != []:
            raise ValueError('A sheet frame cannot expose electrical pins')
        for pin in rows:
            key = pin['PrimitiveId']
            if key in items:
                raise ValueError('Duplicate pin identity')
            items[key] = dict(component_id=pid, designator=by_id[pid].get('Designator'),
                              component_type=by_id[pid]['ComponentType'], marker_net=by_id[pid].get('Net')
                              if by_id[pid]['ComponentType'] != 'part' else None,
                              pin_number=pin['PinNumber'], no_connect=pin.get('NoConnected'),
                              point=list(_point(pin['X'], pin['Y'])))
    if len(items) > 5000:
        raise ValueError('At most 5000 pins per edit')
    return items


def contacts(snapshot, terms, *, allow_points=False):
    segments = _segments(snapshot, allow_points=allow_points)
    tree = STRtree([s['shape'] for s in segments])
    groups, pins, crossings = defaultdict(list), defaultdict(set), set()
    for index, segment in enumerate(segments):
        key, shape = segment['wire'], segment['shape']
        groups[key].append([*segment['a'], *segment['b']])
        for i in tree.query(shape, predicate='intersects'):
            if i <= index:
                continue
            other = segments[i]
            where = shape.intersection(other['shape'])
            if where.geom_type != 'Point':
                raise ValueError('Ambiguous overlapping wire segments')
            point = _point(where.x, where.y)
            if key == other['wire']:
                continue
            # Preserve both the position and endpoint semantics of crossings and junctions.
            crossing = tuple(sorted((s['wire'], point in (s['a'], s['b'])) for s in (segment, other)))
            crossings.add((point, crossing))
    for key, pin in terms.items():
        for index in tree.query(Point(pin['point']), predicate='intersects'):
            pins[segments[index]['wire']].add(key)
    return dict(lines=dict(groups), pins={key: sorted(pins[key]) for key in groups},
                crossings=sorted(crossings))


def _ends(lines):
    degrees = Counter(tuple(xy) for row in lines for xy in (row[:2], row[2:]))
    ends = {key for key, degree in degrees.items() if degree == 1}
    if len(ends) != 2 or max(degrees.values()) > 2:
        raise ValueError('Only simple point-to-point wire groups can be edited')
    edges = defaultdict(set)
    shapes = []
    for x1, y1, x2, y2 in lines:
        a, b = (x1, y1), (x2, y2)
        edges[a].add(b)
        edges[b].add(a)
        shapes.append(LineString([a, b]))
    visited, stack = set(), [next(iter(ends))]
    while stack:
        node = stack.pop()
        if node in visited:
            continue
        visited.add(node)
        stack.extend(edges[node] - visited)
    if visited != degrees.keys():
        raise ValueError('Disconnected wire groups are ambiguous')
    tree = STRtree(shapes)
    if any(len(tree.query(piece, predicate='crosses')) for piece in shapes):
        raise ValueError('Self-crossing wire group')
    return ends


def _path(change):
    points = [(_number(x), _number(y)) for x, y in change.get('points', [])]
    if len(points) < 2 or not LineString(points).is_simple or points[0] == points[-1]:
        raise ValueError('Supply a simple path with distinct ends')
    lines = []
    for a, b in zip(points, points[1:]):
        if a == b or (a[0] != b[0] and a[1] != b[1]) or _point(*a) != a or _point(*b) != b:
            raise ValueError('Use nonzero orthogonal segments with at most six decimals')
        lines.append([*a, *b])
    return lines


def _label(change, lines):
    if 'label' in change:
        xy = [_number(v) for v in change['label']]
        if not any(LineString([s[:2], s[2:]]).covers(Point(xy)) for s in lines):
            raise ValueError('The requested NET label must lie on the reviewed route')
        return xy
    piece = max(lines, key=lambda s: abs(s[0] - s[2]) + abs(s[1] - s[3]))
    return [_number((piece[0] + piece[2]) / 2), _number((piece[1] + piece[3]) / 2)]


def _new_wire(rows, key, lines, label, net):
    ticket = max(row['header'].get('ticket', 0) for row in rows)
    z = max([0] + [p['zIndex'] for r in rows if type((p := r['properties']).get('zIndex')) is int]) + 1
    occupied = {row['key'][1] for row in rows}

    def add(kind, data):
        nonlocal ticket
        ticket += 1
        pid = key if kind == 'WIRE' else fingerprint([key, kind, ticket])[:16]
        if pid in occupied:
            raise ValueError('New wire ID conflicts with an existing record')
        occupied.add(pid)
        header = dict(id=pid, type=kind, ticket=ticket)
        row = dict(key=(kind, pid), header=header, header_text=json.dumps(header, separators=(',', ':')), properties=data)
        _replace(row)
        rows.append(row)

    add('WIRE', dict(zIndex=z))
    for x, y, xx, yy in lines:
        add('LINE', dict(lineGroup=key, startX=x, startY=-y, endX=xx, endY=-yy,
                         strokeColor=None, strokeStyle=None, strokeWidth=None, fillColor=None, fillStyle=None))
    style = dict(rotation=None, color=None, fontFamily=None, fontSize=None, fontWeight=None,
                 italic=None, underline=None, align=None, fillColor=None, parentId=key)
    add('ATTR', dict(style, x=label[0], y=-label[1], key='NET', value=net, keyVisible=False, valueVisible=True, zIndex=z))
    add('ATTR', dict(style, x=None, y=None, key='Relevance', value='[]', keyVisible=None, valueVisible=None, zIndex=z-1))


def _members(rows, key):
    group = [r for r in rows if r['key'] == ('WIRE', key) or r['properties'].get('lineGroup') == key
             or r['properties'].get('parentId') == key]
    ids = {r['key'][1] for r in group}
    if (any(r['properties'].get('locked') or r['properties'].get('groupId') for r in group)
            or any(r['properties'].get('parentId') in ids - {key} for r in rows)):
        raise ValueError('Wire or attached object is locked or has dependent records')
    return group


def build(snapshot, components, pins, wires, proof, changes):
    if not isinstance(changes, list) or not 1 <= len(changes) <= 32:
        raise ValueError('Specify 1..32 wire changes')
    if any('BUS' in row['type'] for row in snapshot['records']):
        raise ValueError('Bus-aware editing is required on this page')
    source, _ = _hydrate(snapshot['source'], components, proof['embedded_ids'])
    rows = source_records(source)
    _guard(rows, snapshot['document']['id'], proof)
    terms = terminals(components, pins)
    before = contacts(snapshot, terms)
    _wire_model(snapshot, wires)
    existing = {wire['PrimitiveId']: wire for wire in wires}
    wanted = {key: _plain({k: v for k, v in wire.items() if k != 'Line'}) for key, wire in existing.items()}
    changes = [payload(WireEdit.model_validate(change)) for change in changes]
    if any(change['action'] == 'rename' for change in changes):
        from . import schematic_net_rename
        return schematic_net_rename.build(snapshot, rows, components, terms, existing, before, wanted, changes)
    if any('new_net' in c for c in changes):
        raise ValueError('new_net is only valid for a rename')
    expected = dict(before['pins'])
    operations, touched, reroutes, deleted, created = [], set(), [], set(), set()
    for change in changes:
        key, action = change.get('primitive_id'), change['action']
        label = None
        if action == 'connect':
            if key or not change.get('net') or len(change.get('terminal_ids', [])) != 2:
                raise ValueError('Connect requires two explicit pin IDs, a name and a path with no existing wire ID')
            net = canonical_net(change['net'])
            lines = _path(change)
            label = _label(change, lines)
            key = fingerprint(['new-wire', snapshot['fingerprint'], change])[:16]
            created.add(key)
            _new_wire(rows, key, lines, label, net)
            expected[key] = sorted(change['terminal_ids'])
            wanted[key] = dict(PrimitiveId=key, PrimitiveType='Wire', Net=net, Color=None, LineType=None, LineWidth=None)
        else:
            if key not in existing:
                raise ValueError('Use an existing wire ID')
            group = _members(rows, key)
            net = existing[key]['Net']
            lines = before['lines'][key]
            ends = _ends(lines)
            if action == 'delete':
                if (set(change) != {'action', 'primitive_id', 'terminal_ids', 'net'} or change['net'] != net
                        or len(change['terminal_ids']) > 2
                        or sorted(change['terminal_ids']) != before['pins'][key]):
                    raise ValueError('Deletion requires the exact wire name and all affected terminal IDs')
                for row in group:
                    kind = row['key'][0]
                    props = row['properties']
                    if (kind not in ('WIRE', 'LINE', 'ATTR') or kind == 'ATTR'
                            and not (props['key'] == 'NET' or props['key'] == 'Relevance' and props['value'] == '[]')):
                        raise ValueError('Wire has additional attributes or dependencies')
                removed = {r['key'] for r in group}
                rows = [r for r in rows if r['key'] not in removed]
                deleted.add(key)
                del expected[key], wanted[key]
            else:
                if 'terminal_ids' in change or 'net' in change:
                    raise ValueError('Rerouting keeps terminal identities and net names fixed')
                lines = _path(change)
                if _ends(lines) != ends:
                    raise ValueError('Rerouting cannot move endpoints')
                reroutes.append(dict(primitive_id=key, line=lines))
                attrs = [r for r in group if r['key'][0] == 'ATTR' and r['properties'].get('key') == 'NET']
                if net:
                    attrs = [r for r in attrs if r['properties'].get('value') != '']
                if len(attrs) > 1 or ('label' in change and not attrs):
                    raise ValueError('Expected a unique NET attribute')
                if attrs and net:
                    props = attrs[0]['properties']
                    if 'label' not in change and props.get('x') is not None and props.get('y') is not None:
                        xy = (_number(props['x']), -_number(props['y']))
                        if any(LineString([a[:2], a[2:]]).covers(Point(xy)) for a in lines):
                            change['label'] = list(xy)
                    label = _label(change, lines)
                    props.update(x=label[0], y=-label[1])
                    _replace(attrs[0])
        if key in touched:
            raise ValueError('Edit each wire once')
        touched.add(key)
        operations.append(dict(primitive_id=key, net=net, action=action, before=before['lines'].get(key),
                               after=None if action == 'delete' else lines, label=label,
                               terminal_ids=before['pins'][key] if action == 'delete' else expected[key]))

    for operation in operations:
        key = operation['primitive_id']
        if operation['action'] not in ('connect', 'delete'):
            continue
        ids = operation['terminal_ids']
        ends = _ends(operation['after'] or operation['before'])
        if (len(ids) != len(set(ids)) or any(k not in terms or tuple(terms[k]['point']) not in ends for k in ids)
                or len({tuple(terms[k]['point']) for k in ids}) != len(ids)):
            raise ValueError('Terminal IDs do not match the distinct endpoints')
        if key in created and any(terms[k]['marker_net'] not in (None, operation['net']) for k in ids):
            raise ValueError('New wire net conflicts with a port or flag')
        if key in created and (any(terms[k]['no_connect'] is not False for k in ids)
                               or any(set(ids).intersection(keys) for keys in before['pins'].values())):
            raise ValueError('Connections require pins without NC marks or previous wire contacts')
    _wire_rows(rows, reroutes, fingerprint([snapshot['fingerprint'], operations]))
    result = _text(rows)
    _guard(source_records(result), snapshot['document']['id'], proof)
    parsed = parse_source(result, snapshot['document'], 'sch')
    after = contacts(parsed, terms)
    if before['crossings'] != after['crossings'] or expected != after['pins']:
        raise ValueError('Unexpected wire junction, crossing or pin contact')
    target = content_fingerprint(parsed)
    if target == snapshot['fingerprint']:
        raise ValueError('No wire changes requested')
    proof = dict(wire_properties=fingerprint(wanted), contacts=fingerprint(expected),
                 connectivity_changed=bool(created or deleted))
    return result, operations, proof, target
