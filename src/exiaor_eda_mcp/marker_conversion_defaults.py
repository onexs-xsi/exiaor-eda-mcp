"""Prove editor serialization changes using an immutable backup and the reviewed bytes."""
from collections import Counter, defaultdict
from copy import deepcopy

from . import marker_conversion as conv
from .document_source import content_fingerprint, parse_source
from .schematic_replacement import _source_guard
from .store import fingerprint
from .text_patch import source_records


def _target(saved, backup, document):
    review = saved['review']
    if (backup['document'] != document or _source_guard(backup['source']) != review['guard']
            or backup['fingerprint'] != review['fingerprint'] or content_fingerprint(backup) != review['fingerprint']):
        raise ValueError('Marker conversion backup does not match the reviewed page')
    if 'repair' in review:
        from .marker_port_repair import render
        source = render(backup, source_records(backup['source']), review['joins'], review['tasks'])
        if (_source_guard(source) != review['target_guard']
                or content_fingerprint(parse_source(source, document, 'sch')) != review['target_fingerprint']):
            raise ValueError('Cannot authenticate reviewed junction and OUT port changes')
        return {r['key']:r for r in source_records(source)}, {}
    rows, groups, removed, labels, _, _, _ = conv._inputs(backup, saved['before'])
    tasks = deepcopy(review['tasks'])
    templates = {t['kind']: groups[t['template_id']] for t in tasks}
    for t in tasks:
        t.pop('split', None)
    # Pure serialization in memory. Neither this module nor the renderer can
    # dispatch to the editor. This also works for previews without a stored target.
    source = conv._render(rows, templates, tasks, removed, backup['fingerprint'])
    if (tasks != review['tasks'] or _source_guard(source) != review['target_guard']
            or content_fingerprint(parse_source(source, document, 'sch')) != review['target_fingerprint']):
        raise ValueError('Cannot authenticate the reviewed marker source from its backup')
    net_layers = {a['parentId']: a.get('zIndex') for row in rows if row['key'][0] == 'ATTR'
                  and (a := row['properties']).get('key') == 'NET' and a.get('value')
                  and labels[a['parentId']] == 1}
    return {r['key']: r for r in source_records(source)}, net_layers


def _empty_link(a):
    return (a.get('key') == 'Relevance' and a.get('value') == '[]'
            and all(a.get(k, False) is None for k in ('x', 'y', 'rotation', 'keyVisible', 'valueVisible')))


def _hidden_link(a, b, layer):
    z = a.get('zIndex')
    return (_empty_link(a) and type(z) is int and z > 1 and type(layer) is int and layer == z + 1
            and type(b.get('zIndex')) is int and b['zIndex'] == z - 1)


def _junction_layers(saved, expected, observed):
    """V4 numbers a joined wire's two hidden fields after its four segments.

    The reviewed bytes retain the original values for old receipts. Require
    the entire pair and the original port, never a general zIndex exemption.
    """
    review = saved['review']
    if 'repair' not in review:
        return {}
    before = saved['before']
    fields, lines = defaultdict(list), defaultdict(list)
    for key, row in expected.items():
        a = row['properties']
        if key[0] == 'ATTR':
            fields[a.get('parentId')].append(key)
        elif key[0] == 'LINE':
            lines[a.get('lineGroup')].append(a)
    changes = {}
    for junction in review['joins']:
        owner, name = junction['retain'], junction['net']
        keys = fields[owner]
        if all(fingerprint(expected[k]['properties']) == fingerprint(observed[k]['properties']) for k in keys):
            continue
        pair = {expected[k]['properties'].get('key'): k for k in keys}
        if (len(keys) != 2 or set(pair) != {'Relevance', 'NET'}
                or ('WIRE', owner) not in expected or ('WIRE', junction['remove']) in expected
                or before['attached'].get(owner) != junction['marker']
                or before['effective'].get(owner) != name or before['effective'].get(junction['remove']) != name
                or len(before['geometry']['lines'][owner]) != 1 or len(lines[owner]) != 4):
            raise ValueError('Missing reviewed junction or hidden attributes')
        point = tuple(junction['point'])
        ends = Counter((s[side+'X'], -s[side+'Y']) for s in lines[owner] for side in ('start', 'end'))
        original = Counter(tuple(segment[i:i+2]) for wire in (owner, junction['remove'])
                           for segment in before['geometry']['lines'][wire] for i in (0,2))
        if (len(original) != 4 or point in original or ends != original + Counter({point: 4})
                or any(sum((s[side+'X'], -s[side+'Y']) == point for side in ('start','end')) != 1
                       for s in lines[owner])):
            raise ValueError('Expected an explicit four-way junction')
        for offset, key in enumerate(('Relevance', 'NET'), start=1):
            identity = pair[key]
            a, b = expected[identity]['properties'], observed[identity]['properties']
            z = len(lines[owner]) + offset
            if (type(a.get('zIndex')) is not int or a['zIndex'] != 1 + offset
                    or type(b.get('zIndex')) is not int or b['zIndex'] != z
                    or fingerprint(dict(a, zIndex=z)) != fingerprint(b)):
                raise ValueError('Unverified or incomplete junction layer pair')
            if key == 'Relevance':
                if not _empty_link(a):
                    raise ValueError('Unexpected junction linkage')
            elif (not name or a.get('value') != name or a.get('valueVisible') is not False
                  or a.get('keyVisible') is not False):
                raise ValueError('Unexpected junction network display')
            changes[identity] = z
    return changes


def compare(saved, backup, page):
    expected, layers = _target(saved, backup, page['document'])
    observed = {r['key']: r for r in source_records(page['source'])}
    review = saved['review']
    if (observed.keys() != expected.keys() or content_fingerprint(page) != page['fingerprint']
            or _source_guard(page['source'])['source_head'] != review['target_guard']['source_head']):
        raise ValueError('Marker readback has different document or object identities')
    new = {t['primitive_id'] if 'repair' in review else t['marker_id'] for t in review['tasks']}
    split = {key for t in review['tasks'] for key in t.get('split', [])}
    junction_layers = _junction_layers(saved, expected, observed)
    counts = Counter()
    for key, row in expected.items():
        kind, uid = key
        if kind == 'DOCHEAD':
            continue
        left, right = dict(row['header']), dict(observed[key]['header'])
        for header in (left, right):
            header.pop('ticket', None)
        if fingerprint(left) != fingerprint(right):
            raise ValueError('Marker readback changed a record header')
        a, b = row['properties'], observed[key]['properties']
        owner = a.get('parentId')
        coordinates = ()
        if key in junction_layers:
            a['zIndex'] = junction_layers[key]
            counts['junction_attribute_layers'] += 1
        elif kind == 'ATTR' and owner in new:
            coordinates = ('x', 'y')
            if (a.get('key') in ('Name', 'Symbol', 'Global Net Name', 'Relevance')
                    and a.get('strikeout') is False and 'strikeout' not in b):
                del a['strikeout']
                counts['omitted_false_strikeout'] += 1
        elif kind == 'ATTR' and _hidden_link(a, b, layers.get(owner)):
            a['zIndex'] -= 1
            counts['hidden_wire_layers'] += 1
        elif kind == 'COMPONENT' and uid in new:
            coordinates = ('x', 'y')
        elif kind == 'LINE' and (uid in split or 'repair' in review):
            coordinates = ('startX', 'startY', 'endX', 'endY')
        for field in coordinates:
            if type(a.get(field)) is float and type(b.get(field)) is int and a[field] == b[field]:
                a[field] = b[field]
                counts['integral_coordinates'] += 1
        if fingerprint(a) != fingerprint(b):
            raise ValueError(f'Unverified marker source difference on {kind} {uid}')
    return dict(counts)
