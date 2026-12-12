from types import SimpleNamespace
from unittest.mock import AsyncMock
import json
import pytest
from exiaor_eda_mcp import marker_layout


def source(visible=False):
    return '|\n'.join(json.dumps({'type':kind,'id':pid})+'||'+json.dumps(props) for kind,pid,props in [
        ('WIRE','wire',{}),('ATTR','net',{'parentId':'wire','key':'NET','value':'RTC_VBAT','valueVisible':visible,'keyVisible':False})])+'|\n'


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', ['visible','flag','policy'])
async def test_ports_only_marker_preflight_refuses_bad_expression_before_write(bad):
    host=SimpleNamespace(check_target=AsyncMock(),capture=AsyncMock(),api=AsyncMock(),
        store=SimpleNamespace(operation_receipt=lambda key:None))
    saved={'document':{'id':'d','project_id':'p'},'geometry':{'unresolved':[]},
        'network_expression':'ports_only' if bad!='policy' else 'typo',
        'before':{'source':source(bad=='visible')},
        'components':[{'PrimitiveId':'marker','ComponentType':'netflag' if bad=='flag' else 'netport'}]}
    with pytest.raises(ValueError,match='[Pp]ort|network_expression'):
        await marker_layout.apply(host,{'document_id':'d','project_id':'p','plan_id':'plan'},saved)
    host.api.assert_not_awaited()
    host.capture.assert_not_awaited()


def test_marker_network_expression_audit_keeps_precise_wire_evidence():
    audit=marker_layout.network_expression_review(source(True),[{'PrimitiveId':'flag','ComponentType':'netflag'}])
    assert audit['state']=='violations_found'
    assert audit['wire_net_displays'][0]['attribute_id']=='net'
    assert audit['wire_net_displays'][0]['value']=='RTC_VBAT'
    assert audit['netflags']==['flag']


@pytest.mark.parametrize('native', [[],[{'PrimitiveId':'phantom','ComponentType':'netport'}]])
def test_marker_ports_policy_rejects_incomplete_native_component_coverage(native):
    raw=source(False)+'{"type":"COMPONENT","id":"old-flag"}||{"x":0,"y":0}|\n'
    audit=marker_layout.network_expression_review(raw,native)
    assert audit['state']=='violations_found'
    assert audit['native_coverage_verified'] is False


def test_marker_ports_policy_accepts_complete_native_port_coverage():
    raw=source(False)+'{"type":"COMPONENT","id":"port"}||{"x":0,"y":0}|\n'+json.dumps({'type':'ATTR','id':'name'})+'||'+json.dumps({'parentId':'port','key':'Name','value':'RTC_VBAT'})+'|\n'
    audit=marker_layout.network_expression_review(raw,[{'PrimitiveId':'port','ComponentType':'netport','Net':'RTC_VBAT'}])
    assert audit['state']=='clear'
    assert audit['native_coverage_verified'] is True


def test_hidden_named_wire_without_actual_port_is_not_persistent_ports_only():
    audit=marker_layout.network_expression_review(source(False),[])
    assert audit['native_coverage_verified'] is True
    assert audit['wire_net_displays']==[]
    assert audit['state']=='violations_found'
    assert audit['unported_wire_nets']==[{'attribute_id':'net','wire_id':'wire','value':'RTC_VBAT'}]


def test_unrelated_or_mismatched_port_name_does_not_cover_named_wire():
    raw=source(False)+'{"type":"COMPONENT","id":"port"}||{}|\n'+json.dumps({'type':'ATTR','id':'name'})+'||'+json.dumps({'parentId':'port','key':'Name','value':'OTHER'})+'|\n'
    audit=marker_layout.network_expression_review(raw,[{'PrimitiveId':'port','ComponentType':'netport','Net':'RTC_VBAT'}])
    assert audit['state']=='violations_found' and len(audit['unported_wire_nets'])==1


@pytest.mark.parametrize('name',['','$1N34'])
def test_empty_and_native_automatic_nodes_do_not_require_boundary_ports(name):
    raw=source(False).replace('RTC_VBAT',name)
    audit=marker_layout.network_expression_review(raw,[])
    assert audit['state']=='clear' and audit['unported_wire_nets']==[]
