import json

import pytest

from exiaor_eda_mcp import schematic_graphics as graphics
from exiaor_eda_mcp import schematic_graphics_job as jobs
from exiaor_eda_mcp.document_source import parse_source, content_fingerprint
from exiaor_eda_mcp.text_patch import source_records

ADD = [dict(action='create', **item) for item in [
    dict(kind='rectangle', x=10, y=50, width=30, height=20, radius=2, fill='#FEFEFE'),
    dict(kind='circle', x=40, y=60, radius=8),
    dict(kind='arc', points=[[0, 0], [1, 2], [2, 0]]),
    dict(kind='polyline', points=[[4, 3], [5, 9], [0, 0]]),
    dict(kind='text', x=1, y=30, text='表头', color='#112233', font_size=2, bold=True),
]]
PROOF = {'embedded_ids': []}
BASE = ('{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"page"}|\n'
        '{"type":"OTHER","id":"o","ticket":2}||{"unknown":[1,2],"zIndex":4}|\n')


def snapshot(source=BASE):
    data = parse_source(source, {'id': 'page'}, 'sch')
    return {**data, 'fingerprint': content_fingerprint(data)}


def test_reviewed_graphics_create_update_delete_and_preserve_records():
    source, actions, digest = graphics.build(snapshot(), [], PROOF, ADD)
    assert (source, actions, digest) == graphics.build(snapshot(), [], PROOF, ADD)
    assert source.startswith(BASE)
    assert len(set(op['primitive_id'] for op in actions)) == 5
    rect, circle, arc, line, text = [op['after'] for op in actions]
    assert rect['dotY1'] == -50 and rect['dotY2'] == -30 and rect['fillColor'] == '#FEFEFE'
    assert circle['centerY'] == -60 and arc['referY'] == -2
    assert [pt['y'] for pt in line['points']] == [-3, -9, 0]
    assert text['fontSize'] == 10 and text['value'] == '表头' and text['y'] == -30
    updates = [dict(kind=row['kind'], action='update', primitive_id=row['primitive_id'], color='#BBAA11')
               for row in actions]
    next_source, changes, next_digest = graphics.build(snapshot(source), [], PROOF, updates)
    assert next_digest != digest
    assert all(c['after'].get('color', c['after'].get('strokeColor')) == '#BBAA11' for c in changes)
    deletes = [dict(kind=row['kind'], action='delete', primitive_id=row['primitive_id']) for row in actions]
    final, _, digest = graphics.build(snapshot(next_source), [], PROOF, deletes)
    assert source_records(final) == source_records(BASE)
    assert digest == snapshot()['fingerprint']


@pytest.mark.parametrize('operation', [
    dict(kind='text', action='create', text='hi'),
    dict(kind='text', action='update', primitive_id='o', x=20),
    dict(kind='rectangle', action='create', width=0, height=1, x=1, y=2),
    dict(kind='circle', action='create', x=1, y=1, radius=1, width=20),
    dict(kind='circle', action='create', x=1, y=1, radius=-1),
    dict(kind='arc', action='create', points=[[0, 0], [1, 1], [2, 2]]),
    dict(kind='polyline', action='create', points=[[0, 0], [0, 0]]),
    dict(kind='wire', action='delete', primitive_id='o'),
    dict(kind='text', action='delete', primitive_id='o', value='hi'),
    dict(kind='circle', action='delete', primitive_id='o', _client={}),
])
def test_invalid_shape_operations_refused(operation):
    with pytest.raises(ValueError):
        graphics.build(snapshot(), [], PROOF, [operation])


def test_locked_attached_and_duplicate_targets_refused():
    source, actions, _ = graphics.build(snapshot(), [], PROOF, ADD[:1])
    key = actions[0]['primitive_id']
    delete = dict(kind='rectangle', action='delete', primitive_id=key)
    with pytest.raises(ValueError, match='once'):
        graphics.build(snapshot(source), [], PROOF, [delete] * 2)
    for test in (source.replace('"locked":false', '"locked":true'),
                 source + '{"type":"ATTR","id":"attached"}||' + json.dumps({'parentId': key}) + '|\n'):
        with pytest.raises(ValueError, match='independent'):
            graphics.build(snapshot(test), [], PROOF, [delete])


def test_only_derived_point_hashes_can_be_filled():
    source, _, wanted = graphics.build(snapshot(), [], PROOF, ADD)
    actual = source.replace('"x":4,"y":-3', '"x":4,"y":-3,"hashed":175')
    assert wanted != snapshot(actual)['fingerprint']
    assert snapshot(jobs._normalize(source, actual))['fingerprint'] == snapshot(actual)['fingerprint']
    tampered = actual.replace('"x":4,"y":-3', '"x":40,"y":-3')
    assert snapshot(jobs._normalize(source, tampered))['fingerprint'] != snapshot(tampered)['fingerprint']
