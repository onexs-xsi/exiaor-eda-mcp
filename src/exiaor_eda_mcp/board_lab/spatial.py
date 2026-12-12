"""Physical copper, drills and connectivity derived exclusively from Board IR."""
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
from math import acos, ceil, cos, dist, pi, radians, sin, sqrt

from shapely import STRtree, make_valid
from shapely.affinity import rotate, scale, translate
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from .geometry import arc_parameters
from .ir import Feature

CURVE_ERROR_MM = 0.00025
CONTACT_MM = 0.0005
LOCAL_ROUTING = 'local routing'
COPPER_KINDS = frozenset({'track', 'pad', 'via', 'fill', 'poured', 'artwork'})


def _arc_steps(radius, sweep):
    step = 2 * acos(max(0, 1 - CURVE_ERROR_MM / radius))
    return max(2, ceil(abs(sweep) / step)) if step else 2048


def _mid(a, b):
    return (a[0] + b[0]) / 2, (a[1] + b[1]) / 2


def _cubic(start, a, b, end, depth=0):
    # The difference between control-polygon and chord lengths also catches
    # a collinear curve that goes past its endpoint and folds back.
    extra = dist(start, a) + dist(a, b) + dist(b, end) - dist(start, end)
    chord = LineString((start, end))
    if depth >= 14 or (extra <= CURVE_ERROR_MM and
                       max(chord.distance(Point(a)), chord.distance(Point(b))) <= CURVE_ERROR_MM):
        yield end
        return
    m1, m2, m3 = _mid(start, a), _mid(a, b), _mid(b, end)
    n1, n2 = _mid(m1, m2), _mid(m2, m3)
    center = _mid(n1, n2)
    yield from _cubic(start, m1, n1, center, depth + 1)
    yield from _cubic(center, n2, m3, end, depth + 1)


def path_points(path):
    start = path.start
    values = [start]
    for segment in path.segments:
        if len(segment) == 3:
            end = segment[:2]
            (x, y), radius, angle = arc_parameters(start, end, segment[2])
            angle, sweep = radians(angle), radians(segment[2])
            steps = _arc_steps(radius, sweep)
            values.extend((x + radius * cos(angle + sweep * i / steps),
                           y + radius * sin(angle + sweep * i / steps)) for i in range(1, steps))
            values.append(end)
        elif len(segment) == 6:
            end = segment[-2:]
            values.extend(_cubic(start, segment[:2], segment[2:4], end))
        else:
            end = segment
            values.append(end)
        start = end
    if path.closed and values[-1] != values[0]:
        values.append(values[0])
    return values


def _polygons(value):
    """Yield independent pieces of copper, including islands of a single pour."""
    if value.is_empty:
        return
    if value.geom_type == 'Polygon':
        yield value
    else:
        for part in getattr(value, 'geoms', ()):
            yield from _polygons(part)


def _faces(paths):
    result = Polygon()
    for path in paths:
        ring = path_points(path)
        if path.closed and len(ring) >= 4:
            face = unary_union(list(_polygons(make_valid(Polygon(ring)))))
            result = result.symmetric_difference(face)
    return result


@lru_cache(maxsize=4096)
def area(shape, *, face=False):
    """Return the filled region or swept stroke, honoring odd-even holes."""
    if oval := shape.oval:
        w, h = oval.width_mm / 2, oval.height_mm / 2
        radius = min(w, h) if oval.kind == 'slot' else max(w, h)
        steps = max(8, _arc_steps(radius, pi / 2))
        if oval.kind == 'slot' and w != h:
            half = abs(w - h)
            ends = ((-half, 0), (half, 0)) if w > h else ((0, -half), (0, half))
            result = LineString(ends).buffer(radius, quad_segs=steps)
        else:
            result = scale(Point(0, 0).buffer(1, quad_segs=steps), w, h, origin=(0, 0))
        return translate(rotate(result, oval.rotation_deg, origin=(0, 0)), *oval.center)
    if shape.filled or face:
        return _faces(shape.contours)
    if shape.width_mm <= 0:
        return Polygon()
    radius = shape.width_mm / 2
    steps = max(8, _arc_steps(radius, pi / 2))
    strokes = [LineString(points).buffer(radius, quad_segs=steps)
               for path in shape.contours if len(points := path_points(path)) >= 2]
    return unary_union(strokes)


def centerlines(feature):
    return (LineString(points) for shape in feature.geometry for path in shape.contours
            if len(points := path_points(path)) >= 2)


def anchors(feature):
    if feature.anchor_mm:
        return (feature.anchor_mm,)
    return tuple(p for shape in feature.geometry for path in shape.contours if path.segments
                 for p in (path.start, path.segments[-1][-2:] if len(path.segments[-1]) == 6 else
                           path.segments[-1][:2]))


@dataclass(frozen=True, slots=True)
class Copper:
    feature: Feature
    layer: str
    shape: Polygon


class BoardGeometry:
    """Index the actual board face, layer-local copper, and independent drills."""

    def __init__(self, board):
        self.board = board
        self.features = {f.id: f for f in board.features}
        self.layers = tuple(layer.id for layer in board.layers if layer.copper_index is not None)
        self.outline = _faces(path for f in board.features if f.kind == 'outline' and not f.slot_region
                              for shape in f.geometry for path in shape.contours)
        self.copper = []
        self.by_layer = defaultdict(list)
        self.copper_by_feature = defaultdict(list)
        self.regions = {}
        self.holes = {}
        self.slots = {}
        self.unavailable_pour_ids = frozenset(pour.boundary_id for pour in board.copper_pours
                                              if not pour.filled_ids and not pour.rebuilt)
        self.unresolved = []
        cutouts = []
        bores = [(area(f.hole), set(f.layers)) for f in board.features
                 if f.kind == 'via' and f.provenance == LOCAL_ROUTING and f.hole is not None]
        bore_tree = STRtree([shape for shape, _ in bores]) if bores else None
        for feature in board.features:
            outline_cutout = feature.kind == 'outline' and feature.slot_region
            if not outline_cutout and feature.kind not in COPPER_KINDS | {'npth', 'component', 'keepout', 'protected', 'text', 'pour'}:
                continue
            copper_layers = tuple(layer for layer in feature.layers if layer in self.layers)
            hole = area(feature.hole) if feature.hole else Polygon()
            shape = unary_union([area(g, face=outline_cutout or feature.kind in {'component', 'keepout', 'protected', 'pour'})
                                 for g in feature.geometry])
            if feature.kind == 'npth':
                hole = shape
            if not hole.is_empty:
                self.holes[feature.id] = hole
            if not shape.is_empty:
                self.regions[feature.id] = shape
                if feature.slot_region:
                    self.slots[feature.id] = shape
                if outline_cutout:
                    cutouts.append(shape)
            if feature.kind not in COPPER_KINDS or not copper_layers:
                continue
            copper_shape = shape.difference(hole)
            if copper_shape.is_empty:
                self.unresolved.append(feature.id)
                continue
            nearby_bores = bore_tree.query(copper_shape, predicate='intersects') if bore_tree is not None else ()
            for layer in copper_layers:
                drills = [bores[i][0] for i in nearby_bores if layer in bores[i][1]]
                actual = copper_shape.difference(unary_union(drills)) if drills else copper_shape
                for piece in _polygons(actual):
                    index = len(self.copper)
                    self.copper.append(Copper(feature, layer, piece))
                    self.by_layer[layer].append(index)
                    self.copper_by_feature[feature.id].append(index)
        if cutouts:
            self.outline = self.outline.difference(unary_union(cutouts))
        self.trees = {layer: STRtree([self.copper[i].shape for i in indices]) for layer, indices in self.by_layer.items()}

    def nearby(self, layer, geometry, distance=0):
        tree = self.trees.get(layer)
        if tree is None:
            return ()
        indices = self.by_layer[layer]
        return (indices[int(i)] for i in tree.query(geometry, predicate='dwithin', distance=distance))

    def require_editable_copper(self):
        if self.outline.is_empty or self.unresolved:
            raise ValueError('候选缺少板框或铜皮几何')
        known = {pour.boundary_id for pour in self.board.copper_pours if pour.rebuilt or not pour.filled_ids}
        located = {w.feature_id for w in self.board.coverage_warnings if w.code == 'pour_fill_unavailable'
                   and w.feature_id in known and w.feature_id in self.regions}
        for category, row in self.board.coverage_audit.items():
            if category not in ('rules', 'connectivity') and row.get('missing', 0) > (
                len(located) if category == 'copper' else 0
            ):
                raise ValueError('源镜像有未定位的图元，无法安全修改铜皮')


class Components:
    def __init__(self, count):
        self.parents = list(range(count))

    def root(self, index):
        parents = self.parents
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def join(self, a, b):
        first, second = self.root(a), self.root(b)
        if first == second:
            return False
        self.parents[max(first, second)] = min(first, second)
        return True


@dataclass(frozen=True, slots=True)
class Island:
    pads: tuple[str, ...]
    copper_indices: tuple[int, ...]


def connectivity(spatial, nets=None):
    """Join touching copper on the same layer, and plated drill spans."""
    wanted = set(nets) if nets is not None else {net.name for net in spatial.board.nets}
    links = Components(len(spatial.copper))
    for i, copper in enumerate(spatial.copper):
        f = copper.feature
        if f.net not in wanted:
            continue
        for j in spatial.nearby(copper.layer, copper.shape, CONTACT_MM):
            if j > i and f.net == spatial.copper[j].feature.net:
                links.join(i, j)
    # Pad overrides may split a plated pad into layer-local geometries. The
    # canonical plated span and drill both need to match across overrides.
    spans = defaultdict(list)
    plated_spans = spatial.board.plated_spans
    for uid, hole in spatial.holes.items():
        f = spatial.features[uid]
        if f.plated is not True or f.net not in wanted:
            continue
        for index in spatial.copper_by_feature[uid]:
            if spatial.copper[index].shape.distance(hole) <= CONTACT_MM:
                spans[(f.net, plated_spans.get(uid, uid), hole.wkb)].append(index)
    for span in spans.values():
        for index in span[1:]:
            links.join(span[0], index)
    pads = defaultdict(set)
    members = defaultdict(list)
    for i, copper in enumerate(spatial.copper):
        f = copper.feature
        if f.net in wanted:
            root = links.root(i)
            members[root].append(i)
            if f.kind == 'pad':
                pads[(f.net, root)].add(f.id)
    groups = {name: [] for name in wanted}
    for (net, root), ids in sorted(pads.items()):
        groups[net].append(Island(tuple(sorted(ids)), tuple(members[root])))
    for net in spatial.board.nets:
        if net.name not in wanted:
            continue
        present = {uid for group in groups[net.name] for uid in group.pads}
        groups[net.name].extend(Island((uid,), ()) for uid in sorted(set(net.pad_ids) - present))
    return groups


def airwires(spatial, groups):
    """Deterministic minimum spanning trees between pad-bearing islands."""
    result = []
    for net, islands in sorted(groups.items()):
        points = [tuple((uid, point) for uid in island.pads
                        if (feature := spatial.features.get(uid)) and (point := feature.anchor_mm))
                  for island in islands]
        candidates = []
        for a, b in combinations(range(len(points)), 2):
            if points[a] and points[b]:
                first, second = min(((p, q) for p in points[a] for q in points[b]),
                                    key=lambda pair: (dist(pair[0][1], pair[1][1]), pair))
                candidates.append((dist(first[1], second[1]), a, b, first, second))
        tree = Components(len(points))
        for length, a, b, first, second in sorted(candidates):
            if tree.join(a, b):
                result.append({'net': net, 'pad_ids': (first[0], second[0]),
                               'start_mm': first[1], 'end_mm': second[1], 'length_mm': length})
    return result
