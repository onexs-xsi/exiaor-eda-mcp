"""Bounded marker layout in native 10 mil coordinates. No editor operations."""
from collections import Counter
import unicodedata

from .visual import valid_box


def measure_ids(page, parts):
    ids = [p['PrimitiveId'] for p in parts if p['ComponentType'] != 'sheet']
    ids += [row['id'] for row in page.get('text', [])]
    for r in page.get('attr', []):
        a = r['properties']
        if a['key'] != 'NET' and (a.get('valueVisible') or a.get('keyVisible')):
            ids.append(r['id'])
    if len(ids) > 1500:
        raise ValueError('Marker conversion exceeds the visual inventory limit')
    return ids


def _area(x, y, xx, yy, pad=0):
    return min(x, xx)-pad, min(y, yy)-pad, max(x, xx)+pad, max(y, yy)+pad


def _hits(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _bounds(value):
    if not valid_box(value):
        raise ValueError('Missing native component or label bounds')
    return value['minX'], value['minY'], value['maxX'], value['maxY']


def _borders(rect):
    a = rect['properties']
    x, y, u, v = _area(a['dotX1'], -a['dotY1'], a['dotX2'], -a['dotY2'])
    if a.get('fillColor'):
        return [(x, y, u, v)]
    return [(x, y, u, y), (x, v, u, v), (x, y, x, v), (u, y, u, v)]


def _size(name):
    if name == 'GND':
        return 21, 11
    width = sum(11 if unicodedata.east_asian_width(c) in ('W', 'F') or c in 'MW@%' else 7.4 for c in name)
    return 48 + width, 7


def _envelope(anchor, direction, size):
    x, y = anchor
    dx, dy = direction
    length, half = size
    # Include the pin, except the small area touching its own wire.
    return _area(x + dx*2 - abs(dy)*half, y + dy*2 - abs(dx)*half,
                 x + dx*length + abs(dy)*half, y + dy*length + abs(dx)*half, 1)


def _anchors(lines, occupied, preferred):
    ends = Counter(tuple(xy) for line in lines for xy in (line[:2], line[2:]))
    free = sorted(pt for pt, degree in ends.items() if degree == 1 and pt not in occupied)
    points = list(free) + sorted(ends.keys() - occupied - set(free))
    for x, y, u, v in sorted(lines):
        distance = abs(u-x) + abs(v-y)
        if distance > 10000 or x != u and y != v:
            raise ValueError('Need bounded orthogonal wires')
        if distance:
            for delta in sorted(range(5, int(distance), 5), key=lambda n: abs(n - distance / 2)):
                xy = (x + (u-x)*delta/distance, y + (v-y)*delta/distance)
                if xy not in occupied and xy not in ends:
                    points.append(xy)
    if preferred:
        points.insert(0, tuple(preferred))
    return list(dict.fromkeys(points)), len(free)


def _directions(name):
    if name == 'GND':
        return [(0, -1), (1, 0), (-1, 0), (0, 1)]
    return [(-1, 0), (1, 0), (0, -1), (0, 1)]


def _rotation(name, direction):
    base = {(1, 0): 0, (0, 1): 90, (-1, 0): 180, (0, -1): 270}
    return (base[direction] + (90 if name == 'GND' else 180)) % 360


def arrange(page, geometry, terms, boxes, pins, tasks):
    removed = {r['replace'] for r in tasks if r['replace']}
    exclude = removed | {r['id'] for r in page['attr'] if r['properties'].get('parentId') in removed}
    obstacles = [_bounds(b) for k, b in boxes.items() if k not in exclude]
    obstacles.extend(side for rect in page.get('rect', []) for side in _borders(rect))
    occupied = {tuple(t['point']) for t in terms.values() if t['component_id'] not in removed}
    obstacles.extend(_area(*pt, *pt, 1) for pt in occupied)
    for owner, group in pins.items():
        if owner in removed:
            continue
        for pin in group:
            length, angle = pin['PinLength'], pin['Rotation']
            if length < 0 or angle % 90:
                raise ValueError('Need orthogonal measured pin shafts')
            x, y = pin['X'], pin['Y']
            left, low, right, high = _bounds(boxes[owner])
            dx, dy = (length, 0) if angle % 180 == 0 else (0, length)
            def distance(sign):
                a, b = x+sign*dx, y+sign*dy
                return max(0, left-a, a-right) + max(0, low-b, b-high)
            sign = min((-1, 1), key=distance)
            obstacles.append(_area(x, y, x+sign*dx, y+sign*dy, 1))
    traces = [(key, _area(*line)) for key, lines in geometry['lines'].items() for line in lines]
    obstacles.extend(a for _, a in traces)
    if len(traces) > 3000:
        raise ValueError('Marker conversion exceeds the wire geometry limit')

    def options(task):
        key, name = task['wire'], task['net']
        points, count = _anchors(geometry['lines'][key], occupied, task['preferred'])
        if len(points) > 2000:
            raise ValueError('Too many attachment candidates on one wire')
        task['free_ends'] = count
        size = _size(name)
        choices = []
        for i, pt in enumerate(points):
            if pt in occupied or any(k != key and _hits(_area(*pt, *pt, 1), a) for k, a in traces):
                continue
            for rank, direction in enumerate(_directions(name)):
                rect = _envelope(pt, direction, size)
                if any(_hits(rect, b) for b in obstacles):
                    continue
                score = (0 if i < max(1, count) else 8) + rank + i / 10000
                choices.append((score, pt, direction, rect))
        return sorted(choices)

    sets = {t['wire']: options(t) for t in tasks}
    placed, rejected = [], []
    for task in sorted(tasks, key=lambda t: (len(sets[t['wire']]), t['wire'])):
        for _, point, direction, rect in sets[task['wire']]:
            if any(_hits(rect, b) for b in placed):
                continue
            placed.append(rect)
            task.update(anchor=list(point), rotation=_rotation(task['net'], direction),
                        direction=list(direction), envelope=list(rect))
            break
        else:
            rejected.append(task['wire'])
    return rejected
