"""Rebuild solid copper from canonical definitions in a local candidate."""
from collections import defaultdict
from dataclasses import replace
from hashlib import sha256
from itertools import combinations

from shapely.ops import unary_union

from .constraints import BoardRules, forbids
from .ir import Feature
from .manufacturing import ROUTED_EDGE_MM, TRACE_MM, hole_to_copper_mm, profile_enabled
from .pour_preview import fill_geometry
from .spatial import CONTACT_MM, _polygons, connectivity


PROVENANCE = 'local solid repour'
_RESERVE_MM = .002


def rebuild_scope(spatial, layers=None):
    if layers is not None and (not isinstance(layers, (list, tuple)) or not layers
                               or any(layer not in spatial.layers for layer in layers)):
        raise ValueError('请选择有效的铺铜层')
    selected = set(spatial.layers if layers is None else layers)
    rules = BoardRules(spatial.board)
    pending, skipped = {}, {}
    for pour in spatial.board.copper_pours:
        boundary = spatial.features[pour.boundary_id]
        if not selected.intersection(boundary.layers):
            continue
        if (pour.style.upper() != 'SOLID' or pour.keep_islands is None or len(boundary.layers) != 1
                or not boundary.net or boundary.id not in spatial.regions):
            skipped[boundary.id] = '缺少实心铺铜定义、网络或孤岛规则，沿用已有实填状态'
            continue
        if rules.pour_edge(boundary.layers[0], boundary.net) is None:
            skipped[boundary.id] = '缺少板边净空规则'
            continue
        pending[boundary.id] = pour
    fields = {uid: spatial.features[uid] for uid in pending}
    for a, b in combinations(fields.values(), 2):
        if (a.layers == b.layers and a.net != b.net and
                (pending[a.id].priority is None or pending[b.id].priority is None or
                 pending[a.id].priority == pending[b.id].priority) and
                spatial.regions[a.id].intersection(spatial.regions[b.id]).area > 0):
            skipped[a.id] = skipped[b.id] = '同层异网铺铜重叠且优先级不明确'
    targets = sorted((pour for uid, pour in pending.items() if uid not in skipped),
                     key=lambda pour: (pour.priority if pour.priority is not None else 0, pour.boundary_id))
    return targets, skipped


def _repour_geometry(spatial, rules, uid, removed, occupied, fabrication):
    boundary = spatial.features[uid]
    layer, = boundary.layers
    net = boundary.net
    margin = rules.pour_edge(layer, net)
    if fabrication:
        margin = max(margin, ROUTED_EDGE_MM)
    face = spatial.regions[uid].intersection(spatial.outline.buffer(-margin - _RESERVE_MM))
    cutouts, anchors = [], []
    for index in spatial.nearby(layer, face, rules.maximum_clearance + _RESERVE_MM):
        item = spatial.copper[index]
        f = item.feature
        if f.id in removed:
            continue
        if f.net == net:
            anchors.append(item.shape)
        else:
            gap = rules.pour_clearance(f.kind, layer, net, f.net)
            if fabrication:
                gap = max(gap, TRACE_MM)
            cutouts.append(item.shape.buffer(gap + _RESERVE_MM, quad_segs=16))
    for other_net, other in occupied[layer]:
        if other_net == net:
            anchors.append(other)
        else:
            gap = rules.pour_clearance('poured', layer, net, other_net)
            if fabrication:
                gap = max(gap, TRACE_MM)
            cutouts.append(other.buffer(gap + _RESERVE_MM, quad_segs=16))
    for feature in spatial.board.features:
        if feature.id not in spatial.regions:
            continue
        if feature.id in spatial.slots:
            slot_gap = rules.zone_clearance('slot', net)
            cutouts.append(spatial.regions[feature.id].buffer(
                (margin if slot_gap is None else slot_gap) + _RESERVE_MM))
            continue
        if layer not in feature.layers and (feature.kind != 'protected' or feature.layers):
            continue
        blocked = (feature.kind == 'protected' or feature.kind == 'keepout' and forbids(feature, 'poured', native=True)
                   or feature.id in spatial.unavailable_pour_ids and feature.id not in removed)
        if blocked:
            cutouts.append(spatial.regions[feature.id].buffer(margin + _RESERVE_MM))
    for drill, hole in spatial.holes.items():
        f = spatial.features[drill]
        gap = rules.zone_clearance('hole', net, f.net)
        if fabrication and f.net != net:
            policy = hole_to_copper_mm(f, layer in spatial.layers[1:-1], 'poured')
            if policy is not None:
                gap = max(gap or 0., policy)
        if f.kind == 'npth' or gap is not None and f.net != net:
            cutouts.append(hole.buffer((margin if gap is None else gap) + _RESERVE_MM, quad_segs=16))
        elif layer in f.layers:
            cutouts.append(hole)
    return face.difference(unary_union(cutouts)), unary_union(anchors)


def repour(spatial, *, layers=None, scope=None, manufacturing_profile=None):
    spatial.require_editable_copper()
    fabrication = profile_enabled(manufacturing_profile)
    targets, skipped = rebuild_scope(spatial, layers) if scope is None else scope
    rules = BoardRules(spatial.board)
    replaced = {uid for pour in targets for uid in pour.filled_ids}
    removed = replaced | {pour.boundary_id for pour in targets}
    updates, generated, rows = {}, [], []
    occupied = defaultdict(list)
    for pour in targets:
        uid = pour.boundary_id
        boundary = spatial.features[uid]
        layer, = boundary.layers
        solid, anchors = _repour_geometry(spatial, rules, uid, removed, occupied, fabrication)
        polygons = tuple(_polygons(solid))
        retained = tuple(piece for piece in polygons if pour.keep_islands or
                         (not anchors.is_empty and piece.distance(anchors) <= CONTACT_MM))
        realized = unary_union(retained)
        ids = ()
        if retained:
            key = sha256(f'{spatial.board.source.source_fingerprint}:repour:{uid}'.encode()).hexdigest()[:24]
            ids = ('local-pour-' + key,)
            generated.append(Feature(ids[0], 'poured', (layer,), fill_geometry(realized), net=boundary.net,
                                     label=boundary.label, provenance=PROVENANCE))
            occupied[layer].append((boundary.net, realized))
        updates[uid] = replace(pour, filled_ids=ids, rebuilt=True)
        rows.append({'boundary_id': uid, 'name': boundary.label, 'net': boundary.net, 'layer': layer,
                     'filled_mm2': realized.area, 'islands': len(retained), 'removed_islands': len(polygons)-len(retained),
                     'prior_fill_unavailable': uid in spatial.unavailable_pour_ids})
    if not targets:
        return spatial.board, {'rebuilt': rows, 'skipped': skipped, 'eda_writes': 0}
    features = tuple(f for f in spatial.board.features if f.id not in replaced) + tuple(generated)
    bindings = tuple(updates.get(pour.boundary_id, pour) for pour in spatial.board.copper_pours)
    return replace(spatial.board, features=features, copper_pours=bindings), {
        'rebuilt': rows, 'skipped': skipped, 'eda_writes': 0, 'connection_style': 'direct',
    }


def split_pads(before, after, nets):
    """Find pre-existing pad groups that stopped sharing an electrical path."""
    if not nets:
        return {}
    previous, rebuilt = (connectivity(spatial, nets) for spatial in (before, after))
    split = {}
    for net, groups in previous.items():
        owners = {pad: group for group, island in enumerate(rebuilt[net]) for pad in island.pads}
        lost = [row.pads for row in groups if len({owners.get(pad) for pad in row.pads}) > 1]
        if lost:
            split[net] = lost
    return split
