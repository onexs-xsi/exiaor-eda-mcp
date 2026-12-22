"""Opt-in same-net junctions and left-facing OUT ports. Never dispatch editor calls here."""
from collections import defaultdict
from copy import deepcopy
import json
import math

from shapely.geometry import LineString, Point, box

from . import marker_conversion as conv, marker_conversion_layout as layout
from .document_source import content_fingerprint, parse_source
from .net_expression import wire_net_display_violations
from .schematic_reopen import component_digest
from .source_handoff import _replace, _text
from .store import fingerprint
from .text_patch import source_records
from .workflow_helpers import plain


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_request(request):
    if (not isinstance(request, dict) or set(request) != {'join_wires', 'left_out'}
            or not isinstance(request['join_wires'], list) or not 1 <= len(request['join_wires']) <= 20
            or not isinstance(request['left_out'], dict) or len(request['left_out']) > 20
            or not all(isinstance(k, str) and k for k in [*request['join_wires'], *request['left_out']])
            or len(set(request['join_wires'])) != len(request['join_wires'])):
        raise ValueError('Specify distinct join_wires and left_out mapping of OUT port IDs to [] or [x, y]')
    for point in request['left_out'].values():
        require(isinstance(point, list) and len(point) in (0, 2)
                and all(type(v) in (int, float) and math.isfinite(v) for v in point),
                'Expected [] or a finite port anchor [x, y]')


def _joins(before, requests, labels):
    """Only a two-terminal named wire crossing its own anchored port stub."""
    todo = set(requests)
    require(len(labels) == len(todo) and {a['wire_id'] for a in labels} == todo,
            'Select every visible, nonempty wire name exactly once')
    used, result = set(), []
    for point, pair in before['geometry']['crossings']:
        loose = [w for w, end in pair if w in todo]
        require(len(loose) == 1 and not any(end or w in used for w, end in pair),
                'Only isolated interior same-net intersections are supported')
        drop = loose[0]
        keep, = [w for w, _ in pair if w != drop]
        used.update((keep, drop))
        owner = before['attached'].get(keep)
        net = before['effective'][drop]
        require(net and net != 'GND' and owner and drop not in before['attached']
                and before['native'][owner]['ComponentType'] == 'netport'
                and before['names'][drop] == before['names'][keep] == before['effective'][keep] == net
                and len(before['contacts'][drop]) == 2 and len(before['contacts'][keep]) == 1,
                'Intersection lacks a unique, matching, port-backed network')
        for w in (drop, keep):
            lines = before['geometry']['lines'][w]
            require(len(lines) == 1 and len(before['geometry']['pins'][w]) == 2 and
                    {tuple(before['terms'][t]['point']) for t in before['geometry']['pins'][w]}
                    == {tuple(lines[0][:2]), tuple(lines[0][2:])}, 'Junction needs two measured endpoints per line')
        result.append(dict(remove=drop, retain=keep, net=net, point=[int(i) if i == int(i) else i for i in point], marker=owner))
    require(todo == {r['remove'] for r in result}, 'Not all selected wire names have a safe junction')
    return result


def _ports(before, request, attrs, boxes):
    owner = {v: k for k, v in before['attached'].items()}
    result = []
    for key, target in sorted(request.items()):
        c = before['native'].get(key, {})
        require(key in owner and c.get('ComponentType') == 'netport'
                and c['Component']['name'] == c['Symbol']['name'] == 'Netport-OUT'
                and c.get('Rotation') == 0 and not c.get('Mirror')
                and before['pins'][key][0]['PinName'] == 'OUT',
                'Select only measured unmirrored rotation-zero OUT ports')
        x, y = c['X'], c['Y']
        name, = [r for r in attrs[key] if r['properties']['key'] == 'Name']
        aid = name['key'][1]
        a = name['properties']
        require(a.get('valueVisible') is True and not a.get('keyVisible') and a.get('value') == c['Net']
                and a.get('rotation') in (None, 0) and a.get('fontSize') == 10,
                'Need a visible horizontal 10-unit OUT label')
        left, low, right, high = layout._bounds(boxes[key])
        require(all(abs(v - goal) <= .6 for v, goal in zip((left-x,low-y,right-x,high-y), (9.5,-5.5,40.5,5.5))),
                'Unrecognized OUT body bounds')
        l, b, r, t = layout._bounds(boxes[aid])
        require(0 < r-l <= 140 and 0 < t-b <= 12, 'Unmeasured OUT name')
        wire = owner[key]
        lines = before['geometry']['lines'][wire]
        require(len(lines) == 1 and len(before['contacts'][wire]) == 1, 'Port requires one straight leaf')
        edge, = lines
        start = before['terms'][before['contacts'][wire][0]]['point']
        require({tuple(start), (x, y)} == {tuple(edge[:2]),tuple(edge[2:])}
                and start[1] == y and start[0] > x, 'Left-facing port must terminate the left end')
        u, v = target or [x, y]
        start = [int(i) if int(i)==i else i for i in start]
        path = [start, [u, v]]
        if target:
            require(not before['names'][wire] and 0 < x-u <= 200 and abs(y-v) <= 100,
                    'Only extend an unnamed port lead to the left')
            if v != y:
                require(u+10 < x, 'Bent lead needs a clear approach')
                path = [start, [u+10, y], [u+10, v], [u, v]]
        result.append(dict(primitive_id=key, name_id=aid, wire=wire, net=c['Net'], anchor=[u, v],
                           path=path, moved=bool(target), body_side='left', rotation=180,
                           name_center=[round(u-(right-x)-5-(r-l)/2, 4), v], size=[r-l, t-b]))
    return result


def render(page, rows, joins, ports):
    """Re-key only the selected two-axis junctions, retaining both original line IDs."""
    lookup = {r['key']:r for r in rows}
    occupied = {key for kind,key in lookup}
    groups, attrs = defaultdict(list), defaultdict(list)
    for (kind, key), row in lookup.items():
        a = row['properties']
        if kind == 'LINE':
            groups[a['lineGroup']].append(row)
        if kind == 'ATTR':
            attrs[a.get('parentId')].append(row)
    remove = set()
    ticket = max(r['header'].get('ticket', 0) for r in rows)

    def unlocked(row):
        a = row['properties']
        require(not a.get('locked') and not a.get('groupId'), 'Cannot edit a locked or grouped object')

    def route(wire, target, path):
        nonlocal ticket
        unlocked(lookup['WIRE',wire])
        line, = groups[wire]
        unlocked(line)
        for a, b in zip(path, path[1:]):
            props = dict(line['properties'], lineGroup=target, startX=a[0], startY=-a[1], endX=b[0], endY=-b[1])
            if a == path[0]:
                line['properties'] = props
                _replace(line)
            else:
                ticket += 1
                key = fingerprint([page['fingerprint'], 'junction', ticket])[:16]
                require(key not in occupied, 'New line identity collision')
                occupied.add(key)
                extra = dict(header_text=json.dumps(dict(type='LINE', ticket=ticket, id=key), separators=(',',':')),
                             properties=props, key=('LINE',key))
                _replace(extra)
                rows.append(extra)

    for j in joins:
        drop, keep = j['remove'], j['retain']
        for wire in (drop, keep):
            fields = {r['properties']['key']:r['properties'] for r in attrs[wire]}
            require(len(attrs[wire]) == 2 and set(fields) == {'NET','Relevance'}
                    and fields['NET']['value'] == j['net'] and fields['NET']['keyVisible'] is False
                    and fields['NET']['valueVisible'] is (wire == drop)
                    and fields['Relevance']['value'] == '[]'
                    and not fields['Relevance'].get('keyVisible') and not fields['Relevance'].get('valueVisible')
                    and set(lookup['WIRE',wire]['properties']) == {'zIndex'},
                    'Junction has protected metadata or ambiguous labels')
            for row in attrs[wire]:
                unlocked(row)
            a = groups[wire][0]['properties']
            route(wire, keep, [[a['startX'],-a['startY']],j['point'],[a['endX'],-a['endY']]])
        remove.add(('WIRE', drop))
        remove.update(r['key'] for r in attrs[drop])
    for change in ports:
        owner = change['primitive_id']
        body, name = lookup['COMPONENT',owner], lookup['ATTR',change['name_id']]
        for row in [body, *attrs[owner]]:
            unlocked(row)
        u,v = change['anchor']
        if [body['properties']['x'], -body['properties']['y']] != [u,v]:
            wire = change['wire']
            route(wire, wire, change['path'])
        body['properties'].update(x=u, y=-v, rotation=180)
        name['properties'].update(x=change['name_center'][0], y=-v, rotation=0, align='CENTER_MIDDLE')
        _replace(body)
        _replace(name)
    require(not any(r['properties'].get('parentId') in {j['remove'] for j in joins}
                    for r in rows if r['key'] not in remove), 'Dependency on removed wire')
    return _text([r for r in rows if r['key'] not in remove])

def layout_conflicts(page, model, boxes, ports, *, readback=False):
    """Observe all unrelated symbols, labels, pin shafts, lines and framing edges."""
    require(set(layout.measure_ids(page, list(model['native'].values()))) <= boxes.keys(),
            'Incomplete marker layout measurements')
    selected = {c['primitive_id'] for c in ports}
    omit = selected | {c['name_id'] for c in ports}
    barriers = [box(*layout._bounds(b)) for k,b in boxes.items() if k not in omit]
    barriers += [box(*bounds) for r in page.get('rect', []) for bounds in layout._borders(r)]
    for key, values in model['pins'].items():
        if key in selected or not values:
            continue
        body = box(*layout._bounds(boxes[key]))
        for pin in values:
            x,y,angle,size = pin['X'],pin['Y'],pin['Rotation'],pin['PinLength']
            require(angle % 90 == 0 and size >= 0, 'Expected orthogonal pin shafts')
            dx,dy = (0,size) if angle % 180 else (size,0)
            end = min([(x+dx,y+dy),(x-dx,y-dy)], key=lambda pt: body.distance(Point(pt)))
            barriers.append(LineString([(x,y),end]) if size else Point(x,y))
    lines = [(k, LineString([s[:2], s[2:]])) for k, group in model['geometry']['lines'].items() for s in group]
    issues = []
    for c in ports:
        u,v = c['anchor']
        x,y = c['name_center']
        width,height = c['size']
        bounds = [(u-40.5,v-5.5,u-9.5,v+5.5), (x-width/2,y-height/2,x+width/2,y+height/2)]
        if readback:
            actual = [layout._bounds(boxes[k]) for k in (c['primitive_id'],c['name_id'])]
            require(all(abs(a-b) <= .65 for pair,measured in zip(bounds,actual)
                        for a,b in zip(pair,measured)), 'OUT body or name differs from planned bounds')
            bounds = actual
        for rect in bounds:
            area = box(*rect)
            if (any(area.distance(b) < 2-1e-6 for b in barriers)
                    or any(area.distance(line) < 2.5-1e-6 for _,line in lines)):
                issues.append(c['primitive_id'])
            barriers.append(area)
        if len(c['path']) > 2 or c['moved']:
            lead = LineString(c['path'])
            # Ignore its fixed part pin and original short shaft at the right end.
            trimmed = LineString([[c['path'][0][0]-3,c['path'][0][1]],*c['path'][1:]])
            if (any(trimmed.distance(b) < 2-1e-6 for b in barriers)
                    or any(k != c['wire'] and lead.distance(line) < 2.5-1e-6 for k,line in lines)):
                issues.append(c['primitive_id'])
    return sorted(set(issues))


def _pose(before, ports):
    parts, pins = deepcopy(before['native']), deepcopy(before['pins'])
    for c in ports:
        k = c['primitive_id']
        x,y = c['anchor']
        parts[k].update(X=x,Y=y,Rotation=180)
        pin, = pins[k]
        pin.update(X=x,Y=y,Rotation=(pin['Rotation']+180)%360)
    return parts,pins


def _edges(lines):
    return sorted(sorted([line[:2],line[2:]]) for line in lines)


def verify(before, after, joins, ports):
    parts,pins = _pose(before, ports)
    require(component_digest(list(parts.values())) == component_digest(list(after['native'].values())),
            'Native identity or unplanned component pose changed')
    def pin_map(data):
        return plain({k:{v['PrimitiveId']:v for v in values} for k,values in data.items()})
    require(pin_map(pins) == pin_map(after['pins']), 'Pin identity, position, orientation or NC changed')
    names, contacts = dict(before['effective']), deepcopy(before['contacts'])
    lines = deepcopy(before['geometry']['lines'])
    for j in joins:
        drop, keep, point = j['remove'],j['retain'],j['point']
        require(names.pop(drop) == names[keep] == j['net'], 'Different electrical networks')
        contacts[keep] = sorted(contacts[keep]+contacts.pop(drop))
        original = lines[keep]+lines.pop(drop)
        lines[keep] = [half for line in original for half in (line[:2]+point,point+line[2:])]
    for c in ports:
        if c['moved']:
            lines[c['wire']] = [a+b for a,b in zip(c['path'], c['path'][1:])]
    require(not after['geometry']['crossings'] and lines.keys() == after['geometry']['lines'].keys()
            and all(_edges(v) == _edges(after['geometry']['lines'][k]) for k,v in lines.items()),
            'Unreviewed segment or intersection')
    require(contacts == after['contacts'] and names == after['effective']
            and before['attached'] == after['attached'], 'Terminal groups, networks or marker ownership changed')
    for wire, net in names.items():
        if net:
            marker = after['native'].get(after['attached'].get(wire), {})
            require(marker.get('ComponentType') == conv._kind(net) and marker.get('Net') == net
                    and (net != 'GND' or marker['Component']['name'] == 'Ground-GND'),
                    'Need GND flags and matching ports on every other named group')


def projected(before, target, wires, joins, ports):
    parts,pins = _pose(before, ports)
    lines = defaultdict(list)
    for r in target['line']:
        a = r['properties']
        lines[a['lineGroup']].extend([a['startX'],-a['startY'],a['endX'],-a['endY']])
    dropped = {j['remove'] for j in joins}
    updated = [dict(w, Line=lines[w['PrimitiveId']]) for w in wires if w['PrimitiveId'] not in dropped]
    after = conv.model(target, list(parts.values()), pins, updated)
    verify(before, after, joins, ports)
    return after


def build(page, parts, pins, wires, boxes, request):
    validate_request(request)
    before = conv.model(page, parts, pins, wires, review_crossings=True)
    rows = source_records(page['source'])
    attrs = defaultdict(list)
    for r in rows:
        if r['key'][0] == 'ATTR':
            attrs[r['properties'].get('parentId')].append(r)
    joins = _joins(before,request['join_wires'],wire_net_display_violations(page['source']))
    ports = _ports(before,request['left_out'],attrs,boxes)
    target = render(page, rows, joins, ports)
    parsed = parse_source(target, page['document'], 'sch')
    require(not wire_net_display_violations(target), 'Duplicate wire labels remain')
    after = projected(before, parsed, wires, joins, ports)
    blocked = layout_conflicts(parsed, after, boxes, ports)
    summary = dict(junctions=len(joins), labels_removed=len(joins), left_out=len(ports),
                   moved_port_anchors=sum(c['moved'] for c in ports),
                   ordinary_pins=sum(t['component_type']=='part' for t in before['terms'].values()),
                   ground_flags=sum(c['ComponentType']=='netflag' for c in parts),
                   network_ports=sum(c['ComponentType']=='netport' for c in parts),
                   wire_groups=len(after['effective']), original_wire_groups=len(wires))
    if blocked:
        return dict(state='blocked',summary=summary,blocked_ports=blocked)
    return dict(state='planned',repair=request,joins=joins,tasks=ports,summary=summary,
                source=target,target_fingerprint=content_fingerprint(parsed))
