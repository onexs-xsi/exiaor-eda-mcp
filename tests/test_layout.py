import pytest
from shapely.geometry import box

from exiaor_eda_mcp.layout import pack
from exiaor_eda_mcp.layout_workflows import translated_properties


def fixture():
    objects, components = [], []
    for n in range(3):
        key = f'c{n}'
        components.append({'PrimitiveId': key, 'ComponentType': 'part', 'X': 0, 'Y': 0})
        objects.extend([
            {'id': key, 'kind': 'body', 'bbox': {'minX': -10, 'minY': -5, 'maxX': 10, 'maxY': 5}},
            {'id': key+'text', 'parent_id': key, 'kind': 'text', 'text': 'Long device parameters',
             'bbox': {'minX': -10, 'minY': 10, 'maxX': 150 if n == 0 else 30, 'maxY': 20}},
        ])
    return {'objects': objects}, components


def test_variable_envelopes_fit_region_without_overlap_and_are_deterministic():
    scene, components = fixture()
    region = dict(minX=100, minY=100, maxX=600, maxY=500)
    result = pack(scene, components, region, columns=2)
    assert result['state'] == 'planned' and len(result['changes']) == 3
    envelopes = [box(*c['envelope']) for c in result['changes']]
    assert all(box(100,100,600,500).covers(e) for e in envelopes)
    assert all(a.distance(b) >= 20 for i,a in enumerate(envelopes) for b in envelopes[i+1:])
    assert result == pack(scene, components, region, columns=2)


def test_locked_and_connected_devices_remain_fixed_and_do_not_offer_applyable_plan():
    scene, components = fixture()
    scene['objects'][0]['locked'] = True
    scene['objects'].append({'id': 'wire', 'kind': 'wire', 'points': [[0,0], [100,0]]})
    result = pack(scene, components, dict(minX=100,minY=100,maxX=600,maxY=500))
    assert result['state'] == 'partial' and not result['changes']
    assert len(result['fixed']) == 3


def test_small_region_reports_unplaced_devices_without_claiming_success():
    scene, components = fixture()
    result = pack(scene, components, dict(minX=0,minY=0,maxX=10,maxY=10))
    assert result['state'] == 'partial' and len(result['unresolved']) == 3


def test_source_translation_preserves_metadata_and_moves_hidden_attributes():
    snapshot = {'records': [
        {'type':'COMPONENT','id':'c','properties':{'x':10,'y':-20,'partId':'part'}},
        {'type':'ATTR','id':'hidden','properties':{'parentId':'c','x':10,'y':-30,'value':'C1523','valueVisible':False}},
        {'type':'WIRE','id':'w','properties':{'net':'GND'}},
    ]}
    rows = translated_properties(snapshot, [{'primitive_id':'c','delta':[100,50]}])
    assert rows[('COMPONENT','c')] == {'x':110,'y':-70,'partId':'part'}
    assert rows[('ATTR','hidden')]['y'] == -80
    assert rows[('ATTR','hidden')]['value'] == 'C1523'
    assert rows[('WIRE','w')] == {'net':'GND'}
    assert snapshot['records'][0]['properties']['x'] == 10
