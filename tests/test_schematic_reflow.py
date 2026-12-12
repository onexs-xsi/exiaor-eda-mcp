"""Native reflow readback must tolerate serialization without masking edits."""
from copy import deepcopy
import json

import pytest

from exiaor_eda_mcp.document_source import parse_source, content_fingerprint
from exiaor_eda_mcp.native_workflows import connectivity_signature
from exiaor_eda_mcp.schematic_reflow import verify_reflow


def fixture():
    document = {'id': 'page', 'project_id': 'project'}
    rows = [
        ({'type': 'DOCHEAD'}, {'uuid': 'page', 'docType': 'SCH_PAGE', 'updateTime': 1, 'version': '1', 'client': 'old'}),
        ({'type': 'COMPONENT', 'id': 'u1'}, {'x': 100.0, 'y': -200.0, 'locked': False, 'symbol': 'symbol'}),
        ({'type': 'ATTR', 'id': 'name'}, {'parentId': 'u1', 'key': 'Designator', 'value': 'U1', 'x': 110.0}),
        ({'type': 'WIRE', 'id': 'wire'}, {'net': 'VCC'}),
        ({'type': 'LINE', 'id': 'line'}, {'lineGroup': 'wire', 'startX': 100.0, 'startY': -200.0, 'endX': 120.0, 'endY': -200.0}),
    ]
    def source(items):
        return '|\n'.join(json.dumps(h) + '||' + json.dumps(p) for h, p in items) + '|\n'
    text = source(rows)
    pin = {'PinNumber': '1', 'PinName': 'VCC', 'X': 100, 'Y': 200, 'Rotation': 0, 'NoConnected': False}
    component = {'PrimitiveId': 'u1', 'ComponentType': 'part', 'Designator': 'U1', 'UniqueId': 'uid', 'SupplierId': 'C123', 'pins': [pin]}
    netlist = {'components': {'uid': {'props': {'Designator': 'U1'}, 'pinInfoMap': {'1': {'net': 'VCC'}}}}}
    before = {'devices': [deepcopy(component)], 'components_runtime': [deepcopy(component)]}
    before['devices'][0]['pins'][0].update(X=90, Y=180)
    plan = {'document': document, 'source': text, 'target_fingerprint': content_fingerprint(parse_source(text, document, 'sch')),
            'before': before, 'moves': {'u1': [10, 20]}, 'connectivity': connectivity_signature(netlist)}
    after = {'document': document, 'source': text, 'project_netlist': netlist, 'devices': [deepcopy(component)],
             'components_runtime': [deepcopy(component)]}
    return plan, after, rows, source


def test_native_integer_serialization_and_dochead_clocks_do_not_fail_reflow():
    plan, after, rows, source = fixture()
    rows[0][1].update(updateTime=2, version='2', client='new')
    rows[1][1].update(x=100, y=-200)
    rows[2][1]['x'] = 110
    after['source'] = source(rows)
    assert content_fingerprint(parse_source(after['source'], after['document'], 'sch')) != plan['target_fingerprint']
    assert verify_reflow(plan, after)['component_identity_preserved']


@pytest.mark.parametrize('row,field,value', [
    (0, 'uuid', 'another-page'), (0, 'docType', 'PCB'),
    (1, 'x', 100.0000001), (1, 'x', '100'), (1, 'locked', 0),
    (1, 'symbol', 'replacement'), (2, 'value', 'U2'),
    (3, 'net', 'GND'), (4, 'endX', 121),
])
def test_real_source_edits_are_rejected(row, field, value):
    plan, after, rows, source = fixture()
    rows[row][1][field] = value
    after['source'] = source(rows)
    with pytest.raises(ValueError, match='native source'):
        verify_reflow(plan, after)


def test_removed_or_regenerated_primitive_is_rejected():
    plan, after, rows, source = fixture()
    rows[4][0]['id'] = 'replacement-line'
    after['source'] = source(rows)
    with pytest.raises(ValueError, match='native source'):
        verify_reflow(plan, after)


def test_runtime_supplier_identity_is_verified_separately():
    plan, after, _, _ = fixture()
    after['components_runtime'][0]['SupplierId'] = 'C456'
    with pytest.raises(ValueError, match='manufacturing identity'):
        verify_reflow(plan, after)


def test_native_pin_readback_is_verified_separately():
    plan, after, _, _ = fixture()
    after['devices'][0]['pins'][0]['X'] += 10
    with pytest.raises(ValueError, match='Pin geometry'):
        verify_reflow(plan, after)


def test_wrong_target_document_is_rejected():
    plan, after, _, _ = fixture()
    after['document'] = {**after['document'], 'project_id': 'other'}
    with pytest.raises(ValueError, match='another page/project'):
        verify_reflow(plan, after)
