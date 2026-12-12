"""Measure unambiguous pad-to-pad copper paths for high-speed routing."""
from collections import defaultdict
from math import dist, isfinite, radians

from shapely import STRtree
from shapely.geometry import Point

from .geometry import arc_parameters
from .spatial import CONTACT_MM, centerlines, connectivity


def pads_for(spatial, net):
    pads = [f for f in spatial.board.features if f.net == net and f.kind == 'pad']
    if len(pads) != 2 or any(not pad.anchor_mm for pad in pads):
        raise ValueError(f'{net} 需要两个有坐标的端点焊盘；多分支网络需指定实际信号路径')
    return pads


def _length(feature):
    if len(feature.geometry) != 1 or len(feature.geometry[0].contours) != 1:
        raise ValueError(f'{feature.id} 的走线中心线有多个轮廓')
    path = feature.geometry[0].contours[0]
    start, total = path.start, 0.
    for segment in path.segments:
        if len(segment) not in (2, 3):
            raise ValueError(f'{feature.id} 的曲线类型尚无精确长度模型')
        end = segment[:2]
        if len(segment) == 3:
            _, radius, _ = arc_parameters(start, end, segment[2])
            total += radius * abs(radians(segment[2]))
        else:
            total += dist(start, end)
        start = end
    return total


def _via_depths(board):
    if any(w.code in ('layer_thickness', 'stackup_count') for w in board.coverage_warnings):
        return {}
    copper = {layer.id for layer in board.layers if layer.copper_index is not None}
    heights, depth, insulating = {}, 0., False
    for row in board.stackup:
        if not isfinite(row.thickness_mm) or row.thickness_mm <= 0:
            return {}
        if row.layer_id in copper:
            if row.layer_id in heights or heights and not insulating:
                return {}
            heights[row.layer_id] = depth + row.thickness_mm/2
            insulating = False
        else:
            insulating = True
        depth += row.thickness_mm
    return heights if heights.keys() == copper else {}


def signal_path(spatial, net):
    pads = pads_for(spatial, net)
    features = [f for f in spatial.board.features if f.net == net]
    if any(f.kind in ('fill','poured','artwork') and f.id in spatial.regions for f in features):
        raise ValueError(f'{net} 有同网面铜，无法唯一确定端到端路径')
    tracks = [f for f in features if f.kind == 'track']
    if not tracks or len(connectivity(spatial, (net,))[net]) != 1:
        raise ValueError(f'{net} 端点之间仍有开路')
    terminals = {f.id: f for f in features if f.kind in ('pad','via')}
    adjacent, layers = defaultdict(set), defaultdict(set)
    by_layer, nodes, planar = defaultdict(list), {}, 0.
    endpoints = defaultdict(int)
    traces = {}
    for track in tracks:
        if len(track.layers) != 1:
            raise ValueError(f'{net} 走线缺少唯一铜层')
        lines = list(centerlines(track))
        if len(lines) != 1 or not lines[0].is_simple:
            raise ValueError(f'{net} 存在回路或无效中心线')
        line = traces[track.id] = lines[0]
        for x,y in (line.coords[0],line.coords[-1]):
            endpoints[track.layers[0],round(x,5),round(y,5)] += 1
    from .routing_landings import inspect_pad_contacts
    pad_chains = {(row['pad_id'],row['track_id']) for row in inspect_pad_contacts(spatial,{net}) if row['centered']}
    for track in tracks:
        layer = track.layers[0]
        line = traces[track.id]
        end_nodes = []
        for xy in (line.coords[0], line.coords[-1]):
            point = Point(xy)
            location = (layer, round(xy[0],5), round(xy[1],5))
            contacts = [f.id for f in terminals.values() if layer in f.layers and f.id in spatial.regions
                        and (f.kind == 'via' or endpoints[location] == 1 or
                             f.anchor_mm and dist(f.anchor_mm,xy) <= .000005)
                        and (spatial.regions[f.id].distance(point) <= CONTACT_MM
                             or f.anchor_mm and dist(f.anchor_mm, xy) <= CONTACT_MM)]
            if len(contacts) > 1:
                raise ValueError(f'{net} 的端点同时接触多个焊盘或过孔')
            node = contacts[0] if contacts else location
            end_nodes.append(node)
            layers[node].add(layer)
            adjacent[node].add(track.id)
        if end_nodes[0] == end_nodes[1]:
            raise ValueError(f'{net} 存在闭合支路')
        nodes[track.id] = tuple(end_nodes)
        by_layer[layer].append((track,line))
        planar += _length(track)
    for node, edges in adjacent.items():
        expected = 1 if node in (pads[0].id,pads[1].id) else 2
        if len(edges) != expected:
            raise ValueError(f'{net} 走线存在分支、悬空线段或无法识别的接点')
    visited, node = set(), pads[0].id
    chain_distance = {node:0.}
    while len(next_edges := adjacent[node] - visited) == 1:
        uid = next(iter(next_edges))
        visited.add(uid)
        left, right = nodes[uid]
        previous = node
        node = right if node == left else left
        chain_distance[node] = chain_distance[previous]+_length(spatial.features[uid])
    if node != pads[1].id or len(visited) != len(tracks):
        raise ValueError(f'{net} 的走线未构成唯一的焊盘间路径')
    for layer, rows in by_layer.items():
        regions = [spatial.regions[f.id] for f,_ in rows]
        tree = STRtree(regions)
        for i, (track,line) in enumerate(rows):
            for j in tree.query(regions[i], predicate='intersects'):
                if j <= i:
                    continue
                other, curve = rows[j]
                common = set(nodes[track.id]).intersection(nodes[other.id])
                intersection = line.intersection(curve)
                if intersection.length > CONTACT_MM or not common and not intersection.is_empty:
                    raise ValueError(f'{net} 同层中心线存在交叉或重叠')
                if not common:
                    # Consecutive bends can have overlapping round caps across a short joining segment.
                    # A remote arm touching the meander would bypass a much longer section of copper.
                    separation = min(abs(chain_distance[a]-chain_distance[b])
                                     for a in nodes[track.id] for b in nodes[other.id])
                    cap_reach = (track.geometry[0].width_mm+other.geometry[0].width_mm)/2
                    if separation > cap_reach+CONTACT_MM:
                        raise ValueError(f'{net} 非相邻走线相接，会短接一段信号路径')
            for uid, terminal in terminals.items():
                if (uid not in nodes[track.id] and (uid,track.id) not in pad_chains
                        and layer in terminal.layers and uid in spatial.regions):
                    if regions[i].intersects(spatial.regions[uid]):
                        raise ValueError(f'{net} 的走线途中另接焊盘或过孔')
    vertical, vias, depths = 0., [], _via_depths(spatial.board)
    for uid, terminal in terminals.items():
        if terminal.kind != 'via':
            continue
        joined = layers.get(uid, set())
        if len(joined) != 2 or not joined <= depths.keys():
            raise ValueError(f'{net} 的过孔层跨或实际叠层厚度未确认')
        first, last = sorted(joined)
        vertical += abs(depths[first]-depths[last])
        vias.append(uid)
    return {'net':net, 'pad_ids':[pad.id for pad in pads], 'track_ids':[f.id for f in tracks],
            'via_ids':vias, 'planar_mm':planar, 'via_mm':vertical, 'length_mm':planar+vertical}
