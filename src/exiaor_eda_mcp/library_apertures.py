"""Explicit SMD manufacturing openings in footprint coordinates (millimetres).

Connected groups authorize only a copper-clearance exception for their members.
They do not change pad numbers, electrical mappings, nets or native pad identity.
"""
from itertools import combinations
import math

from shapely.geometry import Polygon
from shapely.ops import unary_union


_COVERAGE_TOLERANCE = 1e-6  # mm, for polygon/copper arithmetic roundoff only
_NATIVE_TOLERANCE = .0002  # native mil, matching other footprint verification
_LAYERS = {'solder_mask': {'top': 5, 'bottom': 6}, 'paste': {'top': 7, 'bottom': 8}}
_SUPPRESSION = {'solder_mask': 'suppress_mask', 'paste': 'suppress_paste'}


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _pad_index(pads):
    result = {}
    for pad in pads:
        number = pad.get('number')
        if not isinstance(number, str) or not number or number in result:
            raise ValueError('Manufacturing apertures require unique normalized pad numbers')
        result[number] = pad
    return result


def _members(values, pads, label, minimum=1):
    if not isinstance(values, list) or not minimum <= len(values) <= len(pads):
        raise ValueError(f'{label} requires {minimum} or more existing pad numbers')
    result = []
    for value in values:
        if not isinstance(value, str) or value.strip() not in pads:
            raise ValueError(f'{label} references an unknown pad number')
        number = value.strip()
        if number in result:
            raise ValueError(f'{label} contains duplicate pad numbers')
        result.append(number)
    _side([pads[number] for number in result], label)
    return result


def _side(pads, label):
    if any(pad.get('kind') != 'smd' for pad in pads):
        raise ValueError(f'{label} supports only SMD pads')
    sides = {pad.get('side', 'top') for pad in pads}
    if len(sides) != 1 or not sides <= {'top', 'bottom'}:
        raise ValueError(f'{label} requires pads on the same side')
    return next(iter(sides))


def _polygon_points(values, label):
    if not isinstance(values, list) or not 3 <= len(values) <= 257:
        raise ValueError(f'{label} polygon requires 3..256 vertices')
    points = []
    for point in values:
        if not isinstance(point, (list, tuple)) or len(point) != 2 or not all(_finite(v) for v in point):
            raise ValueError(f'{label} polygon points must be finite coordinate pairs')
        points.append([float(point[0]), float(point[1])])
    if points[-1] == points[0]:
        points.pop()
    if not 3 <= len(points) <= 256 or len({tuple(point) for point in points}) != len(points):
        raise ValueError(f'{label} polygon requires 3..256 unique vertices')
    polygon = Polygon(points)
    if not polygon.is_valid or not polygon.exterior.is_simple or not math.isfinite(polygon.area) or polygon.area <= 0:
        raise ValueError(f'{label} polygon must be simple and have nonzero area')
    return [*points, points[0].copy()], polygon


def suppressed_expansions(pad):
    """Return native expansion keys in mm that suppress requested automatic masks.

    The caller merges these values with ordinary explicit mask expansions, then
    converts millimetres to native units. A user override of the same key is an
    error instead of being silently replaced.
    """
    for flag in _SUPPRESSION.values():
        if flag in pad and not isinstance(pad[flag], bool):
            raise ValueError(f'{flag} must be boolean')
    requested = [kind for kind, flag in _SUPPRESSION.items() if pad.get(flag, False)]
    if not requested:
        return {}
    side = _side([pad], 'Automatic aperture suppression')
    sizes = [pad.get('width'), pad.get('height')]
    if not all(_finite(size) and size > 0 for size in sizes):
        raise ValueError('Automatic aperture suppression requires finite positive pad dimensions')
    expansion = pad.get('mask_expansion', {})
    if not isinstance(expansion, dict):
        raise ValueError('pad.mask_expansion must be a mapping')
    result = {}
    for kind in requested:
        key = side + ('SolderMask' if kind == 'solder_mask' else 'PasteMask')
        if key in expansion:
            raise ValueError(f'Automatic aperture suppression conflicts with pad.mask_expansion.{key}')
        result[key] = -float(max(sizes))
    return result


def native_expansions(pad):
    """Compile custom SMD openings to a complete, finite native object (mm).

    Current native create reads only topPasteMask, even for bottom SMD pads;
    source/export/getters store the resulting value in both paste fields.
    It also divides both solder values without checking for absent keys. That
    produces NaN/null, which can become zero on reopening. Require both active
    openings and explicitly encode zero on the inactive SMD solder face (the
    native API ignores that face for SMD). Do not infer an active opening or
    apply this encoding to through-hole pads. No object retains native rules.
    """
    result = {**pad.get('mask_expansion', {}), **suppressed_expansions(pad)}
    if not result:
        return result
    side = _side([pad], 'Custom native manufacturing expansion')
    solder_key, paste_key = side+'SolderMask', side+'PasteMask'
    if paste_key not in result:
        raise ValueError('Native mask overrides require an explicit paste expansion or paste suppression; solder-only create behavior is unverified')
    if solder_key not in result:
        raise ValueError('Native mask overrides require an explicit solder mask expansion or mask suppression; paste-only create behavior is unverified')
    if set(result)-{solder_key,paste_key}:
        raise ValueError('Native manufacturing recipe contains an inactive-side expansion')
    if not all(_finite(value) for value in result.values()):
        raise ValueError('Native manufacturing expansion values must be finite numbers')
    return {'topSolderMask':result[solder_key] if side=='top' else 0.,
            'bottomSolderMask':result[solder_key] if side=='bottom' else 0.,
            'topPasteMask':result[paste_key], 'bottomPasteMask':result[paste_key]}


def export_expansions(pad):
    """Expected EFOO 1.8 manufacturing fields in mm, separate from editor state.

    The native library converter's encodePcbPad mirrors the active SMD solder
    expansion to both serialized fields, including zero/negative values. Its
    all-inherited branch retains nulls. Keep native create/readback's explicit
    inactive zero unchanged; never normalize inspected export data itself.
    """
    result = native_expansions(pad)
    if result:
        solder = result[pad.get('side', 'top')+'SolderMask']
        result['topSolderMask'] = result['bottomSolderMask'] = solder
    return result


def normalize_manufacturing(fp, pads):
    """Validate requested groups/openings against normalized pads without mutation.

    Return only the manufacturing fields present in ``fp``, ready to merge into
    a normalized footprint. Input order is retained for resumable native draws.
    """
    from .library_spec import pad_shape

    for pad in pads:
        suppressed_expansions(pad)
    # Number-addressed custom openings cannot select one physical contact of
    # a repeated number. Default per-pad native rules remain unambiguous.
    if len({p['number'] for p in pads}) != len(pads):
        if fp.get('apertures') or fp.get('connected_pad_groups') or any(p.get('suppress_mask') or p.get('suppress_paste') for p in pads):
            raise ValueError('Repeated pad numbers support per-pad native masks, not number-addressed apertures/groups')
        return {}
    by_number = _pad_index(pads)
    shapes = {}

    def copper(number):
        if number not in shapes:
            shapes[number] = pad_shape(by_number[number])
        return shapes[number]

    result = {}
    if 'connected_pad_groups' in fp:
        groups = fp['connected_pad_groups']
        if not isinstance(groups, list) or len(groups) > len(pads)//2:
            raise ValueError('Connected pad groups must be a list of disjoint groups')
        normalized, used = [], set()
        for group in groups:
            numbers = _members(group, by_number, 'Connected pad group', minimum=2)
            if used.intersection(numbers):
                raise ValueError('Connected pad groups must be disjoint')
            remaining, reached = set(numbers[1:]), {numbers[0]}
            while remaining:
                adjacent = {n for n in remaining if any(copper(n).distance(copper(r)) <= 1e-10 for r in reached)}
                if not adjacent:
                    raise ValueError('Connected pad group copper is not connected')
                reached.update(adjacent)
                remaining.difference_update(adjacent)
            used.update(numbers)
            normalized.append(numbers)
        result['connected_pad_groups'] = normalized

    apertures = fp.get('apertures', [])
    if not isinstance(apertures, list) or len(apertures) > 128:
        raise ValueError('At most 128 manufacturing apertures are supported')
    normalized, polygons = [], []
    assigned = {kind: set() for kind in _SUPPRESSION}
    custom_masks = {}
    for aperture in apertures:
        if not isinstance(aperture, dict) or set(aperture) != {'kind', 'pads', 'points'}:
            raise ValueError('Manufacturing aperture requires exactly kind, pads and points')
        kind = aperture['kind']
        if not isinstance(kind, str) or kind not in _LAYERS:
            raise ValueError('Manufacturing aperture kind must be solder_mask or paste')
        numbers = _members(aperture['pads'], by_number, 'Manufacturing aperture')
        if any(by_number[n].get(_SUPPRESSION[kind]) is not True for n in numbers):
            raise ValueError(f'Assigned pads must suppress their automatic {kind} aperture')
        points, polygon = _polygon_points(aperture['points'], 'Manufacturing aperture')
        copper_union = unary_union([copper(n) for n in numbers])
        if not copper_union.buffer(_COVERAGE_TOLERANCE).covers(polygon):
            raise ValueError('Manufacturing aperture extends beyond its assigned copper')
        if any(polygon.intersection(copper(n)).area <= 0 for n in numbers):
            raise ValueError('Manufacturing aperture must overlap every assigned pad with positive area')
        assigned[kind].update(numbers)
        normalized.append({'kind': kind, 'pads': numbers, 'points': points})
        polygons.append(polygon)
        if kind == 'solder_mask':
            for number in numbers:
                custom_masks.setdefault(number, []).append(polygon)

    for pad in pads:
        for kind, flag in _SUPPRESSION.items():
            if pad.get(flag) and pad['number'] not in assigned[kind]:
                raise ValueError(f'Pad {pad["number"]} suppresses {kind} but has no assigned aperture')

    for aperture, polygon in zip(normalized, polygons):
        if aperture['kind'] != 'paste':
            continue
        openings = []
        for number in aperture['pads']:
            if number in custom_masks:
                openings.extend(custom_masks[number])
                continue
            pad = by_number[number]
            key = pad.get('side', 'top') + 'SolderMask'
            expansion = pad.get('mask_expansion', {}).get(key)
            if not _finite(expansion):
                raise ValueError('Explicit paste requires an assigned custom solder mask or explicit solder mask expansion; inherited opening is unknown')
            openings.append(copper(number).buffer(expansion, quad_segs=64))
        if not unary_union(openings).buffer(_COVERAGE_TOLERANCE).covers(polygon):
            raise ValueError('Paste aperture extends beyond its assigned solder mask opening')
    if 'apertures' in fp:
        result['apertures'] = normalized
    return result


def connected_pairs(fp):
    """Pairs permitted to share copper; this never authorizes net equivalence."""
    return {frozenset(pair) for group in fp.get('connected_pad_groups', []) for pair in combinations(group, 2)}


def planned_apertures(fp):
    """Return stable native FILL requests from an already normalized footprint."""
    from .library_spec import MIL

    if not fp.get('apertures'):return []
    by_number = _pad_index(fp.get('pads', []))
    result = []
    for aperture in fp.get('apertures', []):
        side = _side([by_number[n] for n in aperture['pads']], 'Manufacturing aperture')
        # Installed MathPolygon forwards source coordinates unchanged; the
        # host builds pad centres and POLY/FILL points in the same native frame.
        points = [[x*MIL, y*MIL] for x, y in aperture['points']]
        path = [*points[0], 'L', *(value for point in points[1:] for value in point)]
        result.append({'kind': 'FILL', 'layer': _LAYERS[aperture['kind']][side], 'width': 1.,
                       'paths': [path], 'fill_mode': 0, 'pad_numbers': aperture['pads'].copy()})
    return result


def _native_polygon(paths):
    if not isinstance(paths, list) or len(paths) != 1 or not isinstance(paths[0], list):
        raise ValueError('Native aperture requires one polygon path')
    path = paths[0]
    if len(path) < 9 or len(path) > 1028 or not all(_finite(v) for v in path[:2]):
        raise ValueError('Native aperture polygon path differs')
    points, offset = [path[:2]], 2
    while offset < len(path):
        if path[offset] != 'L':
            raise ValueError('Native aperture polygon requires line segments')
        offset += 1
        start = offset
        while offset < len(path) and not isinstance(path[offset], str):
            offset += 1
        values = path[start:offset]
        if not values or len(values) % 2 or not all(_finite(v) for v in values):
            raise ValueError('Native aperture polygon has invalid line coordinates')
        points.extend([values[i], values[i+1]] for i in range(0, len(values), 2))
    return _polygon_points(points, 'Native aperture')[1]


def _same_polygon(observed, expected):
    # GEOS normalization sorts the first vertex exactly, so harmless roundoff
    # can pick a different start on a vertical edge. Try equivalent cyclic
    # starts in both directions before applying the geometric tolerance.
    points = list(observed.exterior.coords)[:-1]
    wanted = list(expected.exterior.coords)[:-1]
    if len(points) != len(wanted):
        return False
    for direction in (points, points[::-1]):
        for offset, point in enumerate(direction):
            if math.dist(point, wanted[0]) <= _NATIVE_TOLERANCE:
                candidate = Polygon(direction[offset:] + direction[:offset])
                if candidate.equals_exact(expected, tolerance=_NATIVE_TOLERANCE):
                    return True
    return False


def verify_apertures(fp, actual, prefix=False, exported=False):
    """Fail closed on extra, missing or changed native manufacturing geometry."""
    expected = planned_apertures(fp)
    if not isinstance(actual, list) or len(actual) > len(expected) or (not prefix and len(actual) != len(expected)):
        raise ValueError('Native aperture count differs')
    for observed, wanted in zip(actual, expected):
        if not isinstance(observed, dict) or observed.get('kind') != 'FILL' or observed.get('layer') != wanted['layer']:
            raise ValueError('Native aperture kind/layer differs')
        if isinstance(observed.get('fill_mode'), bool) or observed.get('fill_mode') != 0:
            raise ValueError('Native aperture fill mode differs')
        # The normal editor's Yd/N9e constructor fixes Fill Region stroke
        # metadata at .02 internal units (.2 mil), regardless of the create
        # request. Legacy encodeRegionFill also emits .2 mil. This is host
        # stroke metadata; the aperture dimensions remain in its polygon.
        # Keep planned request widths and accepted dispatch identities intact.
        width = .2
        if not _finite(observed.get('width')) or abs(observed['width']-width) > _NATIVE_TOLERANCE:
            raise ValueError('Native aperture boundary width differs')
        observed_polygon = _native_polygon(observed.get('paths'))
        expected_polygon = _native_polygon(wanted['paths'])
        if not _same_polygon(observed_polygon, expected_polygon):
            raise ValueError('Native aperture polygon differs')
    return len(actual)
