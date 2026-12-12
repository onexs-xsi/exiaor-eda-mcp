"""Vector measurements of captured reference copper adjacent to routed signals."""
from collections import defaultdict

from shapely.ops import unary_union

from .spatial import _polygons, centerlines, connectivity


def _reference_faces(spatial, reference_net):
    filled, unavailable = defaultdict(list), defaultdict(list)
    for copper in spatial.copper:
        if copper.feature.net == reference_net and copper.feature.kind in ('fill', 'poured'):
            filled[copper.layer].append(copper.shape)
    for key in spatial.unavailable_pour_ids:
        boundary = spatial.features[key]
        if boundary.net == reference_net and key in spatial.regions:
            for layer in boundary.layers:
                unavailable[layer].append(spatial.regions[key])
    faces = {layer: tuple(_polygons(unary_union(shapes))) for layer, shapes in filled.items()}
    unknown_faces = {layer: unary_union(shapes) for layer, shapes in unavailable.items()}
    return faces, unknown_faces


def reference_coverage(spatial, tracks, reference_net, signal_nets):
    """Separate measured copper, uncovered route, and route over unavailable fill."""
    positions = {layer: index for index, layer in enumerate(spatial.layers)}
    faces, unknown_faces = _reference_faces(spatial, reference_net)
    projections = {}
    reports = {}
    for feature, line in tracks:
        if feature.net not in signal_nets or not feature.layers or feature.layers[0] not in positions:
            continue
        layer = feature.layers[0]
        if layer not in projections:
            index = positions[layer]
            neighbors = [spatial.layers[i] for i in (index-1, index+1) if 0 <= i < len(spatial.layers)]
            islands = tuple(face for name in neighbors for face in faces.get(name, ()))
            projections[layer] = (islands, unary_union(islands),
                                  unary_union([unknown_faces[name] for name in neighbors if name in unknown_faces]))
        islands, measured, unknown = projections[layer]
        no_known_copper = line.difference(measured)
        covered = line.length-no_known_copper.length
        missing = no_known_copper.intersection(unknown).length
        single = max((line.intersection(island).length for island in islands), default=0.)
        result = reports.setdefault(layer, {'layer': layer, 'route_mm': 0., 'covered_mm': 0., 'unavailable_mm': 0.,
                                            'single_island_mm': 0., 'has_captured_reference': bool(islands)})
        result['route_mm'] += line.length
        result['covered_mm'] += covered
        result['unavailable_mm'] += missing
        result['single_island_mm'] += single
    for row in reports.values():
        row['uncovered_mm'] = max(0., row['route_mm']-row['covered_mm']-row['unavailable_mm'])
    return list(reports.values())


def audit_return_paths(spatial, reference_net, signal_nets):
    """Compare real plane projections separately for each adjacent physical layer."""
    networks = {row.name for row in spatial.board.nets}
    if (not isinstance(reference_net, str) or reference_net not in networks
            or not isinstance(signal_nets, (tuple, list)) or not 1 <= len(signal_nets) <= 32
            or any(not isinstance(net, str) or net not in networks or net == reference_net for net in signal_nets)):
        raise ValueError('请选择有效的参考网络和 1–32 个不同于参考网的信号网络')

    signals = dict.fromkeys(signal_nets)
    faces, unknown_faces = _reference_faces(spatial, reference_net)
    reference_layers = {layer: unary_union(shapes) for layer, shapes in faces.items()}
    tied = defaultdict(list)
    for island in connectivity(spatial, (reference_net,))[reference_net]:
        for index in island.copper_indices:
            copper = spatial.copper[index]
            if copper.feature.kind in ('fill', 'poured'):
                tied[copper.layer].append(copper.shape)
    tied_layers = {layer: unary_union(shapes) for layer, shapes in tied.items()}
    tracks = defaultdict(list)
    vias = defaultdict(int)
    for feature in spatial.board.features:
        if feature.net not in signals:
            continue
        if feature.kind == 'track':
            for layer in feature.layers:
                tracks[feature.net, layer].extend(centerlines(feature))
        elif feature.kind == 'via':
            vias[feature.net] += 1

    rows = []
    for net in signals:
        layers = []
        for index, layer in enumerate(spatial.layers):
            if not tracks[net, layer]:
                continue
            route = unary_union(tracks[net, layer])
            adjacent = spatial.layers[max(0, index-1):index] + spatial.layers[index+1:index+2]
            checks = []
            for reference in adjacent:
                copper = reference_layers.get(reference)
                outside = route if copper is None else route.difference(copper)
                unknown = unknown_faces.get(reference)
                gap = outside if unknown is None else outside.difference(unknown)
                tied_copper = tied_layers.get(reference)
                at = gap.representative_point() if gap.length > .0005 else None
                checks.append({
                    'layer': reference,
                    'has_realized_copper': copper is not None,
                    'covered_mm': max(0., route.length - outside.length),
                    'unavailable_mm': max(0., outside.length - gap.length),
                    'uncovered_mm': gap.length,
                    'pad_tied_mm': route.intersection(tied_copper).length if tied_copper is not None else 0.,
                    'single_island_mm': max((route.intersection(piece).length for piece in faces.get(reference, ())),
                                            default=0.),
                    'at_mm': (at.x, at.y) if at is not None else None,
                })
            layers.append({'layer': layer, 'route_mm': route.length, 'references': checks})
        rows.append({'net': net, 'via_count': vias[net], 'layers': layers})
    return {'reference_net': reference_net, 'signals': rows, 'limitations': [
        '按线中心线和相邻层实填铜形逐层投影。不同参考层和不同铜岛独立计量。',
        '连到参考网焊盘仅代表铜形连通。阻抗、差分时延和换层回流过孔需另行校核。',
    ]}
