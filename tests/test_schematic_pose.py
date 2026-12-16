"""Check native pose geometry and the preflight/write boundary with synthetic pages."""
import itertools
import json
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp import schematic_pose as pose, schematic_pose_job as jobs
from exiaor_eda_mcp.document_source import content_fingerprint, parse_source
from exiaor_eda_mcp.store import Store


DOC = dict(id='page', type=1, project_id='project', tab_id='page@project')
PARAMS = dict(session='s', project_id='project', document_id='page', _client={'id':'caller'})
MOVE = dict(primitive_id='a', x=150, y=130, rotation=90, mirror=True)
PROOF = dict(embedded_ids=['a', 'b'], project_digest='project', binding_digest='parts',
             pin_count=4, wire_count=2)


def sheet():
    lines, components, pins, wires = [], [], {}, []
    def add(kind, ident, **props):
        lines.append(json.dumps(dict(type=kind, id=ident, ticket=len(lines)+1)) + '||' + json.dumps(props))
    add('DOCHEAD', None, docType='SCH_PAGE', uuid='page')
    for pid, x in [('a', 200), ('b', 360)]:
        add('COMPONENT', pid, x=x, y=-100, rotation=0, isMirror=False)
        add('ATTR', pid+'-ref', parentId=pid, key='Designator', value=pid, x=x, y=-125)
        components.append(dict(PrimitiveId=pid, ComponentType='part', X=x, Y=100, Rotation=0,
                               Mirror=False, Designator=pid))
        pins[pid] = [dict(PrimitiveId=pid+str(i), PinNumber=str(i), X=x, Y=y, Rotation=270, PinLength=10)
                     for i, y in [(1, 100), (2, 50)]]
    for wid, y in [('one', 100), ('two', 50)]:
        add('WIRE', wid, zIndex=y)
        add('LINE', wid+'-edge', startX=200, startY=-y, endX=360, endY=-y, lineGroup=wid, strokeWidth=1)
        add('ATTR', wid+'-net', key='NET', value=wid, valueVisible=True, parentId=wid, x=280, y=-y)
        wires.append(dict(PrimitiveId=wid, Net=wid, Line=[200, y, 360, y]))
    add('TEXT', 'note', value='unchanged', x=100, y=-200)
    return snapshot('|\n'.join(lines)), components, pins, wires


def snapshot(source):
    page = parse_source(source, DOC, 'sch')
    page['fingerprint'] = content_fingerprint(page)
    return page


@pytest.mark.parametrize('old_r,old_m,new_r,new_m', list(itertools.product(range(0, 360, 90), [True, False],
                                                                   range(0, 360, 90), [True, False])))
def test_pin_pose_is_invertible_for_every_orthogonal_pose(old_r, old_m, new_r, new_m):
    a = pose._pose(170, -10, old_r, old_m)
    b = pose._pose(-100, 35, new_r, new_m)
    pin = dict(X=25, Y=90, Rotation=90, PinNumber='1', NoConnected=False)
    assert pose._move_pin(pose._move_pin(pin, a, b), b, a) == pin


def test_combined_transform_keeps_terminals_and_metadata():
    before, parts, pins, wires = sheet()
    result = pose.build(before, parts, pins, wires, PROOF, [MOVE], 'chains')
    candidate, preview, target, fp = result
    assert pose.build(before, parts, pins, wires, PROOF, [MOVE], 'chains') == result
    after = snapshot(candidate)
    assert after['fingerprint'] == fp != before['fingerprint']
    assert [m['after'] for m in preview['pin_moves']] == [[150, 130], [100, 130]]
    assert len(preview['wires']) == 2 and preview['added_line_ids']
    assert target['terminals'] == pose._contacts(before, pins)
    assert after['text'] == before['text']
    assert [r['properties']['value'] for r in after['attr']] == ['a', 'b', 'one', 'two']
    assert after['attr'][0]['properties']['x'] == 150 and after['attr'][0]['properties']['y'] == -155
    assert all(r['properties']['strokeWidth'] == 1 for r in after['line'])
    assert sheet() == (before, parts, pins, wires)


@pytest.mark.parametrize('change', [
    dict(rotation=45), dict(mirror=1), dict(x=False), dict(y=float('inf')),
    dict(x=360, y=100), dict(x=200), dict(value='U1'),
])
def test_invalid_or_shorting_transforms_fail_before_write(change):
    with pytest.raises(ValueError):
        pose.build(*sheet(), PROOF, [dict(primitive_id='a', **change)], 'chains')


def test_one_use_preview_must_be_bound_to_the_specific_owner_window_and_page(tmp_path):
    store = Store(tmp_path)
    service = SimpleNamespace(store=store, extensions={'s':dict(transport='official-cli', instance_id='window')})
    try:
        key = store.save('schematic-component-pose', dict(workflow='component-pose',
                         identity=jobs._identity(service, PARAMS), fingerprint='a'*64))
        p = {**PARAMS, 'plan_id':key}
        assert jobs._load(service, p)['fingerprint'] == 'a'*64
        for mismatch in ({'_client': {'id':'someone'}}, {'document_id':'new'}, {'project_id':'elsewhere'},
                         {'expected_fingerprint':'b'*64}):
            with pytest.raises(ValueError):
                jobs._load(service, {**p, **mismatch})
        store.operation_receipt('component-pose:'+key, dict(state='attempting'))
        with pytest.raises(ValueError, match='already attempted'):
            jobs._load(service, p)
    finally:
        store.db.close()
