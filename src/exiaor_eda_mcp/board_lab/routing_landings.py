"""Candidate trace landings on measured terminal copper."""
from heapq import nsmallest
from itertools import combinations
from math import dist

from shapely.geometry import Point
from shapely.ops import nearest_points

from .spatial import CONTACT_MM, anchors, centerlines


def pad_center(spatial, copper):
    # A plated annulus can be approached through the centre of its land.
    anchor = copper.feature.anchor_mm
    land = spatial.regions[copper.feature.id] if copper.feature.plated else copper.shape
    return anchor if anchor and land.covers(Point(anchor)) else None


def landing_area(copper, width):
    if copper.feature.kind != 'pad':
        return copper.shape
    inset = copper.shape.buffer(-min(.025, width/6))
    return inset if not inset.is_empty else copper.shape


def _island_landings(spatial, island, native, layers, radius, face, net, obstacles, index, allow_pours):
    points, preferred = set(), set()
    pours = []
    sampled = set()
    for idx in island.copper_indices:
        copper = spatial.copper[idx]
        feature = copper.feature
        if copper.layer not in layers:
            continue
        layer = native[copper.layer]
        if feature.kind in ('poured', 'fill'):
            if allow_pours:
                shape = copper.shape.intersection(face)
                if not shape.is_empty:
                    pours.append((layer, shape))
            continue
        key = feature.id, layer
        if key in sampled:
            continue
        sampled.add(key)
        if feature.kind == 'pad':
            anchor = pad_center(spatial, copper)
            landings = (anchor,) if anchor is not None else ()
        elif feature.kind == 'via':
            landings = anchors(feature)
        elif feature.kind == 'track':
            landings = (*anchors(feature), *(line.interpolate(.5, normalized=True).coords[0]
                                              for line in centerlines(feature) if line.length > .5))
        else:
            continue
        valid = {(point, layer) for point in landings if face.covers(Point(point))}
        preferred.update(valid)
    return tuple(sorted(points | preferred)), preferred, pours


def _toward_pour(sources, pours):
    for anchor in sources:
        point = Point(anchor[0])
        for layer, shape in pours:
            x, y = nearest_points(shape, point)[0].coords[0]
            yield anchor, ((x, y), layer)


def landing_pairs(spatial, groups, native, layers, width, edge, net, obstacles, index, limit, vias, allow_pours):
    face = spatial.outline.buffer(-edge - width / 2 - .002)
    islands = [_island_landings(spatial, island, native, layers, width / 2, face, net, obstacles, index, allow_pours)
               for island in groups]
    closest, alternatives = [], []
    for (a_points, a_center, a_pours), (b_points, b_center, b_pours) in combinations(islands, 2):
        pairs = {(int(a not in a_center)+int(b not in b_center), dist(a[0], b[0]), a, b)
                 for a in a_points for b in b_points if vias or a[1] == b[1]}
        pairs.update((int(a not in a_center), dist(a[0], b[0]), a, b)
                     for a, b in _toward_pour(a_points, b_pours) if vias or a[1] == b[1])
        pairs.update((int(b not in b_center), dist(a[0], b[0]), a, b)
                     for b, a in _toward_pour(b_points, a_pours) if vias or a[1] == b[1])
        options = nsmallest(limit, pairs)
        if options:
            closest.append(options[0])
            alternatives.extend(options[1:])
    # Give different island pairs a chance before spending the budget on small landing offsets.
    primary = nsmallest(max(1, limit // 2), closest)
    remaining = nsmallest(limit - len(primary), (row for row in (*closest, *alternatives) if row not in primary))
    return [row[1:] for row in sorted((*primary, *remaining))]


def inspect_pad_contacts(spatial, nets=None, track_ids=None):
    """Classify each touching trace by its endpoint chain within the physical land."""
    lines = {}
    for feature in spatial.board.features:
        if feature.kind != 'pad' or not feature.net or (nets is not None and feature.net not in nets):
            continue
        for index in spatial.copper_by_feature.get(feature.id, ()):
            pad = spatial.copper[index]
            land = spatial.regions[feature.id] if feature.plated else pad.shape
            anchor = pad_center(spatial, pad)
            origin = Point(anchor) if anchor is not None else None
            rows, nodes, direct = {}, {}, set()
            for near in spatial.nearby(pad.layer, land, CONTACT_MM):
                track = spatial.copper[near]
                if track.feature.kind != 'track' or track.feature.net != feature.net or track.shape.distance(land)>CONTACT_MM:
                    continue
                uid = track.feature.id
                if uid not in lines:
                    lines[uid] = tuple(centerlines(track.feature))
                if not lines[uid]:
                    continue
                ends = [p for line in lines[uid] for p in (line.coords[0],line.coords[-1])]
                distance = min(dist(xy,anchor) for xy in ends) if origin is not None else None
                if distance is not None and distance <= .000005:
                    direct.add(uid)
                inside = sum(line.intersection(land).length for line in lines[uid])
                # Adjacent caps can both overlap the pad at a shared joint just outside its boundary.
                radius = max((g.width_mm for g in track.feature.geometry),default=0.)/2
                for xy in ends:
                    if land.distance(Point(xy)) <= radius + .000005:
                        nodes.setdefault((round(xy[0],5),round(xy[1],5)),set()).add(uid)
                rows[uid] = dict(pad_id=feature.id,track_id=uid,ref=feature.ref,number=feature.number,
                                 net=feature.net,layer=pad.layer,inside_mm=inside,center_distance_mm=distance,
                                 at_mm=anchor,overlap_mm2=track.shape.intersection(pad.shape).area,
                                 edge_only=inside<=CONTACT_MM)
            if track_ids is not None and not rows.keys() & track_ids:
                continue
            centered = set(direct)
            while True:
                joined = set().union(*(peers for peers in nodes.values() if peers & centered))
                if joined <= centered:
                    break
                centered.update(joined)
            for uid,row in rows.items():
                if track_ids is None or uid in track_ids:
                    yield {**row,'weak':uid not in centered,'centered':uid in centered,'center_endpoint':uid in direct}
