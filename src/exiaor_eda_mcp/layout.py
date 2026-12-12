"""Deterministic placement using measured envelopes, not nominal symbol centres."""
from copy import deepcopy
import math
import re

from shapely.geometry import box, Point
from shapely.ops import unary_union

from .visual import shape, valid_box


def units_from_scene(scene, components, selected=None, escape=20):
    selected = set(selected or [c['PrimitiveId'] for c in components if c.get('ComponentType') == 'part'])
    by_id = {c['PrimitiveId']: c for c in components}
    if selected - by_id.keys():
        raise ValueError('Requested layout component IDs are absent')
    objects = scene['objects']
    wires = [shape(o) for o in objects if o['kind'] == 'wire']
    units, fixed = [], []
    for key in sorted(selected):
        c = by_id[key]
        children = [o for o in objects if o['id'] == key or o.get('parent_id') == key]
        reasons = []
        if c.get('ComponentType') != 'part':
            reasons.append('Only ordinary devices can move in this stage')
        if not any(o['id'] == key and o['kind'] == 'body' for o in children):
            raise ValueError(f'Measured body absent: {key}')
        if c.get('LayoutLocked') or any(o.get('locked') for o in children):
            reasons.append('Locked device or visible attribute')
        envelope = unary_union([shape(o) for o in children]).envelope
        if any(envelope.intersects(w) for w in wires):
            reasons.append('Wire intersects device envelope; needs coordinated routing')
        pins = [Point(o['points'][0]) for o in children if o['kind'] == 'pin']
        if any(pin.distance(shape(other)) < 1e-6 for pin in pins for other in objects
               if other['kind'] == 'pin' and other.get('parent_id') != key):
            reasons.append('Pin touches another device; needs connectivity review')
        if reasons:
            fixed.append({'primitive_id': key, 'reasons': reasons})
            continue
        if not all(isinstance(c.get(k), (int, float)) and math.isfinite(c[k]) for k in ('X', 'Y')):
            raise ValueError(f'Component anchor missing: {key}')
        units.append({'id': key, 'x': c['X'], 'y': c['Y'], 'bounds': list(envelope.buffer(escape).bounds),
                      'object_ids': [o['id'] for o in children], 'designator': c.get('Designator')})
    return units, fixed


def pack(scene, components, region, selected=None, gap=20, escape=20, grid=5, columns=5):
    if not valid_box(region) or region['maxX'] <= region['minX'] or region['maxY'] <= region['minY']:
        raise ValueError('An explicit nonempty layout region in API coordinates is required')
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (gap, escape, grid)) or gap < 0 or escape < 0 or grid < 1:
        raise ValueError('Invalid gap/escape/grid')
    if not isinstance(columns, int) or not 1 <= columns <= 100:
        raise ValueError('columns must be 1–100')
    units, fixed = units_from_scene(scene, components, selected, escape)
    moving_ids = {key for u in units for key in u['object_ids']}
    obstacles = [shape(o) for o in scene['objects'] if o['id'] not in moving_ids]
    placed, changes, unresolved = [], [], []
    # Natural reference order and a shared row baseline make the result easier to read.
    def reference_key(u):
        return tuple((1,int(t)) if t.isdigit() else (0,t.casefold())
                     for t in re.split(r'(\d+)', u.get('designator') or u['id']))
    units.sort(key=reference_key)
    ascent = max((u['bounds'][3]-u['y'] for u in units), default=0)
    descent = max((u['y']-u['bounds'][1] for u in units), default=0)
    row_span = ascent + descent + grid
    x, top = region['minX'], region['maxY']
    row_height, col = 0, 0
    for u in units:
        left, bottom, right, upper = u['bounds']; width, height = right-left, upper-bottom
        found = None
        # Search obstacle edges instead of testing every grid cell across a large page.
        attempts = 0
        while top-height >= region['minY'] and attempts < 2000:
            attempts += 1
            if col >= columns or x+width > region['maxX']:
                x = region['minX']; top -= max(row_height + gap, grid); row_height = 0; col = 0
                continue
            dx = math.ceil((x-left)/grid)*grid
            dy = math.floor((top-ascent-u['y'])/grid)*grid
            candidate = box(left+dx, bottom+dy, right+dx, upper+dy)
            if not box(region['minX'], region['minY'], region['maxX'], region['maxY']).covers(candidate):
                if width > region['maxX']-region['minX'] or height > region['maxY']-region['minY']:
                    break
                x = region['maxX']; continue
            hits = [o for o in obstacles + placed if candidate.distance(o) < gap-1e-6 or candidate.intersection(o).area > .001]
            if hits:
                x = max(o.bounds[2] for o in hits) + gap
                row_height = max(row_height, row_span)
                continue
            found = (dx, dy, candidate); break
        if found is None:
            unresolved.append({'primitive_id': u['id'], 'reason': 'No room inside the requested region'})
            # Partial results are preview-only: no apply is allowed if a unit cannot fit.
            continue
        dx, dy, candidate = found
        placed.append(candidate); col += 1; row_height = max(row_height, row_span)
        x = candidate.bounds[2] + gap
        changes.append({'primitive_id': u['id'], 'before': {'x': u['x'], 'y': u['y']},
                        'after': {'x': u['x']+dx, 'y': u['y']+dy}, 'delta': [dx, dy],
                        'envelope': list(candidate.bounds), 'object_ids': u['object_ids']})
    if fixed:
        unresolved += [{'primitive_id': f['primitive_id'], 'reason': '; '.join(f['reasons'])} for f in fixed]
    translated = deepcopy(scene['objects'])
    for c in changes:
        for o in translated:
            if o['id'] not in c['object_ids']:
                continue
            dx, dy = c['delta']
            if 'points' in o:
                o['points'] = [[px+dx, py+dy] for px, py in o['points']]
            else:
                for k in ('minX', 'maxX'): o['bbox'][k] += dx
                for k in ('minY', 'maxY'): o['bbox'][k] += dy
            if 'x' in o: o['x'] += dx
            if 'y' in o: o['y'] += dy
    return {'state': 'partial' if unresolved else 'planned', 'changes': changes, 'fixed': fixed,
            'unresolved': unresolved, 'objects': translated, 'region': region,
            'rules': {'gap': gap, 'escape': escape, 'grid': grid, 'columns': columns},
            'scope': 'Measured envelopes of unconnected ordinary devices. Connected devices remain fixed.'}
