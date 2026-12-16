"""Independent schematic geometry review and bounded text-position planning."""
from collections import Counter
from copy import deepcopy
from html import escape
import math

from shapely.geometry import LineString, box
from shapely.strtree import STRtree


def valid_box(value):
    return (isinstance(value, dict)
            and all(isinstance(value.get(k), (float, int)) and math.isfinite(value[k])
                    for k in ('minX', 'minY', 'maxX', 'maxY'))
            and value['maxX'] >= value['minX'] and value['maxY'] >= value['minY'])


def shape(obj):
    if 'points' in obj:
        return LineString(obj['points']).buffer(obj.get('width', 1) / 2, cap_style=2)
    b = obj['bbox']
    return box(b['minX'], b['minY'], b['maxX'], b['maxY'])


def rectangle_graphic(properties, bbox):
    """Measure a current-host plain RECT without filling its empty interior."""
    keys=('dotX1','dotY1','dotX2','dotY2')
    if (not valid_box(bbox) or any(isinstance(properties.get(k),bool) or
        not isinstance(properties.get(k),(int,float)) or not math.isfinite(properties[k]) for k in keys)):
        return None
    if any(properties.get(k) not in (None,0) for k in ('radiusX','radiusY','rotation')):
        return None
    if properties.get('fillColor') not in (None,'','none','transparent'):
        return {'bbox':bbox}
    x1,y1,x2,y2=(properties[k] for k in keys)
    return {'bbox':bbox,'points':[[x1,-y1],[x2,-y1],[x2,-y2],[x1,-y2],[x1,-y1]],
            'width':properties.get('strokeWidth') or 1}


def _label_on_edge(label, wire):
    """V4 places the NET text box exactly against its own wire's centerline."""
    if (label.get('kind') != 'text' or not label.get('net_label') or label.get('attribute_key') != 'NET'
            or wire.get('kind') != 'wire' or not label.get('parent_id')
            or wire['id'].partition(':')[0] != label['parent_id'] or ':' not in wire['id']
            or not 0 < wire.get('width', 1) <= 1 or len(wire.get('points', [])) != 2
            or not valid_box(label.get('bbox'))):
        return False
    box = label['bbox']
    x, y = label.get('x'), label.get('y')
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (x, y)):
        return False
    (a, b), (c, d) = wire['points']
    eps = 1e-6
    # Check the native anchor, actual segment extent and measured box edge.
    # A centerline crossing the interior, or a different owner's wire, counts.
    if b == d and a != c and label.get('attachment_axis') == 'x':
        return (abs(y-b) <= eps and min(a,c)-eps <= x <= max(a,c)+eps
                and box['minX']-eps <= x <= box['maxX']+eps
                and min(abs(b-box[k]) for k in ('minY', 'maxY')) <= eps)
    if a == c and b != d and label.get('attachment_axis') == 'y':
        return (abs(x-a) <= eps and min(b,d)-eps <= y <= max(b,d)+eps
                and box['minY']-eps <= y <= box['maxY']+eps
                and min(abs(a-box[k]) for k in ('minX', 'maxX')) <= eps)
    return False


def conflicts(objects, clearance=2):
    """Measured visual defects; never infer electrical connectivity."""
    geometries = [shape(o) for o in objects]
    port_ids = {o['id'] for o in objects if o.get('component_type') == 'netport'}
    port_pins = {o['parent_id']: o for o in objects
                 if o['kind'] == 'pin' and o.get('parent_id') in port_ids}
    found = []
    for i, a in enumerate(objects):
        for j in range(i + 1, len(objects)):
            b = objects[j]
            if (a.get('net_label') and _label_on_edge(a, b)) or (b.get('net_label') and _label_on_edge(b, a)):
                continue
            port, wire = (a, b) if a.get('component_type') == 'netport' else (b, a)
            if port.get('component_type') == 'netport' and wire['kind'] == 'wire':
                # Exclude the stroke envelope: a legitimate wire ends at the pin
                # outside the body, whereas reverse-side entry crosses its interior.
                interior = shape(port).buffer(-0.75)
                if not interior.is_empty and LineString(wire['points']).intersection(interior).length > 0.1:
                    found.append({'a': port['id'], 'b': wire['id'], 'type': 'wire_through_port',
                                  'kinds': ['body','wire'], 'distance': 0})
                pin = port_pins.get(port['id'])
                if pin:
                    anchor, body_end = pin['points']
                    vx, vy = body_end[0] - anchor[0], body_end[1] - anchor[1]
                    length2 = vx * vx + vy * vy
                    if length2 > 0:
                        for start, end in zip(wire['points'], wire['points'][1:]):
                            offsets = [(point[0] - anchor[0], point[1] - anchor[1])
                                       for point in (start, end)]
                            if any(abs(dx * vy - dy * vx) > 1e-6 * math.sqrt(length2)
                                   for dx, dy in offsets):
                                continue
                            positions = sorted((dx * vx + dy * vy) / length2 for dx, dy in offsets)
                            # The host may split a straddling wire at the port
                            # anchor. Both representations leave a short segment
                            # inside the pin and create an unwanted junction dot.
                            if positions[0] <= 1e-6 and 1e-6 < positions[1] < 1 - 1e-6:
                                found.append({'a': port['id'], 'b': wire['id'],
                                              'type': 'wire_overruns_port_pin',
                                              'kinds': ['pin', 'wire'],
                                              'overrun': round(positions[1] * math.sqrt(length2), 3)})
                                break
            if (a.get('embedded_in') and (b['id']==a['embedded_in'] or b.get('parent_id')==a['embedded_in'] and b['kind']=='pin')
                or b.get('embedded_in') and (a['id']==b['embedded_in'] or a.get('parent_id')==b['embedded_in'] and a['kind']=='pin')):
                continue
            marker, foreign_pin = (a, b) if a.get('component_type') == 'netflag' else (b, a)
            if (marker.get('component_type') == 'netflag' and foreign_pin['kind'] == 'pin'
                    and foreign_pin.get('parent_id') != marker['id']):
                # A symbol can visually touch another component's pin even when
                # both nets are correct. The former body/text checks skipped pins.
                distance = geometries[i].distance(geometries[j])
                if distance < clearance - 1e-6:
                    found.append({'a': marker['id'], 'b': foreign_pin['id'],
                                  'type': 'marker_near_foreign_pin',
                                  'kinds': ['body', 'pin'], 'distance': round(distance, 3)})
                continue
            if 'text' not in (a['kind'], b['kind']) and (a['kind'], b['kind']) != ('body', 'body'):
                continue
            distance = geometries[i].distance(geometries[j])
            intersection = geometries[i].intersection(geometries[j]).area
            pair_clearance=min(clearance,.5) if (a.get('net_label') and b['kind']=='wire' or b.get('net_label') and a['kind']=='wire') else clearance
            if intersection > .01 or distance < pair_clearance - 1e-6:
                marker_pair = (a.get('component_type') == 'netflag'
                               and b.get('component_type') == 'netflag')
                defect = 'overlap' if intersection > .01 else 'clearance'
                found.append({'a': a['id'], 'b': b['id'],
                              'type': f'marker_{defect}' if marker_pair else defect,
                              'kinds': [a['kind'], b['kind']], 'distance': round(distance, 3)})
    by_id = {o['id']: o for o in objects}
    for obj in objects:
        if obj.get('port_name') and obj.get('parent_id') in by_id:
            distance = shape(obj).distance(shape(by_id[obj['parent_id']]))
            if distance > obj['attachment_limit']:
                found.append({'a': obj['id'], 'b': obj['parent_id'], 'type': 'detached_port_name',
                              'kinds': ['text','body'], 'distance': round(distance,3),
                              'limit': obj['attachment_limit']})
    found.extend(marker_name_findings(objects))
    return found


def marker_name_findings(objects):
    """Check measured text centers, not just attribute anchor coordinates."""
    bodies={o['id']:o for o in objects if o.get('component_type') in ('netflag','netport')}
    pins={o.get('parent_id'):o for o in objects if o['kind']=='pin' and o.get('parent_id') in bodies}
    found=[]
    for name in objects:
        key=name.get('parent_id')
        if name['kind']!='text' or name.get('attribute_key')!='Name' or key not in pins:continue
        anchor,end=pins[key]['points'][0],pins[key]['points'][-1]
        dx,dy=end[0]-anchor[0],end[1]-anchor[1]
        if max(abs(dx),abs(dy))<1e-6:continue
        b=name['bbox'];cx=(b['minX']+b['maxX'])/2;cy=(b['minY']+b['maxY'])/2
        horizontal=abs(dx)>abs(dy)
        off=abs(cy-anchor[1]) if horizontal else abs(cx-anchor[0])
        side=(cx-anchor[0])*dx+(cy-anchor[1])*dy
        defects=[]
        if off>1e-4:defects.append(('marker_name_off_axis',round(off,4)))
        if side<=0:defects.append(('marker_name_wrong_side',0))
        if name.get('rotation',0)%360!=0:defects.append(('marker_name_not_horizontal',name.get('rotation')))
        for kind,value in defects:found.append({'a':name['id'],'b':key,'type':kind,'kinds':['text','body'],'deviation':value})
    return found


def attach_port_names(objects):
    """Keep attribute ownership in the geometry model; use text scale, not page coordinates."""
    ports = {o['id'] for o in objects if o.get('component_type') == 'netport'}
    for obj in objects:
        if obj['kind'] == 'text' and obj.get('attribute_key') == 'Name' and obj.get('parent_id') in ports:
            b = obj['bbox']; size = min(b['maxX']-b['minX'], b['maxY']-b['minY'])
            obj.update(port_name=True, attachment_limit=max(10, 2*size))


def shift(obj, dx, dy):
    result = deepcopy(obj)
    for key in ('minX', 'maxX'):
        result['bbox'][key] += dx
    for key in ('minY', 'maxY'):
        result['bbox'][key] += dy
    result['x'] += dx
    result['y'] += dy
    return result


def text_plan(scene, selected=None, clearance=2, grid=5, max_shift=100):
    """Move visible attributes only; preserve anchors, text, size, rotation and nets."""
    if not (math.isfinite(clearance) and 0 <= clearance <= 20
            and math.isfinite(grid) and 1 <= grid <= 20
            and math.isfinite(max_shift) and grid <= max_shift <= 200):
        raise ValueError('Invalid text layout clearance/grid/max_shift')
    objects = deepcopy(scene['objects'])
    changes, unresolved = [], []
    selected = set(selected) if selected else None
    offsets = [(dx * grid, dy * grid)
               for dx in range(-int(max_shift // grid), int(max_shift // grid) + 1)
               for dy in range(-int(max_shift // grid), int(max_shift // grid) + 1)
               if 0 < math.hypot(dx * grid, dy * grid) <= max_shift]
    offsets.sort(key=lambda p: (math.hypot(*p), abs(p[0]), -p[1]))
    buffered=[shape(o).buffer(max(0,clearance-1e-6)) for o in objects]
    net_buffered=[shape(o).buffer(max(0,(min(clearance,.5) if o['kind']=='wire' else clearance)-1e-6)) for o in objects]
    for index, obj in enumerate(objects):
        if obj['kind'] != 'text' or obj.get('locked') or not obj.get('movable'):
            continue
        if selected is not None and obj['id'] not in selected and obj.get('parent_id') not in selected:
            continue
        others = [j for j in range(len(objects)) if j != index]
        areas = net_buffered if obj.get('net_label') else buffered
        obstacles = STRtree([areas[j] for j in others])

        def clear(item):
            return all(_label_on_edge(item, objects[others[i]])
                       for i in obstacles.query(shape(item), predicate='intersects'))

        parent = next((o for o in objects if o['id'] == obj.get('parent_id')), None)
        attached = lambda item: not item.get('port_name') or parent is not None and shape(item).distance(shape(parent)) <= item['attachment_limit']
        if clear(obj) and attached(obj):
            continue
        for dx, dy in offsets:
            candidate = shift(obj, dx, dy)
            if obj.get('net_label') and obj.get('attachment_segment'):
                segment = LineString(obj['attachment_segment'])
                # Both axes may move, but a NET name must remain associated
                # with its measured branch, even with a large max_shift.
                b = obj['bbox']; limit = max(10, min(b['maxX']-b['minX'], b['maxY']-b['minY']) * 2)
                if shape(candidate).distance(segment) > limit: continue
            if attached(candidate) and clear(candidate):
                objects[index] = candidate
                buffered[index]=shape(candidate).buffer(max(0,clearance-1e-6))
                net_buffered[index]=buffered[index]
                changes.append({'primitive_id': obj['id'], 'before': {'x': obj['x'], 'y': obj['y']},
                                'after': {'x': candidate['x'], 'y': candidate['y']}})
                break
        else:
            unresolved.append(obj['id'])
    return {'changes': changes, 'unresolved': unresolved, 'objects': objects,
            'remaining_conflicts': conflicts(objects, clearance), 'clearance': clearance}


def svg_preview(scene):
    """Measured envelopes, not a replacement for the EDA-rendered image."""
    objects = scene['objects']
    bounds = [shape(o).bounds for o in objects]
    x0 = min((b[0] for b in bounds), default=0) - 20
    y0 = min((b[1] for b in bounds), default=0) - 20
    x1 = max((b[2] for b in bounds), default=100) + 20
    y1 = max((b[3] for b in bounds), default=100) + 20
    bad = {c[k] for c in scene.get('conflicts', []) for k in ('a', 'b')}
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{x0} {-y1} {x1-x0} {y1-y0}" width="1200" height="700">',
             '<rect x="-100000" y="-100000" width="200000" height="200000" fill="white"/>']
    for o in objects:
        color = '#dc2626' if o['id'] in bad else {'text': '#4338ca', 'body': '#92400e'}.get(o['kind'], '#15803d')
        title = escape(f"{o['kind']} {o['id']} {o.get('text', '')}")
        if 'points' in o:
            points = ' '.join(f'{x},{-y}' for x, y in o['points'])
            parts.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="1"><title>{title}</title></polyline>')
        else:
            b = o['bbox']; w = b['maxX'] - b['minX']; h = b['maxY'] - b['minY']
            parts.append(f'<rect x="{b["minX"]}" y="{-b["maxY"]}" width="{w}" height="{h}" fill="{color}" fill-opacity=".08" stroke="{color}" stroke-width=".5"><title>{title}</title></rect>')
            if o.get('text'):
                parts.append(f'<text x="{b["minX"]}" y="{-b["minY"]-1}" font-family="sans-serif" font-size="{min(h*.8, 10)}" fill="{color}">{escape(o["text"])}</text>')
    return '\n'.join(parts + ['</svg>'])


def summary(scene):
    return {'state': 'needs_layout' if scene['conflicts'] else 'incomplete' if scene['warnings'] else 'clear',
            'fingerprint': scene['fingerprint'], 'counts': dict(Counter(o['kind'] for o in scene['objects'])),
            'conflict_count': len(scene['conflicts']), 'conflicts': scene['conflicts'][:30],
            'warnings': scene['warnings'],
            **({'budget': scene['budget']} if 'budget' in scene else {}),
            'coverage': 'Measured bodies, visible text and wire/pin geometry; not electrical verification'}
