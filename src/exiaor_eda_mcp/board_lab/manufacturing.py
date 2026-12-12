"""Geometry checks against a published rigid multilayer fabrication profile."""
from collections import Counter, defaultdict
from dataclasses import asdict

from shapely import STRtree

PROFILE = 'jlcpcb_multilayer_1oz'
SOURCE = 'https://jlcpcb.com/capabilities/pcb-capabilities'
TITLE = '嘉立创多层硬板 · 1 oz · 铣边'
_PRECISION = .0005
TRACE_MM = .09
PAD_TO_TRACE_MM = .10
SMT_PAD_GAP_MM = .15
ROUTED_EDGE_MM = .20
VIA_DRILL_MM = .15
VIA_LAND_MM = .25
VIA_RING_MM = .05
PTH_RING_MM = .15
VIA_HOLE_GAP_MM = .20
PAD_HOLE_GAP_MM = .45
VIA_HOLE_TO_COPPER_MM = .20
PTH_HOLE_TO_INNER_MM = .30
PTH_HOLE_TO_TRACE_MM = .28
NPTH_HOLE_TO_TRACE_MM = .20
NPTH_DRILL_MM = .50
NPTH_SLOT_MM = 1.0

_SCOPE = (
    '线宽与异网铜距', '铣边和槽区铜距', '孔径与孔距', '过孔和镀通焊盘环宽', '钻孔到异网铜皮',
)
_UNVERIFIED = (
    '成品阻焊、丝印、层间对位和板厂 CAM 验收',
    '阻抗、端到端等长、回流及电流容量需按电路和生产叠层另行核验',
)


def _smt(feature):
    return feature.kind == 'pad' and feature.hole is None and len(feature.layers) == 1


def profile_enabled(profile):
    if profile is not None and profile != PROFILE:
        raise ValueError('未知的制板工艺')
    return profile is not None


def via_size_allowed(diameter, drill):
    return (drill >= VIA_DRILL_MM and diameter >= VIA_LAND_MM and
            diameter - drill >= 2 * VIA_RING_MM - 1e-9)


def hole_to_copper_mm(drilled, inner, copper_kind):
    """Return the published clearance for this drill and copper combination."""
    if drilled.kind == 'via' and (inner or copper_kind == 'track'):
        return VIA_HOLE_TO_COPPER_MM
    if drilled.kind == 'pad' and drilled.plated is True:
        if inner:
            return PTH_HOLE_TO_INNER_MM
        if copper_kind == 'track':
            return PTH_HOLE_TO_TRACE_MM
    if drilled.kind == 'npth' and copper_kind == 'track':
        return NPTH_HOLE_TO_TRACE_MM
    return None


def _copper_findings(spatial):
    from .drc import _finding, _position

    reported = set()
    for index, copper in enumerate(spatial.copper):
        feature, layer, shape = copper.feature, copper.layer, copper.shape
        if not spatial.outline.is_empty:
            edge_gap = shape.distance(spatial.outline.boundary) if spatial.outline.covers(shape) else 0.
            if edge_gap + _PRECISION < ROUTED_EDGE_MM:
                yield _finding('fab_routed_edge', 'error', (feature,), layer,
                               _position(shape, spatial.outline.boundary), edge_gap, ROUTED_EDGE_MM)
        if feature.kind == 'track' and (feature.id, layer) not in reported:
            reported.add((feature.id, layer))
            for width in sorted({g.width_mm for g in feature.geometry}):
                if width + _PRECISION < TRACE_MM:
                    yield _finding('fab_track_width', 'error', (feature,), layer, _position(shape), width, TRACE_MM)
        for peer_index in spatial.nearby(layer, shape, SMT_PAD_GAP_MM):
            if peer_index <= index:
                continue
            peer = spatial.copper[peer_index]
            other = peer.feature
            if feature.id == other.id or feature.net and feature.net == other.net:
                continue
            kinds = {feature.kind, other.kind}
            if _smt(feature) and _smt(other):
                minimum = SMT_PAD_GAP_MM
            elif kinds == {'pad', 'track'}:
                minimum = PAD_TO_TRACE_MM
            else:
                minimum = TRACE_MM
            measured = shape.distance(peer.shape)
            if measured + _PRECISION < minimum:
                yield _finding('fab_copper_clearance', 'error', (feature, other), layer,
                               _position(shape, peer.shape), measured, minimum)


def _hole_findings(spatial):
    from .drc import _finding, _position

    drill_items = tuple(spatial.holes.items())
    hole_tree = STRtree([shape for _, shape in drill_items])
    native_ids = spatial.board.source.object_ids
    inner_layers = frozenset(spatial.layers[1:-1])
    lands_by_layer = defaultdict(list)
    for feature in spatial.features.values():
        if _smt(feature) and feature.id in spatial.regions:
            lands_by_layer[feature.layers[0]].append(feature)
    land_trees = {layer: STRtree([spatial.regions[f.id] for f in features])
                  for layer, features in lands_by_layer.items()}
    for index, (uid, hole) in enumerate(drill_items):
        feature = spatial.features[uid]
        profile = feature.hole.oval if feature.hole else None
        land = spatial.regions.get(uid)
        if feature.kind == 'via' and profile is not None and land is not None:
            drill = min(profile.width_mm, profile.height_mm)
            if drill + _PRECISION < VIA_DRILL_MM:
                yield _finding('fab_via_drill', 'error', (feature,), at=_position(hole),
                               measured=drill, required=VIA_DRILL_MM)
            if len(feature.geometry) == 1 and (oval := feature.geometry[0].oval) is not None:
                diameter = min(oval.width_mm, oval.height_mm)
                if diameter + _PRECISION < VIA_LAND_MM:
                    yield _finding('fab_via_diameter', 'error', (feature,), at=_position(hole),
                                   measured=diameter, required=VIA_LAND_MM)
        if feature.plated is True and land is not None:
            minimum = VIA_RING_MM if feature.kind == 'via' else PTH_RING_MM
            ring = hole.distance(land.boundary) if land.covers(hole) else 0.
            if ring + _PRECISION < minimum:
                yield _finding('fab_annular_ring', 'error', (feature,), at=_position(hole),
                               measured=ring, required=minimum)
        if feature.kind == 'npth' and len(feature.geometry) == 1 and (oval := feature.geometry[0].oval):
            limit = NPTH_SLOT_MM if oval.kind == 'slot' else NPTH_DRILL_MM
            width = min(oval.width_mm, oval.height_mm)
            if width + _PRECISION < limit:
                yield _finding('fab_npth_width', 'error', (feature,), at=_position(hole), measured=width, required=limit)
        for near in hole_tree.query(hole, predicate='dwithin', distance=PAD_HOLE_GAP_MM):
            if near <= index:
                continue
            other_id, other_hole = drill_items[near]
            other = spatial.features[other_id]
            if native_ids.get(uid, uid) == native_ids.get(other_id, other_id) or feature.kind != other.kind:
                continue
            if feature.kind not in ('via', 'pad'):
                continue
            minimum = VIA_HOLE_GAP_MM if feature.kind == 'via' else PAD_HOLE_GAP_MM
            measured = hole.distance(other_hole)
            if measured + _PRECISION < minimum:
                yield _finding('fab_hole_pitch', 'error', (feature, other), at=_position(hole, other_hole),
                               measured=measured, required=minimum)
        layers = feature.layers if feature.kind == 'via' else spatial.layers
        for layer in layers:
            if feature.kind == 'via' and (tree := land_trees.get(layer)) is not None:
                for near in tree.query(hole, predicate='intersects'):
                    other = lands_by_layer[layer][near]
                    yield _finding('fab_via_in_pad', 'error', (feature, other), layer,
                                   _position(hole, spatial.regions[other.id]))
            for near in spatial.nearby(layer, hole, PTH_HOLE_TO_INNER_MM):
                copper = spatial.copper[near]
                other = copper.feature
                if (uid == other.id or native_ids.get(uid, uid) == native_ids.get(other.id, other.id)):
                    continue
                if feature.net and feature.net == other.net:
                    continue
                minimum = hole_to_copper_mm(feature, layer in inner_layers, other.kind)
                if minimum is not None:
                    measured = hole.distance(copper.shape)
                    if measured + _PRECISION < minimum:
                        yield _finding('fab_hole_to_copper', 'error', (feature, other), layer,
                                       _position(hole, copper.shape), measured, minimum)


def fabrication_findings(spatial):
    findings = {}
    for finding in (*_copper_findings(spatial), *_hole_findings(spatial)):
        key = finding.code, finding.layer or '', finding.feature_ids
        previous = findings.get(key)
        if previous is None or (finding.measured is not None and previous.measured is not None
                                and finding.measured < previous.measured):
            findings[key] = finding
    return tuple(findings[key] for key in sorted(findings))


def audit_manufacturing(spatial, profile=PROFILE):
    if not profile_enabled(profile):
        raise ValueError('请选择制板工艺')
    board = spatial.board
    stack = {row.layer_id: row.thickness_mm for row in board.stackup}
    copper = [stack.get(layer) for layer in spatial.layers]
    # Common CAD stack thicknesses for nominal 1 oz copper round to 35 µm.
    applicability = len(copper) >= 4 and all(value is not None and .030 <= value <= .040 for value in copper)
    limitations = list(_UNVERIFIED)
    if not applicability:
        limitations.append('镜像铜厚未确认匹配多层 1 oz 工艺')
    if spatial.outline.is_empty:
        limitations.append('缺少闭合板框，无法校核铣边铜距')
    if spatial.unresolved or spatial.unavailable_pour_ids:
        limitations.append('部分铜形或铺铜实填缺失')
    ordered = fabrication_findings(spatial)
    changed = {f.id for f in board.features if f.provenance.startswith('local ')}
    names = {f.id: '.'.join(part for part in (f.ref, f.number) if part) for f in board.features if f.ref}
    rows = [{**asdict(f), 'origin': 'local' if changed.intersection(f.feature_ids) else 'source',
             'refs': list(dict.fromkeys(names[uid] for uid in f.feature_ids if uid in names))} for f in ordered]
    routing = sum(row['origin'] == 'local' for row in rows)
    return {
        'profile': profile, 'title': TITLE, 'source_url': SOURCE, 'profile_matches_copper': applicability,
        'scope': _SCOPE, 'checks': dict(sorted(Counter(f.code for f in ordered).items())),
        'routing_findings': routing, 'fixed_findings': len(ordered) - routing,
        'violations': rows, 'limitations': limitations,
    }
