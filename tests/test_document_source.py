from exiaor_eda_mcp.document_source import parse_source
from exiaor_eda_mcp.document_source import content_fingerprint
from exiaor_eda_mcp.document_source import component_content
import json


def test_native_records_preserve_geometry_and_attribute_pipes():
    source = '''{"type":"COMPONENT","id":"r1"}||{"positionX":10,"positionY":20}|
{"type":"ATTR","id":"a1"}||{"parentId":"r1","key":"Name","value":"a||b|c"}|
{"type":"WIRE","id":"w1"}||{"dots":[[0,0,10,0]]}|'''
    result = parse_source(source, {'id': 'sheet'}, 'sch')
    assert result['component'][0]['properties']['positionX'] == 10
    assert result['component'][0]['attributes']['Name'] == 'a||b|c'
    assert result['wire'][0]['properties']['dots'] == [[0,0,10,0]]
    assert result['warnings'] == []


def test_export_clock_is_not_a_document_edit():
    source = '{"type":"DOCHEAD"}||{"uuid":"sheet","docType":"SCH_PAGE","updateTime":1}|\n{"type":"COMPONENT","id":"r1"}||{"x":10,"y":20}|'
    first = parse_source(source, {'id': 'sheet'}, 'sch')
    second = parse_source(source.replace('"updateTime":1', '"updateTime":2'), {'id': 'sheet'}, 'sch')
    moved = parse_source(source.replace('"x":10', '"x":11'), {'id': 'sheet'}, 'sch')
    assert content_fingerprint(first) == content_fingerprint(second)
    assert content_fingerprint(first) != content_fingerprint(moved)


def test_v4_footprint_display_cache_is_not_persisted_identity_or_geometry():
    props={'x':1,'y':2,'attrs':{'FootprintName':json.dumps(dict(name='C1206',source='',uuid='a'*16))}}
    def snapshot(p):return {'records':[{'type':'COMPONENT','id':'cap','properties':p}]}
    blank={**props,'attrs':{'FootprintName':json.dumps(dict(name='',source='',uuid='a'*16))}}
    changed={**props,'attrs':{'FootprintName':json.dumps(dict(name='C1206',source='',uuid='b'*16))}}
    assert content_fingerprint(snapshot(props))==content_fingerprint(snapshot(blank))
    assert content_fingerprint(snapshot(props))!=content_fingerprint(snapshot(changed))
    assert content_fingerprint(snapshot(props))!=content_fingerprint(snapshot({**blank,'x':2}))
    assert json.loads(props['attrs']['FootprintName'])['name']=='C1206'


def test_unknown_or_malformed_footprint_cache_is_not_normalized():
    for value in ['not-json',json.dumps(dict(name='x',source='',uuid='invalid')),
                  json.dumps(dict(name='x',source='',uuid='a'*16,geometry='unknown'))]:
        props={'attrs':{'FootprintName':value}}
        assert component_content(props)==props


def test_project_export_omits_only_proven_editor_caches_and_empty_defaults():
    attrs={'Device':'a'*16,'Footprint':'b'*16}
    props={'x':1,'attrs':{'Devices':'[]','Footprints':'[]','Symbols':'[]','pinClass':{},'differentialPairClass':{},'isSwitchClose':False,
                          'DeviceName':json.dumps(dict(uuid='a'*16,source='',name='MPN')),
                          'FootprintName':json.dumps(dict(uuid='b'*16,source='',name='C0603'))}}
    assert component_content(props,attrs)=={'x':1}
    mismatched={**attrs,'Device':'c'*16}
    assert 'DeviceName' in component_content(props,mismatched)['attrs']
    meaningful={'x':1,'attrs':{'pinClass':{'1':'POWER'},'isSwitchClose':True,'Devices':'["alternate"]','unknown':'keep'}}
    assert component_content(meaningful,attrs)==meaningful
    assert component_content({'x':1,'attrs':{'DeviceName':None,'FootprintName':None}},attrs)=={'x':1}
    assert component_content({'x':1,'attrs':{'FootprintName':json.dumps(dict(name='C0603',uuid='b'*16))}},attrs)=={'x':1}
