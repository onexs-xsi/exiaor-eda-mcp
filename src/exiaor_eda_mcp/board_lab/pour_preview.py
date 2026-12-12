"""Preserve captured board data while testing subtractive clearances in a candidate."""
from collections import defaultdict
from dataclasses import replace

from shapely.ops import unary_union

from .geometry import polyline
from .ir import Geometry
from .spatial import _polygons, area, connectivity


PROVENANCE = 'local pour clearance preview'


def fill_geometry(shape):
    return tuple(Geometry(tuple(polyline(tuple(ring.coords)[:-1], closed=True)
                               for ring in (polygon.exterior, *polygon.interiors)), filled=True)
                 for polygon in _polygons(shape.normalize()))


def eligible_pours(spatial, rules, net, layers):
    filled = {uid for pour in spatial.board.copper_pours for uid in pour.filled_ids}
    return {feature.id: gap for feature in spatial.board.features
            if feature.id in filled and feature.kind=='poured' and len(feature.layers)==1
            and feature.layers[0] in layers and feature.net and feature.net!=net
            and (gap:=rules.clearance('trackToFillRegion',feature.layers[0],net,feature.net)) is not None}


def clear_around_tracks(spatial, features, gaps):
    """Cut new trace clearances into a copy of previously measured fill polygons."""
    if not gaps:
        return {}, ()
    tracks = defaultdict(list)
    for feature in features:
        if feature.kind == 'track':
            tracks[feature.layers[0]].extend(area(geometry) for geometry in feature.geometry)
    merged = {layer:unary_union(shapes) for layer,shapes in tracks.items()}
    changed = {}
    nets = set()
    for uid,gap in gaps.items():
        feature = spatial.features[uid]
        shape = spatial.regions.get(uid)
        trace = merged.get(feature.layers[0])
        if shape is None or trace is None or shape.distance(trace)>=gap+.001:
            continue
        remaining = shape.difference(trace.buffer(gap+.001))
        # A preview may clear a corridor, but it cannot erase an entire plane.
        if remaining.is_empty or remaining.area < .95*shape.area:
            return None, ()
        geometry = fill_geometry(remaining)
        if not geometry:
            return None, ()
        changed[uid] = replace(feature,geometry=geometry,provenance=PROVENANCE)
        nets.add(feature.net)
    return changed, tuple(sorted(nets))


def preserves_plane_pads(before, after, nets):
    if not nets:
        return True
    native = connectivity(before,nets)
    preview = connectivity(after,nets)
    return all({row.pads for row in native[net]} == {row.pads for row in preview[net]} for net in nets)
