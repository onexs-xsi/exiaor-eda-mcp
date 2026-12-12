"""Deterministic whole-page layout with rigid symbols and identity-retaining wires.

The coordinate solver moves branch vertices jointly with symbols. Its strictly
ordered X/Y maps preserve the orthogonal embedding; pin/envelope equalities keep
every symbol rigid. Island packing is an additional candidate family, not the
connected-circuit solver. No EDA calls, new primitives, rotation or write replay.
"""
from collections import Counter, defaultdict
from copy import deepcopy
import json
import heapq
from bisect import bisect_right
import math

from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .document_source import parse_source, content_fingerprint
from .native_workflows import connectivity_signature
from .schematic_reflow import verify_reflow
from .text_patch import source_records
from . import visual


EPS = 1e-6


class _Union:
    def __init__(self, values=()):
        self.parents = {v: v for v in values}

    def find(self, value):
        self.parents.setdefault(value, value)
        root = value
        while self.parents[root] != root:
            root = self.parents[root]
        while self.parents[value] != value:
            parent = self.parents[value]
            self.parents[value] = root
            value = parent
        return root

    def join(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.parents[max(a, b)] = min(a, b)


def _q(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('Geometry must contain finite numeric drawing coordinates')
    return round(value, 6)


def _points(obj):
    if 'points' in obj:
        return [tuple(map(_q, p)) for p in obj['points']]
    b = obj['bbox']
    return [(_q(b['minX']), _q(b['minY'])), (_q(b['maxX']), _q(b['maxY']))]


def _bounds(objects):
    points = [p for obj in objects for p in _points(obj)]
    if not points:
        return {'minX': 0, 'minY': 0, 'maxX': 0, 'maxY': 0}
    return dict(zip(('minX', 'minY', 'maxX', 'maxY'),
                    (min(p[0] for p in points), min(p[1] for p in points),
                     max(p[0] for p in points), max(p[1] for p in points))))


def _bbox_shape(b):
    return box(b['minX'], b['minY'], b['maxX'], b['maxY'])


def _defect_key(c):
    return tuple(sorted((c['a'], c['b']))), c['type']


def _conflicts(objects):
    """Apply the existing visual contract only to spatially adjacent pairs."""
    if not objects:
        return []
    shapes = [visual.shape(o) for o in objects]
    tree = STRtree(shapes)
    found = {}
    for i, obj in enumerate(objects):
        peers = set(int(j) for j in tree.query(shapes[i].buffer(2 + EPS)) if int(j) > i)
        # Detached port-name findings can lie outside the spatial query radius.
        if obj.get('port_name'):
            peers.update(j for j, other in enumerate(objects) if j > i and other['id'] == obj.get('parent_id'))
        for j in sorted(peers):
            for c in visual.conflicts([obj, objects[j]]):
                found[_defect_key(c)] = c
    for c in visual.marker_name_findings(objects):
        found[_defect_key(c)] = c
    return [found[k] for k in sorted(found)]


def layout_metrics(scene):
    """Comparable physical metrics; collinear LINE splitting adds no bend/length."""
    objects = scene['objects']
    wires = defaultdict(list)
    for obj in objects:
        if obj['kind'] == 'wire':
            wires[obj['id'].split(':')[0]].append(LineString(_points(obj)))
    length = 0.0
    bends = 0
    for lines in wires.values():
        merged = unary_union(lines)
        length += merged.length
        pieces = list(merged.geoms) if hasattr(merged, 'geoms') else [merged]
        vectors = defaultdict(list)
        for line in pieces:
            coordinates = list(line.coords)
            for a, b in zip(coordinates, coordinates[1:]):
                vectors[a].append((_q(b[0]-a[0]), _q(b[1]-a[1])))
                vectors[b].append((_q(a[0]-b[0]), _q(a[1]-b[1])))
        bends += sum(len(v) == 2 and abs(v[0][0]*v[1][1]-v[0][1]*v[1][0]) > EPS for v in vectors.values())
    b = _bounds(objects)
    defects = _conflicts(objects)
    return {'wire_length': round(length, 6), 'bends': bends,
            'drawing_area': round((b['maxX']-b['minX'])*(b['maxY']-b['minY']), 6),
            'bounds': b, 'conflicts': len(defects),
            'conflict_types': dict(Counter(c['type'] for c in defects))}


def _contacts(objects):
    entries = [o for o in objects if o['kind'] in ('wire', 'pin')]
    shapes = [LineString(_points(o)) if o['kind'] == 'wire' else Point(_points(o)[0]) for o in entries]
    tree = STRtree(shapes)
    result = set()
    for i, a in enumerate(entries):
        for index in tree.query(shapes[i].buffer(EPS)):
            j = int(index)
            if j <= i:
                continue
            if shapes[i].distance(shapes[j]) <= EPS:
                result.add(tuple(sorted((a['id'], entries[j]['id']))))
    return result


def _wire_body_contacts(objects):
    bodies = [o for o in objects if o['kind'] == 'body' and o.get('component_type') == 'part']
    result = set()
    if not bodies:
        return result
    interiors = [visual.shape(o).buffer(-.75) for o in bodies]
    tree = STRtree(interiors)
    for wire in (o for o in objects if o['kind'] == 'wire'):
        line = LineString(_points(wire))
        for j in tree.query(line):
            if line.intersection(interiors[int(j)]).length > .1:
                result.add((wire['id'], bodies[int(j)]['id']))
    return result


def _validate(snapshot, scene):
    if snapshot.get('kind') not in ('sch', 'schematic'):
        raise ValueError('A schematic snapshot is required')
    if snapshot.get('warnings') or scene.get('warnings'):
        raise ValueError('Complete parsed and measured geometry is required; warnings are not acceptance')
    if scene.get('fingerprint') != snapshot.get('fingerprint'):
        raise ValueError('Measured scene and source fingerprints differ')
    if not snapshot.get('document', {}).get('project_id') or not snapshot['document'].get('id'):
        raise ValueError('Explicit page and project identity are required')
    if scene.get('document') != snapshot['document']:
        raise ValueError('Measured scene belongs to a different document')
    rows = source_records(snapshot['source'])
    parsed = parse_source(snapshot['source'], snapshot['document'], 'sch')
    if content_fingerprint(parsed) != snapshot['fingerprint']:
        raise ValueError('Snapshot source fingerprint is stale')
    if parsed['records'] != snapshot['records']:
        # Parsed records also have derived attributes; compare core native rows.
        core = lambda rr: [(r['type'], r['id'], r['properties']) for r in rr]
        if core(parsed['records']) != core(snapshot['records']):
            raise ValueError('Snapshot records do not describe its complete source')
    supported = {'DOCHEAD', 'CANVAS', 'COMPONENT', 'ATTR', 'WIRE', 'LINE', 'TEXT', 'RECT'}
    if any(r['key'][0] not in supported for r in rows):
        raise ValueError('Unsupported native record types need a geometry-aware workflow')
    components = {c['PrimitiveId']: c for c in snapshot.get('components_runtime', [])}
    source_components = {r['key'][1] for r in rows if r['key'][0] == 'COMPONENT'}
    if set(components) != source_components or not 1 <= len(components) <= 250:
        raise ValueError('Complete runtime component coverage (1..250 objects) is required')
    moving = {key for key, c in components.items() if c.get('ComponentType') in ('part', 'netflag', 'netport')}
    if any(c.get('ComponentType') not in ('part', 'netflag', 'netport', 'sheet') for c in components.values()):
        raise ValueError('Unknown component type is not a movable layout primitive')
    objects = scene.get('objects', [])
    if not objects or len(objects) > 5000 or len({o['id'] for o in objects}) != len(objects):
        raise ValueError('Complete unique scene objects required (at most 5000)')
    if {o['id'] for o in objects if o['kind'] == 'body'} != moving:
        raise ValueError('Measured body coverage is incomplete')
    for obj in objects:
        _points(obj)
        if obj['kind'] not in ('body', 'text', 'graphic', 'pin', 'wire'):
            raise ValueError('Unmodeled scene object kind')
    ordinary = {key for key in moving if components[key]['ComponentType'] == 'part'}
    devices = {c['PrimitiveId']: c for c in snapshot.get('devices', [])}
    if set(devices) != ordinary:
        raise ValueError('Every ordinary part requires measured semantic pins')
    for key, device in devices.items():
        actual = Counter(_points(o)[0] for o in objects if o['kind'] == 'pin' and o.get('parent_id') == key)
        wanted = Counter((_q(p['X']), _q(p['Y'])) for p in device.get('pins', []))
        if not wanted or actual != wanted:
            raise ValueError('Measured pin coverage is incomplete or inconsistent')
    line_rows = {r['key'][1]: r for r in rows if r['key'][0] == 'LINE'}
    wires = {r['key'][1] for r in rows if r['key'][0] == 'WIRE'}
    line_seen = set()
    for obj in (o for o in objects if o['kind'] == 'wire'):
        key = obj['id'].split(':')[-1]
        if key not in line_rows:
            raise ValueError('Every measured wire segment needs its native LINE identity')
        p = line_rows[key]['properties']
        if p.get('lineGroup') not in wires or not obj['id'].startswith(p['lineGroup']+':'):
            raise ValueError('Measured wire ownership differs from source')
        a, b = (_q(p['startX']), _q(-p['startY'])), (_q(p['endX']), _q(-p['endY']))
        if a == b or a[0] != b[0] and a[1] != b[1] or set(_points(obj)) != {a, b}:
            raise ValueError('Only complete nonzero orthogonal wire geometry is supported')
        line_seen.add(key)
    if line_seen != {k for k, r in line_rows.items() if r['properties'].get('lineGroup') in wires}:
        raise ValueError('Native wire geometry coverage is incomplete')
    connectivity_signature(snapshot.get('project_netlist'))
    return rows, components, moving


def _partition(snapshot, scene, components, moving, gap):
    wire_ids = {r['id'] for r in snapshot['records'] if r['type'] == 'WIRE'}
    union = _Union([*moving, *wire_ids])
    by_id = {o['id']: o for o in scene['objects']}
    owners = defaultdict(set)
    for a, b in _contacts(scene['objects']):
        oa, ob = by_id[a], by_id[b]
        left = oa['id'].split(':')[0] if oa['kind'] == 'wire' else oa['parent_id']
        right = ob['id'].split(':')[0] if ob['kind'] == 'wire' else ob['parent_id']
        union.join(left, right)
        if oa['kind'] != ob['kind']:
            wire, pin = (oa, ob) if oa['kind'] == 'wire' else (ob, oa)
            owners[wire['id'].split(':')[0]].add(pin['parent_id'])
    uid_groups = defaultdict(list)
    for key in moving:
        uid = components[key].get('UniqueId')
        if uid and components[key]['ComponentType'] == 'part':
            uid_groups[uid].append(key)
    for ids in uid_groups.values():
        for key in ids[1:]:
            union.join(ids[0], key)
    groups = defaultdict(list)
    for key in sorted(moving):
        groups[union.find(key)].append(key)
    islands = []
    component_island = {}
    wire_island = {}
    for i, ids in enumerate(sorted(groups.values(), key=lambda ids: ids[0])):
        key = f'island-{i+1:03}'
        islands.append({'id': key, 'component_ids': ids,
                        'wire_ids': sorted(w for w in wire_ids if union.find(w) == union.find(ids[0]))})
        component_island.update({part: key for part in ids})
        wire_island.update({w: key for w in islands[-1]['wire_ids']})
    if wire_ids - wire_island.keys():
        raise ValueError('Wire islands without measured component owners remain fixed; automatic layout refused')
    # Weighted locality: large fanout wire groups do not dominate clustering.
    adjacency = defaultdict(lambda: defaultdict(float))
    for ids in owners.values():
        for a in ids:
            for b in ids - {a}:
                adjacency[a][b] += 1 / max(1, len(ids)-1)
    pin_counts = Counter(o.get('parent_id') for o in scene['objects'] if o['kind'] == 'pin')
    blocks = []
    for island in islands:
        pending = set(island['component_ids'])
        while pending:
            anchor = min(pending, key=lambda k: (-pin_counts[k], -sum(adjacency[k].values()), k))
            group = [anchor]; pending.remove(anchor)
            while pending and len(group) < 8:
                neighbors = [(sum(adjacency[k].get(g, 0) for g in group), k) for k in pending]
                value, key = min(neighbors, key=lambda p: (-p[0], p[1]))
                if value == 0:
                    break
                group.append(key); pending.remove(key)
            blocks.append({'id': f'block-{len(blocks)+1:03}', 'island_id': island['id'],
                           'anchor': anchor, 'component_ids': sorted(group),
                           'basis': 'measured pin degree and inverse-fanout wire adjacency; deterministic bounded clusters'})
    # Unattached prose can move only with a unique nearby circuit envelope.
    ownership={'component_island':component_island,'wire_island':wire_island,'annotation_owners':{}}
    island_objects = {island['id']: [o for o in scene['objects'] if _object_island(o,components,ownership)==island['id']]
                      for island in islands}
    envelopes = {k: _bbox_shape(_bounds(v)) for k, v in island_objects.items()}
    annotations = {}
    for obj in scene['objects']:
        if obj['kind'] != 'text' or obj.get('parent_id'):
            continue
        distances = sorted((visual.shape(obj).distance(envelope), key) for key, envelope in envelopes.items())
        if distances and distances[0][0] <= max(100, 2*gap) and (len(distances) == 1 or distances[1][0] > distances[0][0]+gap):
            annotations[obj['id']] = distances[0][1]
    return {'islands': islands, 'blocks': blocks, 'wire_owners': {k: sorted(v) for k, v in owners.items()},
            'annotation_owners': annotations, 'component_island': component_island, 'wire_island': wire_island,
            'limits': ['Functional clusters are geometric/electrical heuristics, not inferred circuit design intent.',
                       'Named remote nets remain electrical peers; no ports or nets are synthesized.']}


def _owner(obj, components, partition):
    if obj['kind'] == 'wire':
        return 'wire:'+obj['id'].split(':')[0]
    if obj['id'] in components:
        return obj['id']
    parent = obj.get('parent_id')
    if parent in components:
        return parent
    if parent and parent not in components:
        matches = [key for key in components if str(parent).startswith(key+'-')]
        if len(matches) == 1:
            return matches[0]
    return obj['id']


def _object_island(obj, components, partition):
    owner = _owner(obj,components,partition)
    return (partition['component_island'].get(owner)
            or partition['wire_island'].get(owner.removeprefix('wire:'))
            or partition['wire_island'].get(obj.get('parent_id'))
            or partition['annotation_owners'].get(obj['id']))


def _reservation(scene, partition, components, gap):
    result = []
    for block in partition['blocks']:
        ids = set(block['component_ids'])
        items = [o for o in scene['objects'] if _owner(o, components, partition) in ids]
        bounds = _bounds(items)
        reserved = {k: v + (-gap/2 if k.startswith('min') else gap/2) for k, v in bounds.items()}
        anchor = components[block['anchor']]
        sides = defaultdict(list)
        for key in ids - {block['anchor']}:
            dx, dy = components[key]['X']-anchor['X'], components[key]['Y']-anchor['Y']
            side = ('right' if dx >= 0 else 'left') if abs(dx) >= abs(dy) else ('top' if dy >= 0 else 'bottom')
            sides[side].append(key)
        result.append({'block_id': block['id'], 'component_ids': block['component_ids'],
                       'content_bbox': bounds, 'reserved_bbox': reserved,
                       'peripheral_sides': dict(sides), 'clearance': gap/2,
                       'basis': 'measured bodies, pin escapes and visible attributes, plus explicit clearance'})
    return result


def _axis_map(snapshot, scene, rows, components, moving, partition, axis, grid, gap):
    index = 0 if axis == 'x' else 1
    fields = ('minX', 'maxX') if axis == 'x' else ('minY', 'maxY')
    union = _Union()
    rigid = defaultdict(set)
    fixed = set()
    locked = {r['key'][1] for r in rows if r['properties'].get('locked')}
    owner_by_record = {}
    for row in rows:
        key = row['key'][1]; p = row['properties']; parent = p.get('parentId')
        owner = key if key in components else parent
        if owner not in components and parent:
            matches = [c for c in moving if str(parent).startswith(c+'-')]
            if len(matches) == 1:
                owner = matches[0]
        owner_by_record[key] = owner
        if key in locked and owner in components:
            locked.add(owner)
    for obj in scene['objects']:
        values = {_q(p[index]) for p in _points(obj)}
        for value in values:
            union.find(value)
        if obj['kind'] == 'wire':
            if obj['id'].split(':')[0] in locked or obj['id'].split(':')[-1] in locked:
                fixed.update(values)
            continue
        owner = _owner(obj, components, partition)
        rigid[owner].update(values)
        if owner not in moving and not (obj['id'] in partition['annotation_owners']) and not obj.get('parent_id'):
            fixed.update(values)
        if owner in locked or obj.get('locked') or obj['kind'] == 'graphic':
            fixed.update(values)
    # Hidden attributes retain their parent translation in the source compiler,
    # but their stored/default positions are not visible embedding constraints.
    # Sheet metadata can be thousands of units away from the actual drawing.
    measured_ids = {o['id'] for o in scene['objects']}
    for row in rows:
        kind, key = row['key']; p = row['properties']
        if kind not in ('COMPONENT', 'ATTR', 'TEXT'):
            continue
        if kind == 'ATTR' and key not in measured_ids:
            continue
        value = p.get(axis)
        if value is None:
            continue
        value = _q(value if axis == 'x' else -value)
        owner = owner_by_record[key]
        if kind == 'COMPONENT' and key not in moving:
            continue
        if owner in components and owner not in moving:
            continue
        group = owner if owner in components else key
        rigid[group].add(value); union.find(value)
        if owner in locked or key in locked or kind == 'TEXT' and key not in partition['annotation_owners']:
            fixed.add(value)
    for values in rigid.values():
        ordered = sorted(values)
        for value in ordered[1:]:
            union.join(ordered[0], value)
    groups = defaultdict(list)
    ordered = sorted(union.parents)
    for value in ordered:
        groups[union.find(value)].append(value)
    if not ordered:
        return {}
    origin = ordered[0]
    distances = {key: origin-min(values) for key, values in groups.items()}
    fixed_groups = {union.find(v) for v in fixed}
    for key in fixed_groups:
        distances[key] = 0
    edges = []
    for a, b in zip(ordered, ordered[1:]):
        # Strict order preserves the orthogonal embedding; never widen old tiny slots.
        edges.append((union.find(a), union.find(b), min(grid, b-a)-(b-a)))
    # Measured device/attribute envelopes reserve caller-visible peripheral gaps.
    envelopes = {}
    for key in moving:
        items = [o for o in scene['objects'] if _owner(o, components, partition) == key]
        envelopes[key] = _bounds(items)
    keys = sorted(envelopes)
    perpendicular = ('minY', 'maxY') if axis == 'x' else ('minX', 'maxX')
    for i, left in enumerate(keys):
        for right in keys[i+1:]:
            a, b = envelopes[left], envelopes[right]
            if min(a[perpendicular[1]], b[perpendicular[1]]) < max(a[perpendicular[0]], b[perpendicular[0]])-EPS:
                continue
            if b[fields[1]] <= a[fields[0]]:
                a, b = b, a
            if a[fields[1]] <= b[fields[0]]:
                clearance = b[fields[0]]-a[fields[1]]
                edges.append((union.find(_q(a[fields[1]])), union.find(_q(b[fields[0]])), min(gap, clearance)-clearance))
    # Longest-path difference constraints with equality classes, fixed obstacles
    # and an explicit content origin. No sequential device decisions are made.
    for _ in range(len(groups)+1):
        changed = False
        for a, b, distance in edges:
            wanted = distances[a]+distance
            if distances[b] < wanted-EPS:
                if b in fixed_groups:
                    raise ValueError('Fixed-object constraints make coordinate compaction infeasible')
                distances[b] = wanted; changed = True
        if not changed:
            break
    else:
        raise ValueError('Rigid-envelope constraints contain a positive cycle')
    return {value: distances[union.find(value)] for value in ordered}


def _translate_scene(scene, moves, record_moves, line_points):
    objects = deepcopy(scene['objects'])
    for obj in objects:
        if obj['kind'] == 'wire':
            obj['points'] = line_points[obj['id'].split(':')[-1]]
            continue
        delta = moves.get(obj['id']) or moves.get(obj.get('parent_id')) or record_moves.get(obj['id'])
        if not delta:
            continue
        dx, dy = delta
        if 'bbox' in obj:
            for k in ('minX', 'maxX'): obj['bbox'][k] += dx
            for k in ('minY', 'maxY'): obj['bbox'][k] += dy
        if 'points' in obj:
            obj['points'] = [[x+dx, y+dy] for x, y in obj['points']]
        if 'x' in obj: obj['x'] += dx
        if 'y' in obj: obj['y'] += dy
    return {**scene, 'objects': objects}


def _compile(snapshot, scene, rows, components, moving, partition, *, maps=None, island_moves=None, island_maps=None):
    if sum(value is not None for value in (maps, island_moves, island_maps)) > 1:
        raise ValueError('Coordinate maps and island translations are mutually exclusive')
    moves = {}; component_deltas = {}; record_moves = {}; lines = {}; changed = []; output = []
    maps = maps or ({}, {})
    def displacement(x, y, island=None):
        scoped = island_maps.get(island, ({}, {})) if island_maps is not None else maps
        return [scoped[0].get(_q(x), 0), scoped[1].get(_q(y), 0)]
    for key in sorted(moving):
        c = components[key]
        island = partition['component_island'][key]
        delta = island_moves.get(island, [0, 0]) if island_moves is not None else displacement(c['X'], c['Y'], island)
        component_deltas[key] = delta
        if any(abs(d) > EPS for d in delta):
            moves[key] = delta
    for row in rows:
        kind, key = row['key']; old = row['properties']; p = deepcopy(old)
        owner = p.get('parentId')
        parent_owner=owner
        if kind=='ATTR' and owner and owner not in components:
            matches=[k for k in components if str(owner).startswith(k+'-')]
            if len(matches)==1:parent_owner=matches[0]
        delta = component_deltas.get(key) if kind == 'COMPONENT' else None
        if kind == 'ATTR' and parent_owner in components:
            # A stationary parent's hidden/default positions are still rigidly
            # owned. They must not fall through to another coordinate's delta.
            delta = component_deltas.get(parent_owner, [0, 0])
        if kind in ('ATTR', 'TEXT') and delta is None:
            island = partition['wire_island'].get(owner) or partition['annotation_owners'].get(key)
            if island_moves is not None:
                delta = island_moves.get(island) if island else None
            elif isinstance(p.get('x'), (int, float)) and isinstance(p.get('y'), (int, float)):
                delta = displacement(p['x'], -p['y'], island)
        if delta:
            dx, dy = delta
            if isinstance(p.get('x'), (int, float)): p['x'] += dx
            if isinstance(p.get('y'), (int, float)): p['y'] -= dy
            record_moves[key] = delta
        if kind == 'LINE':
            if p.get('lineGroup') not in partition['wire_island']:
                # Standalone graphics are fixed obstacles and retain every field.
                pass
            else:
                points = []
                for xfield, yfield in (('startX', 'startY'), ('endX', 'endY')):
                    x, y = p[xfield], -p[yfield]
                    island = partition['wire_island'][p['lineGroup']]
                    dx, dy = island_moves.get(island, [0, 0]) if island_moves is not None else displacement(x, y, island)
                    p[xfield] = x+dx; p[yfield] = -(y+dy)
                    points.append([x+dx, y+dy])
                lines[key] = points
        if old != p:
            if old.get('locked'):
                raise ValueError('A locked native record would move')
            changed.append({'type': kind, 'id': key, 'fields': sorted(k for k in old.keys() | p.keys() if old.get(k) != p.get(k))})
            output.append(row['header_text']+'||'+json.dumps(p, ensure_ascii=False, separators=(',', ':')))
        else:
            output.append(row['raw'])
    source = '|\n'.join(output)+'|\n'
    projected = _translate_scene(scene, moves, record_moves, lines)
    return {'workflow': 'schematic-auto-layout', 'document': snapshot['document'],
            'fingerprint': snapshot['fingerprint'], 'target_fingerprint': content_fingerprint(parse_source(source, snapshot['document'], 'sch')),
            'source': source, 'before': snapshot, 'moves': moves, 'changes': changed,
            'connectivity': connectivity_signature(snapshot['project_netlist']),
            'verification': {'primitive_ids_preserved': True, 'component_rigidity_preserved': True,
                             'electrical_contact_graph_preserved': True, 'netlist_requires_live_readback': True},
            'preview': projected}


def _record_island(row, components, partition):
    kind, key = row['key']; p = row['properties']
    if kind == 'COMPONENT':
        return partition['component_island'].get(key)
    if kind == 'LINE':
        return partition['wire_island'].get(p.get('lineGroup'))
    if kind == 'WIRE':
        return partition['wire_island'].get(key)
    if kind == 'ATTR':
        parent = p.get('parentId')
        if parent not in components and parent:
            matches = [c for c in components if str(parent).startswith(c+'-')]
            if len(matches) == 1:
                parent = matches[0]
        return partition['component_island'].get(parent) or partition['wire_island'].get(parent)
    return partition['annotation_owners'].get(key)


def _compact_internal(snapshot, scene, rows, components, moving, partition, grid, gap, budget, check, rank):
    """Solve each electrical embedding independently, then enforce page gates.

    Equal numeric coordinates in disconnected islands are not equality
    constraints. No cross-island safety rule is removed: each combined proposal
    is checked against the original full-page contacts and measured defects.
    """
    objects = defaultdict(list); records = defaultdict(list)
    for obj in scene['objects']:
        objects[_object_island(obj, components, partition)].append(obj)
    for row in rows:
        records[_record_island(row, components, partition)].append(row)
    local = {}; refusals = []
    for island in partition['islands']:
        key = island['id']; ids = set(island['component_ids'])
        measured = {**scene, 'objects': objects[key]}
        axes = []
        for axis in ('x', 'y'):
            try:
                axes.append(_axis_map(snapshot, measured, records[key], components, ids,
                                      partition, axis, grid, gap))
            except ValueError as error:
                refusals.append({'island': key, 'axis': axis, 'reason': str(error)})
                axes.append({})
        if any(abs(v) > EPS for values in axes for v in values.values()):
            local[key] = tuple(axes)
    selected = {}; used = 0; accepted = []; rejected = 0; trials = []
    best = _compile(snapshot, scene, rows, components, moving, partition, island_maps=selected)
    best_score = rank(layout_metrics(scene))

    def attempt(proposal):
        nonlocal best, best_score, selected, used, rejected
        if used >= budget:
            return
        used += 1
        trial = {'islands': sorted(proposal), 'state': 'no_improvement'}
        trials.append(trial)
        try:
            plan = _compile(snapshot, scene, rows, components, moving, partition, island_maps=proposal)
            metrics = layout_metrics(plan['preview'])
            score = rank(metrics)
            trial['score'] = round(score, 9)
            if score >= best_score-1e-9:
                return
            check(plan['preview'], metrics)
        except (KeyError, ValueError) as error:
            rejected += 1
            trial.update(state='rejected', reason=str(error))
            return
        best, best_score, selected = plan, score, proposal
        trial['state'] = 'accepted'
        accepted.append({'islands': sorted(proposal), 'score': round(score, 9)})

    if local:
        attempt(local)
    for key, axes in local.items():
        # A bad combined embedding must not discard independent useful islands.
        # Axis alternatives also let an island retain its occupied row/column.
        for values in (axes, (axes[0], {}), ({}, axes[1]), None):
            if used >= budget:
                break
            proposal = dict(selected)
            if values is None:
                proposal.pop(key, None)
            else:
                proposal[key] = values
            if proposal != selected:
                attempt(proposal)
    best['search_evaluations'] = used
    best['internal_compaction'] = {'scoped_islands': sorted(local), 'selected_islands': sorted(selected),
                                   'accepted': accepted, 'rejected': rejected, 'axis_refusals': refusals,
                                   'trials': trials}
    return best


def _island_pack(scene, rows, components, moving, partition, gap, columns):
    envelopes = {}
    locked = {r['key'][1] for r in rows if r['properties'].get('locked')}
    fixed = []
    for island in partition['islands']:
        key = island['id']; ids = set(island['component_ids']); wires = set(island['wire_ids'])
        items = [o for o in scene['objects'] if _object_island(o,components,partition) == key]
        envelopes[key] = _bounds(items)
        if ids & locked or wires & locked:
            fixed.append(key)
    occupied = [_bbox_shape(envelopes[k]).buffer(gap/2) for k in fixed]
    # Unassigned prose/graphics are fixed collision obstacles, even when the
    # electrical islands themselves are fully movable.
    for obj in scene['objects']:
        island = _object_island(obj,components,partition)
        if not island:
            occupied.append(visual.shape(obj).buffer(gap/2))
    content = _bounds(scene['objects']); left = content['minX']; top = content['maxY']
    x = left; y = top; height = 0; col = 0; deltas = {k: [0, 0] for k in fixed}
    for key in sorted(envelopes, key=lambda k: (-(envelopes[k]['maxY']-envelopes[k]['minY']), k)):
        if key in fixed: continue
        b = envelopes[key]; width = b['maxX']-b['minX']; span = b['maxY']-b['minY']
        if col >= columns:
            x = left; y -= height+gap; height = 0; col = 0
        for _ in range(len(occupied)+1):
            candidate = box(x, y-span, x+width, y).buffer(gap/2)
            hits = [o for o in occupied if candidate.intersection(o).area > EPS]
            if not hits: break
            x = max(o.bounds[2] for o in hits)+gap/2
        else:
            raise ValueError('No nonoverlapping island placement was found')
        deltas[key] = [x-b['minX'], y-b['maxY']]
        occupied.append(candidate); x += width+gap; height = max(height, span); col += 1
    return deltas


def _compact_islands(scene, rows, components, moving, partition, gap, budget):
    """Retain the useful existing embedding and fill measured free space.

    Whole bounding rectangles can overlap legally in a populated schematic.
    Test translated native shapes against the actual other primitives rather
    than repacking every island into an empty rectangular shelf. Page area is
    primary; center distance breaks equal-area ties so multiple edge islands can
    move before the extremal drawing bound changes. All final hard gates remain.
    """
    groups = defaultdict(list);fixed=[]
    for obj in scene['objects']:
        key = _object_island(obj,components,partition)
        (groups[key] if key else fixed).append(deepcopy(obj))
    locked=set()
    for row in rows:
        if not row['properties'].get('locked'):continue
        kind,key=row['key'];owner=row['properties'].get('parentId')
        island=(partition['component_island'].get(key) or partition['wire_island'].get(key)
                or partition['component_island'].get(owner) or partition['wire_island'].get(owner)
                or partition['wire_island'].get(row['properties'].get('lineGroup')))
        if owner and not island:
            matches=[c for c in components if str(owner).startswith(c+'-')]
            if len(matches)==1:island=partition['component_island'].get(matches[0])
        if island:locked.add(island)
    bounds={key:_bounds(items) for key,items in groups.items()}
    original=_bounds(scene['objects']);cx=(original['minX']+original['maxX'])/2;cy=(original['minY']+original['maxY'])/2
    deltas={key:[0,0] for key in groups};used=0
    defects={_defect_key(c) for c in _conflicts(scene['objects'])}
    body_contacts=_wire_body_contacts(scene['objects'])

    def translate(obj,dx,dy):
        obj=deepcopy(obj)
        if 'bbox' in obj:
            for field in ('minX','maxX'):obj['bbox'][field]+=dx
            for field in ('minY','maxY'):obj['bbox'][field]+=dy
        if 'points' in obj:obj['points']=[[x+dx,y+dy] for x,y in obj['points']]
        if 'x' in obj:obj['x']+=dx
        if 'y' in obj:obj['y']+=dy
        return obj

    fixed_bounds=[_bounds([o]) for o in fixed]
    def rank(b,extent):
        x0=min(b['minX'],extent['minX']);x1=max(b['maxX'],extent['maxX'])
        y0=min(b['minY'],extent['minY']);y1=max(b['maxY'],extent['maxY'])
        distance=abs((b['minX']+b['maxX'])/2-cx)+abs((b['minY']+b['maxY'])/2-cy)
        return round((x1-x0)*(y1-y0),6),round(distance,6)

    ordered=sorted(groups,key=lambda k:((bounds[k]['maxX']-bounds[k]['minX'])*(bounds[k]['maxY']-bounds[k]['minY']),k))
    quota=max(1,budget//max(1,len(ordered)))
    for key in ordered:
        if key in locked or used>=budget:continue
        b=bounds[key];width=b['maxX']-b['minX'];height=b['maxY']-b['minY']
        others=[*fixed,*[o for k,items in groups.items() if k!=key for o in items]]
        obstacles=[visual.shape(o) for o in others];tree=STRtree(obstacles)
        # Edges of native bodies/text/wires expose real interlocking vacancies;
        # island envelopes alone hide those already occupied rectangular holes.
        boxes=[_bounds([o]) for o in others]
        xs={b['minX'],cx-width/2};ys={b['minY'],cy-height/2}
        for other in boxes:
            xs.update((other['maxX']+gap,other['minX']-gap-width))
            ys.update((other['maxY']+gap,other['minY']-gap-height))
        outside=[v for k,v in bounds.items() if k!=key]+fixed_bounds
        extent={field:(min if field.startswith('min') else max)(v[field] for v in outside)
                for field in ('minX','maxX','minY','maxY')} if outside else b
        positions=[];old_rank=rank(b,extent)
        def sample(values,center):
            ordered=sorted(values)
            if len(ordered)<=96:return ordered
            # A center-only shortlist repeatedly tries the same dense cluster
            # and misses open space near the page edges. Keep broad coverage.
            return sorted(set(heapq.nsmallest(32,ordered,key=lambda v:(abs(v-center),v))) |
                          {ordered[i*(len(ordered)-1)//63] for i in range(64)})
        xs=sample(xs,cx-width/2);ys=sample(ys,cy-height/2)
        for x in xs:
            if x<original['minX']-EPS or x+width>original['maxX']+EPS:continue
            intervals=sorted((o['minY']-height-2,o['maxY']+2) for o in boxes
                             if x<o['maxX']+2 and x+width>o['minX']-2)
            blocked=[]
            for lo,hi in intervals:
                if blocked and lo<=blocked[-1][1]:blocked[-1][1]=max(blocked[-1][1],hi)
                else:blocked.append([lo,hi])
            starts=[lo for lo,hi in blocked]
            for y in ys:
                if y<original['minY']-EPS or y+height>original['maxY']+EPS:continue
                index=bisect_right(starts,y)-1
                if index>=0 and blocked[index][0]+EPS<y<blocked[index][1]-EPS:continue
                candidate={'minX':x,'maxX':x+width,'minY':y,'maxY':y+height}
                score=rank(candidate,extent)
                if score<old_rank:positions.append((score,abs(x-b['minX'])+abs(y-b['minY']),x,y))
        checked=0
        for _,_,x,y in heapq.nsmallest(quota,positions):
            if used>=budget or checked>=quota:break
            used+=1;checked+=1;dx=x-b['minX'];dy=y-b['minY'];valid=True
            projected=[translate(o,dx,dy) for o in groups[key]]
            for obj in projected:
                shape=visual.shape(obj)
                for j in tree.query(shape.buffer(2+EPS)):
                    other=others[int(j)]
                    if any(_defect_key(c) not in defects for c in visual.conflicts([obj,other])):
                        valid=False;break
                    if obj['kind'] in ('wire','pin') and other['kind'] in ('wire','pin'):
                        left=LineString(_points(obj)) if obj['kind']=='wire' else Point(_points(obj)[0])
                        right=LineString(_points(other)) if other['kind']=='wire' else Point(_points(other)[0])
                        if left.distance(right)<=EPS:valid=False;break
                    wire,body=(obj,other) if obj['kind']=='wire' else (other,obj)
                    if wire['kind']=='wire' and body['kind']=='body' and body.get('component_type')=='part':
                        if ((wire['id'],body['id']) not in body_contacts and
                                LineString(_points(wire)).intersection(visual.shape(body).buffer(-.75)).length>.1):
                            valid=False;break
                if not valid:break
            if valid:
                groups[key]=projected;bounds[key]={'minX':x,'maxX':x+width,'minY':y,'maxY':y+height}
                deltas[key]=[dx,dy]
                break
    return deltas,used


def _options(value):
    value = value or {}
    if not isinstance(value, dict) or set(value)-{'gap', 'grid', 'candidate_limit', 'evaluation_budget', 'region'}:
        raise ValueError('Unknown auto-layout options')
    result = {'gap': 30, 'grid': 5, 'candidate_limit': 8, 'evaluation_budget': 500, **value}
    for field in ('gap', 'grid'):
        number = _q(result[field])
        if not (0 <= number <= 200 if field == 'gap' else 1 <= number <= 100):
            raise ValueError('gap must be 0..200 and grid must be 1..100')
    for field, maximum in (('candidate_limit', 12), ('evaluation_budget', 10000)):
        if type(result[field]) != int or not 1 <= result[field] <= maximum:
            raise ValueError('Invalid bounded candidate/evaluation budget')
    region = result.get('region')
    if region is not None and (not visual.valid_box(region) or region['minX'] >= region['maxX'] or region['minY'] >= region['maxY']):
        raise ValueError('Explicit region must be a nonempty drawing-unit box')
    return result


def auto_layout_plan(snapshot, scene, options=None):
    """Plan general layout from measured source, without caller blocks/coordinates.

    `plan` is applicable only for `state=planned`. Candidates list all hard-gate
    refusals and metric vectors; baseline/no-improvement is never claimed as gain.
    Store the complete result as an artifact, not inline in a tool response.
    """
    options = _options(options)
    coverage = {'complete': False, 'components': 0, 'scene_objects': len(scene.get('objects', []))}
    result = {'state': 'unsupported', 'plan': None, 'coverage': coverage,
              'candidates': [], 'selected_candidate': None, 'reasons': []}
    try:
        rows, components, moving = _validate(snapshot, scene)
        partition = _partition(snapshot, scene, components, moving, options['gap'])
    except (KeyError, TypeError, ValueError) as error:
        result['reasons'] = [str(error)]
        return result
    coverage.update(complete=True, components=len(moving), ordinary_parts=len(snapshot['devices']),
                    native_records=len(rows), wire_segments=sum(o['kind'] == 'wire' for o in scene['objects']))
    baseline = layout_metrics(scene)
    baseline_defects = {_defect_key(c) for c in _conflicts(scene['objects'])}
    baseline_contacts = _contacts(scene['objects'])
    baseline_body_contacts = _wire_body_contacts(scene['objects'])
    result.update(partition=partition, reservation=_reservation(scene, partition, components, options['gap']),
                  before=baseline, after=baseline, document=snapshot['document'], fingerprint=snapshot['fingerprint'],
                  region=options.get('region'), region_source='explicit' if options.get('region') else 'content_bounds',
                  objective={'wire_length': .6, 'drawing_area': .35, 'bends': .05},
                  limits=['Bounded orthogonal embedding-preserving global solve; no rotation or arbitrary topology changes.',
                          'All native primitive IDs and non-geometric fields are retained.',
                          'Native image, saved/reopened source and manufacturing netlist still require live acceptance.'])
    candidates = result['candidates']; plans = {}; evaluations = 0
    def rank(metrics):
        return sum(weight*metrics[field]/max(1, baseline[field]) for field, weight in result['objective'].items())
    def check(preview, metrics):
        if options.get('region') and not _bbox_shape(options['region']).buffer(EPS).covers(_bbox_shape(metrics['bounds'])):
            raise ValueError('Candidate does not fit the explicit layout region')
        if _contacts(preview['objects']) != baseline_contacts:
            raise ValueError('Candidate changes the electrical wire/pin contact graph')
        if _wire_body_contacts(preview['objects']) - baseline_body_contacts:
            raise ValueError('Candidate introduces a wire through a component body')
        defects = {_defect_key(c) for c in _conflicts(preview['objects'])}
        if defects - baseline_defects:
            raise ValueError('Candidate introduces new measured visual defects')
    def assess(key, family, build):
        nonlocal evaluations
        if len(candidates) >= options['candidate_limit'] or evaluations >= options['evaluation_budget']:
            return
        evaluations += 1
        candidate = {'id': key, 'family': family, 'state': 'rejected', 'reasons': []}
        candidates.append(candidate)
        try:
            plan = build(); evaluations+=plan.get('search_evaluations',0)
            preview = plan['preview']; metrics = layout_metrics(preview)
            candidate.update(metrics=metrics, moved_components=len(plan['moves']), changed_records=len(plan['changes']))
            check(preview, metrics)
            score = rank(metrics)
            candidate.update(state='feasible', score=round(score, 9),
                             gains={field: round(baseline[field]-metrics[field], 6) for field in result['objective']})
            plans[key] = plan
        except (KeyError, ValueError) as error:
            candidate['reasons'].append(str(error))
    assess('baseline', 'baseline', lambda: _compile(snapshot, scene, rows, components, moving, partition))
    maps = {}
    for axes in (('x', 'y'), ('x',), ('y',)):
        def build(axes=axes):
            for axis in axes:
                if axis not in maps:
                    maps[axis] = _axis_map(snapshot, scene, rows, components, moving, partition, axis, options['grid'], options['gap'])
            return _compile(snapshot, scene, rows, components, moving, partition,
                            maps=(maps.get('x', {}) if 'x' in axes else {}, maps.get('y', {}) if 'y' in axes else {}))
        assess('compact-'+''.join(axes), 'coordinate_compaction', build)
    assess('internal-xy', 'island_coordinate_compaction', lambda: _compact_internal(
        snapshot, scene, rows, components, moving, partition, options['grid'], options['gap'],
        min(100, max(0, (options['evaluation_budget']-evaluations-4)//2)), check, rank))
    # Vary whole-island arrangement instead of requiring a manually named region.
    n = len(partition['islands'])
    def compact():
        deltas,used=_compact_islands(scene,rows,components,moving,partition,options['gap'],max(0,options['evaluation_budget']-evaluations-3))
        plan=_compile(snapshot,scene,rows,components,moving,partition,island_moves=deltas)
        plan['search_evaluations']=used
        return plan
    assess('compact-islands','island_compaction',compact)
    for columns in dict.fromkeys((max(1, math.ceil(math.sqrt(n))), 1, max(1, math.ceil(n/2)), n)):
        assess(f'pack-{columns}', 'island_pack', lambda columns=columns: _compile(
            snapshot, scene, rows, components, moving, partition,
            island_moves=_island_pack(scene, rows, components, moving, partition, options['gap'], columns)))
    feasible = [c for c in candidates if c['state'] == 'feasible']
    result['evaluations'] = evaluations
    if not feasible:
        result.update(state='infeasible', reasons=['All bounded candidates failed geometry, identity or region gates'])
        return result
    chosen = min(feasible, key=lambda c: (c['score'], c['id'] != 'baseline', c['id']))
    # The same metric ratio is the baseline score even when one baseline measure is zero.
    baseline_score = sum(weight*(1 if baseline[field] else 0) for field, weight in result['objective'].items())
    if chosen['id'] == 'baseline' or chosen['score'] >= baseline_score-1e-6:
        result.update(state='no_improvement', reasons=['No feasible candidate improves the baseline objective'])
    else:
        plan = plans[chosen['id']]
        plan.update(candidate_id=chosen['id'], metrics_before=baseline, metrics_after=chosen['metrics'])
        result.update(state='planned', plan=plan, after=chosen['metrics'], selected_candidate=chosen['id'])
    return result


def verify_auto_layout(plan, after):
    """Complete persisted-source, primitive identity, pin and project-net verifier."""
    if plan.get('workflow') != 'schematic-auto-layout':
        raise ValueError('Not an automatic schematic layout plan')
    return verify_reflow(plan, after)
