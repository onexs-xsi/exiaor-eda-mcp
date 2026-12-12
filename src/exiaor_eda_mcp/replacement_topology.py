"""Sketch contacts and short terminal edits without generating a manufacturing netlist."""
from collections import defaultdict
import math

from shapely.geometry import LineString, Point
from shapely.strtree import STRtree


EPS = 1e-6
MAX_PIN_SHIFT = 20
MAX_TAIL_LENGTH = 100
LINE_COORDINATES = ('startX', 'startY', 'endX', 'endY')


def point(x, y):
    if any(type(value) not in (int, float) or not math.isfinite(value) for value in (x, y)):
        raise ValueError('Replacement requires finite terminal and wire coordinates')
    return round(x, 6), round(y, 6)


def _segment(start, end):
    return Point(start) if start == end else LineString([start, end])


def source_wires(snapshot):
    groups = {r['id'] for r in snapshot['records'] if r['type'] == 'WIRE'}
    wires = {}
    for row in snapshot['records']:
        props = row['properties']
        if row['type'] != 'LINE' or props.get('lineGroup') not in groups:
            continue
        start = point(props['startX'], -props['startY'])
        end = point(props['endX'], -props['endY'])
        if row['id'] in wires:
            raise ValueError('Replacement requires distinct native wire segment identities')
        wires[row['id']] = (props['lineGroup'], start, end)
    if {group for group, _, _ in wires.values()} != groups:
        raise ValueError('Replacement could not measure every source wire group')
    return wires


def contact_signature(wires, terminals):
    """Compare terminal membership of source wires and direct pin contacts."""
    edges = list(wires.values())
    tree = STRtree([_segment(start, end) for _, start, end in edges])
    coincident = defaultdict(list)
    associations = []
    for identity, (position, no_connect) in sorted(terminals.items()):
        groups = {edges[i][0] for i in tree.query(Point(position), predicate='dwithin', distance=EPS)}
        coincident[position].append(identity)
        associations.append((identity, sorted(groups), no_connect))
    joined_pins = sorted(tuple(identities) for identities in coincident.values() if len(identities) > 1)
    return associations, joined_pins


def plan_terminal_lines(wires, terminals, replacements):
    """Change only the unique exposed end of a short, straight native line."""
    planned = dict(wires)
    terminal_after = dict(terminals)
    point_groups = {group for group, start, end in wires.values() if start == end}
    owned = set()
    prepared = []
    for identity, end in sorted(replacements.items()):
        start, no_connect = terminals[identity]
        if start == end:
            continue
        if math.dist(start, end) > MAX_PIN_SHIFT:
            raise ValueError('Replacement pin shift exceeds the supported short-tail range')
        if no_connect or any(position == start for key, (position, _) in terminals.items() if key != identity):
            raise ValueError('Replacement cannot move a No-Connect or shared terminal anchor')
        terminal_after[identity] = (end, no_connect)
        hits = [(key, group, a, b) for key, (group, a, b) in wires.items()
                if _segment(a, b).distance(Point(start)) <= EPS]
        if not hits:
            continue
        if len(hits) != 1 or start not in hits[0][2:]:
            raise ValueError('Replacement can only reconnect one explicit line end per moved pin')
        key, group, a, b = hits[0]
        if group in point_groups:
            raise ValueError('Replacement cannot rebuild a wire group containing a zero-length record')
        fixed = b if a == start else a
        axis = 0 if fixed[1] == start[1] else 1
        if (key in owned or fixed[1-axis] != start[1-axis] or end[1-axis] != fixed[1-axis]
                or (end[axis] - fixed[axis]) * (start[axis] - fixed[axis]) <= 0
                or max(math.dist(fixed, start), math.dist(fixed, end)) > MAX_TAIL_LENGTH):
            raise ValueError('Replacement must retain the fixed end and direction of one short orthogonal line')
        sweep = LineString([start, end])
        if (any(sweep.distance(Point(position)) <= EPS for other, (position, _) in terminals.items() if other != identity)
                or any(sweep.distance(_segment(other_a, other_b)) <= EPS
                       for other, (_, other_a, other_b) in wires.items() if other != key)):
            raise ValueError('Replacement terminal sweep touches another wire, pin or junction')
        owned.add(key)
        planned[key] = (group, end, fixed) if a == start else (group, fixed, end)
        prepared.append({'line_id': key, 'wire_id': group, 'end': 'start' if a == start else 'end',
                         'before': list(start), 'after': list(end), 'fixed': list(fixed)})
    if contact_signature(wires, terminals) != contact_signature(planned, terminal_after):
        raise ValueError('Replacement would change native page terminal contacts')
    return prepared
