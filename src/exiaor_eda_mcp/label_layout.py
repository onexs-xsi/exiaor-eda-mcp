"""Centered, wire-aligned network names, with measured obstacle avoidance.

Coordinates are API drawing units (Y up). Explicit circuit label fields win.
Existing-label cleanup uses measured envelopes and never moves electrical items.
"""
from copy import deepcopy
import math

from shapely.geometry import LineString, Point

from . import visual
from .port_layout import ALIGN_MODES, rotate


def plan_label_pose(points, label=None, *, height=10, gap=4):
    label = dict(label or {})
    segments = [(a, b) for a, b in zip(points, points[1:]) if a != b]
    if not segments or any(a[0] != b[0] and a[1] != b[1] for a, b in segments):
        raise ValueError('Label pose requires nonzero orthogonal wire segments')
    if 'x' in label and 'y' in label:
        segment = min(segments, key=lambda s: LineString(s).distance(Point(label['x'], label['y'])))
    else:
        segment = max(segments, key=lambda s: math.dist(*s))
    a, b = segment
    vertical = a[0] == b[0]
    pose = {'x': (a[0]+b[0])/2 - (height/2+gap if vertical else 0),
            'y': (a[1]+b[1])/2 + (0 if vertical else height/2+gap),
            'rotation': 90 if vertical else 0, 'alignMode': ALIGN_MODES['CENTER']}
    pose.update(label)
    return pose


def plan_network_labels(scene, selected, *, gap=4, grid=5, max_shift=100, clearance=2):
    """Plan visible NET and marker Name attributes; keep owner association bounded."""
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
           for v in (gap, grid, max_shift, clearance)) or not (2 <= gap <= 10 and 1 <= grid <= 20 and grid <= max_shift <= 200 and 0 <= clearance <= 20):
        raise ValueError('Invalid label layout gap/grid/max_shift/clearance')
    objects = deepcopy(scene['objects']); by_id = {o['id']: o for o in objects}
    chosen = set(selected); changes = []; unresolved = []; covered = set()
    offsets = [(dx*grid, dy*grid) for dx in range(-int(max_shift//grid), int(max_shift//grid)+1)
               for dy in range(-int(max_shift//grid), int(max_shift//grid)+1)
               if math.hypot(dx*grid, dy*grid) <= max_shift]
    offsets.sort(key=lambda p: (math.hypot(*p), abs(p[0]), -p[1]))
    for obj in objects:
        if obj['kind'] != 'text' or obj['id'] not in chosen and obj.get('parent_id') not in chosen:
            continue
        parent = by_id.get(obj.get('parent_id'), {})
        marker = obj.get('attribute_key') == 'Name' and parent.get('component_type') in ('netport', 'netflag')
        if not obj.get('net_label') and not marker:
            continue
        covered.update((obj['id'], obj.get('parent_id')))
        if obj.get('locked') or parent.get('locked') or not obj.get('movable'):
            unresolved.append(obj['id']); continue
        box = obj['bbox']; width, height = box['maxX']-box['minX'], box['maxY']-box['minY']
        rotation = obj.get('rotation', 0) % 360
        if rotation not in (0, 90, 180, 270):
            unresolved.append(obj['id']); continue
        if rotation in (90, 270): width, height = height, width
        segments = [w['points'] for w in objects if w['kind'] == 'wire' and w['id'].startswith(str(obj.get('parent_id'))+':')]
        if obj.get('net_label'):
            if not segments:
                unresolved.append(obj['id']); continue
            # Keep the existing island/branch association; do not jump to a
            # longer segment on another branch of the same net.
            segment = min(segments, key=lambda s: LineString(s).distance(Point(obj['x'], obj['y'])))
            pose = plan_label_pose(segment, height=height, gap=gap)
            attachment = LineString(segment)
        else:
            pins = [o for o in objects if o['kind'] == 'pin' and o.get('parent_id') == parent['id']]
            if len(pins) != 1:
                unresolved.append(obj['id']); continue
            anchor = pins[0]['points'][0]; b = parent['bbox']
            cx, cy = (b['minX']+b['maxX'])/2, (b['minY']+b['maxY'])/2
            dx, dy = cx-anchor[0], cy-anchor[1]
            # Horizontal names on power flags, centered across the body's axis.
            if abs(dy) >= abs(dx):
                x = anchor[0]; y = b['maxY']+gap+height/2 if dy >= 0 else b['minY']-gap-height/2
            else:
                x = b['maxX']+gap+width/2 if dx >= 0 else b['minX']-gap-width/2; y = anchor[1]
            pose = {'x':x, 'y':y, 'rotation':0, 'alignMode':ALIGN_MODES['CENTER']}
            attachment = visual.shape(parent)
        corners = [rotate([x,y], [0,0], pose['rotation']) for x in (-width/2,width/2) for y in (-height/2,height/2)]
        nearby = [o for o in objects if o['id'] != obj['id'] and
                  visual.shape(o).distance(Point(pose['x'],pose['y'])) <= max(width,height)+max_shift+clearance]
        picked = None
        # Marker Names never drift off-axis to evade obstacles. Keep their
        # existing outward side; body changes require markers mode.
        candidates=offsets
        if marker:
            candidates=[(0,0)]
        for dx, dy in candidates:
            x, y = pose['x']+dx, pose['y']+dy
            candidate = {**obj, 'x':x, 'y':y, 'rotation':pose['rotation'], 'alignMode':pose['alignMode'],
                         'bbox':{'minX':x+min(p[0] for p in corners), 'maxX':x+max(p[0] for p in corners),
                                 'minY':y+min(p[1] for p in corners), 'maxY':y+max(p[1] for p in corners)}}
            # Wire labels may search nearby; marker names stay centered.
            if visual.shape(candidate).distance(attachment) > gap+max(10,height): continue
            if not any(visual.conflicts([candidate,other], clearance) for other in nearby):
                picked = candidate; break
        if picked is None:
            unresolved.append(obj['id']); continue
        after = {k:picked[k] for k in ('x','y','rotation','alignMode')}
        if any(obj.get(k) != v for k,v in after.items()):
            changes.append({'primitive_id':obj['id'], 'before':{k:obj.get(k) for k in after}, 'after':after})
        obj.update(picked)
    if chosen-covered:
        raise ValueError('Every labels target must resolve to a visible network name')
    remaining = visual.conflicts(objects, clearance)
    baseline = {(c['a'],c['b'],c['type']) for c in scene['conflicts']}
    introduced = [c for c in remaining if (c['a'],c['b'],c['type']) not in baseline]
    return {'changes':changes, 'unresolved':unresolved, 'objects':objects,
            'remaining_conflicts':remaining, 'introduced_conflicts':introduced}
