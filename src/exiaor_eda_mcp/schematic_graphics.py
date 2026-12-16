"""Reproducible changes to independent, non-electrical schematic graphics."""
from copy import deepcopy
import json

from .document_source import content_fingerprint, parse_source
from .mcp_models import GraphicEdit, payload
from .schematic_fonts import font_units
from .schematic_pose import _angle, _number
from .source_handoff import _hydrate, _replace, _text
from .store import fingerprint
from .text_patch import source_records

TYPES = {'rectangle': ('RECT', 'Rectangle'), 'circle': ('CIRCLE', 'Circle'), 'arc': ('ARC', 'Arc'),
         'polyline': ('POLY', 'Polygon'), 'text': ('TEXT', 'Text')}
COMMON = {'color', 'line_width', 'fill'}
FIELDS = {'rectangle': COMMON | {'x', 'y', 'width', 'height', 'radius', 'rotation'},
          'circle': COMMON | {'x', 'y', 'radius'}, 'arc': COMMON | {'points'},
          'polyline': COMMON | {'points'},
          'text': {'x', 'y', 'text', 'rotation', 'font_size', 'bold', 'italic', 'underline', 'color'}}
REQUIRED = {'rectangle': {'x', 'y', 'width', 'height'}, 'circle': {'x', 'y', 'radius'},
            'arc': {'points'}, 'polyline': {'points'}, 'text': {'x', 'y', 'text'}}


def _positive(value):
    if _number(value) <= 0:
        raise ValueError('Expected a positive dimension')
    return _number(value)


def _new(kind, z):
    if kind == 'text':
        return dict(rotation=0, color=None, fontFamily=None, fontSize=int(font_units()), fontWeight=False,
                    italic=False, underline=False, align='LEFT_BOTTOM', fillColor=None, zIndex=z)
    data = dict(strokeColor=None, strokeStyle=None, fillColor=None, strokeWidth=None, fillStyle=None, zIndex=z)
    if kind in ('rectangle', 'circle'):
        data['text'] = dict(x=0, y=0, align=None, zIndex=None, locked=None, groupId=None, fillColor=None,
                            strikeout=None, color=None, italic=None, fontSize=None, rotation=0, underline=None,
                            fontFamily=None, fontWeight=None, lineHeight=None)
    if kind == 'rectangle':
        data.update(locked=False, rotation=0, radiusX=0, radiusY=0)
    if kind == 'polyline':
        data.update(startShape=None, endShape=None)
    return data


def _modify(kind, props, patch):
    if 'rotation' in patch:
        props['rotation'] = _angle(patch['rotation'])
    if kind == 'text':
        for key, field in (('text', 'value'), ('bold', 'fontWeight'), ('italic', 'italic'),
                           ('underline', 'underline'), ('color', 'color')):
            if key in patch:
                props[field] = patch[key]
        if 'color' in patch:
            props['fillColor'] = patch['color']
        if 'font_size' in patch:
            props['fontSize'] = _number(font_units(patch['font_size']))
        if 'text' in patch and (not patch['text'].strip() or any(ord(c) < 32 and c not in '\n\t' for c in patch['text'])):
            raise ValueError('Use nonempty drawing text without control characters')
        if 'x' in patch:
            props['x'] = _number(patch['x'])
        if 'y' in patch:
            props['y'] = -_number(patch['y'])
        return
    if 'color' in patch:
        props['strokeColor'] = patch['color']
    if 'line_width' in patch:
        props['strokeWidth'] = _positive(patch['line_width'])
    if 'fill' in patch:
        props['fillColor'] = None if patch['fill'] == 'none' else patch['fill']
    if kind == 'rectangle':
        x = _number(patch.get('x', props.get('dotX1')))
        y = _number(patch['y']) if 'y' in patch else -_number(props.get('dotY1'))
        width = _positive(patch['width'] if 'width' in patch else props['dotX2'] - props['dotX1'])
        height = _positive(patch['height'] if 'height' in patch else props['dotY2'] - props['dotY1'])
        radius = _number(patch.get('radius', props['radiusX']))
        if not 0 <= radius <= min(width, height) / 2 or props['radiusX'] != props['radiusY']:
            raise ValueError('Invalid or asymmetric corner radius')
        props.update(dotX1=x, dotY1=-y, dotX2=_number(x + width), dotY2=_number(height - y),
                     radiusX=radius, radiusY=radius)
    if kind == 'circle':
        if 'x' in patch:
            props['centerX'] = _number(patch['x'])
        if 'y' in patch:
            props['centerY'] = -_number(patch['y'])
        if 'radius' in patch:
            props['radius'] = _positive(patch['radius'])
    if 'points' in patch:
        points = [(_number(x), -_number(y)) for x, y in patch['points']]
        if any(a == b for a, b in zip(points, points[1:])):
            raise ValueError('Repeated consecutive vertices')
        if kind == 'arc':
            if len(points) != 3:
                raise ValueError('Arc requires start, reference and end')
            (x, y), (rx, ry), (ex, ey) = points
            if abs((rx - x) * (ey - y) - (ry - y) * (ex - x)) < 1e-8:
                raise ValueError('Collinear arc')
            props.update(startX=x, startY=y, referX=rx, referY=ry, endX=ex, endY=ey)
        else:
            props['points'] = [dict(x=x, y=y) for x, y in points]


def _guard(rows, document):
    heads = [r['properties'] for r in rows if r['key'][0] == 'DOCHEAD']
    if len(heads) != 1 or heads[0].get('uuid') != document or heads[0].get('docType') != 'SCH_PAGE':
        raise ValueError('Expected the specified native schematic page')
    ids = [row['key'][1] for row in rows if row['key'][1] is not None]
    if len(set(ids)) != len(ids):
        raise ValueError('Ambiguous source identity')
    if any(r['key'][0] == 'ATTR' and r['properties'].get('key') == 'NET'
           and r['properties'].get('value') and r['properties'].get('valueVisible') is False for r in rows):
        raise ValueError('Reload could expose a hidden wire name. No source change was made')


def build(snapshot, components, proof, changes):
    if not isinstance(changes, list) or not 1 <= len(changes) <= 100:
        raise ValueError('Specify 1..100 graphic edits')
    source, _ = _hydrate(snapshot['source'], components, proof['embedded_ids'])
    rows = source_records(source)
    _guard(rows, snapshot['document']['id'])
    ticket = max(row['header'].get('ticket', 0) for row in rows)
    z = max([0] + [r['properties']['zIndex'] for r in rows if type(r['properties'].get('zIndex')) is int])
    existing = {row['key'][1]: row for row in rows}
    parents = {row['properties'].get('parentId') for row in rows}
    changes = [payload(GraphicEdit.model_validate(change)) for change in changes]
    touched, removed, operations = set(), set(), []
    for index, change in enumerate(changes):
        patch = dict(change)
        action, kind = patch.pop('action'), patch.pop('kind')
        key = patch.pop('primitive_id', None)
        native = TYPES[kind][0]
        if patch.keys() - FIELDS[kind] or (action == 'delete' and patch) or (action == 'update' and not patch):
            raise ValueError('Only supply fields for the specific graphic and action')
        before = None
        if action == 'create':
            if key or REQUIRED[kind] - patch.keys():
                raise ValueError('Creation requires complete geometry and no primitive_id')
            key = fingerprint([snapshot['fingerprint'], index, change])[:16]
            if key in existing:
                raise ValueError('Generated ID already exists')
            z += 1
            ticket += 1
            header = dict(type=native, ticket=ticket, id=key)
            row = dict(key=(native, key), header=header, header_text=json.dumps(header, separators=(',', ':')),
                       properties=_new(kind, z))
            rows.append(row)
        else:
            row = existing.get(key)
            if not key or not row or row['key'][0] != native:
                raise ValueError('The exact graphic type and primitive_id must exist')
            before = deepcopy(row['properties'])
            if (key in parents or any(before.get(k) for k in ('locked', 'parentId', 'groupId', 'bindSchematicPageUuid'))
                    or (before.get('text') or {}).get('value')):
                raise ValueError('Only independent, unlocked graphics may be changed')
        if key in touched:
            raise ValueError('Edit each graphic once')
        touched.add(key)
        if action == 'delete':
            removed.add(key)
            after = None
        else:
            _modify(kind, row['properties'], patch)
            after = row['properties']
            if before == after:
                raise ValueError('Unchanged graphic edit')
            _replace(row)
        operations.append(dict(primitive_id=key, kind=kind, action=action, before=before, after=after))
    result = _text([row for row in rows if row['key'][1] not in removed])
    source_records(result)
    return result, operations, content_fingerprint(parse_source(result, snapshot['document'], 'sch'))
