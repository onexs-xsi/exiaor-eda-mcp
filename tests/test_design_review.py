from copy import deepcopy
import pytest
from pydantic import ValidationError

from exiaor_eda_mcp.design_review import analyze, passive_value
from exiaor_eda_mcp.review_models import ReviewConstraints
from exiaor_eda_mcp.schematic_graph import build_graph, query_graph


def snapshot():
    rows=[('u','U1','DEVICE','',{'1':('VDD','SUPPLY'),'2':('EN','ENABLE'),'3':('GND','GND')}),
          ('r','R1','RESISTOR','10kΩ',{'1':('1','SUPPLY'),'2':('2','ENABLE')}),
          ('c','C1','CAPACITOR','100nF',{'1':('1','SUPPLY'),'2':('2','GND')})]
    result={'kind':'sch','document':{'id':'doc','project_id':'project'},'fingerprint':'baseline','records':[],
            'devices':[],'project_netlist':{'components':{}},'warnings':[]}
    for uid,ref,mpn,value,pins in rows:
        result['records'].append({'type':'COMPONENT','id':uid,'properties':{}})
        result['devices'].append({'PrimitiveId':uid,'UniqueId':uid,'Designator':ref,
                                  'pins':[{'PinNumber':n,'NoConnected':False} for n in pins]})
        result['project_netlist']['components'][uid]={'props':{'Designator':ref,'Manufacturer Part':mpn,'Value':value},
                                                     'pinInfoMap':{n:{'name':name,'net':net} for n,(name,net) in pins.items()}}
    return result


def rules(voltage=3.3):
    return {'rails':[{'net':'SUPPLY','voltage':voltage,'available_ma':600,'required_peak_ma':500,'source':'fixture supply spec'}],
            'pins':[{'ref':'U1','pin':'1','role':'power_input','min_voltage':3,'max_voltage':3.6,'source':'fixture device spec'}],
            'biases':[{'ref':'U1','pin':'2','rail':'SUPPLY','source':'fixture EN requirement'}],
            'decoupling':[{'ref':'U1','pin':'1','min_farad':1e-7,'source':'fixture capacitor requirement'}]}


def test_wrong_design_detected_even_when_actual_matches_assembly_intent():
    graph=build_graph(snapshot())
    # The same SUPPLY wiring would match an assembly plan regardless of its voltage.
    good=analyze(graph,rules());bad=analyze(graph,rules(5))
    assert good['state']=='no_findings_in_checked_rules'
    assert bad['state']=='needs_attention'
    assert next(f for f in bad['findings'] if f['rule']=='VOLTAGE_RANGE')['pin']=='1'
    assert bad['coverage']['pins_without_explicit_rules']>0


def test_missing_parameters_and_unsupported_values_never_pass():
    data=snapshot();data['project_netlist']['components']['c']['props']['Value']='unknown'
    constraints=rules();constraints['rails']=[]
    report=analyze(build_graph(data),constraints)
    assert report['state']=='incomplete'
    assert {'VOLTAGE_UNKNOWN','CAPACITANCE_UNKNOWN'}<={f['rule'] for f in report['findings']}
    assert analyze(build_graph(snapshot()),{})['state']=='incomplete'
    with pytest.raises(ValidationError):ReviewConstraints.model_validate({'rails':[{'net':'A','voltage':float('nan'),'source':'test'}]})


def test_bias_and_capacitor_constraints_alone_reject_disconnected_target():
    data=snapshot();data['project_netlist']['components']['u']['pinInfoMap']['2']['net']=''
    report=analyze(build_graph(data),{
        'biases':[{'ref':'U1','pin':'2','rail':'SUPPLY','source':'test'}],
        'decoupling':[{'ref':'U1','pin':'2','source':'test'}]})
    assert report['state']=='needs_attention'
    assert {'BIAS_MISSING','CAPACITANCE_TARGET'}<={f['rule'] for f in report['findings']}


def test_output_contention_explicit_roles_and_nc_conflict():
    data=snapshot();data['devices'][0]['pins'][0]['NoConnected']=True
    report=analyze(build_graph(data),{'pins':[{'ref':'U1','pin':'1','role':'output','source':'test'},
                                             {'ref':'R1','pin':'1','role':'output','source':'test'}]})
    assert {'NC_CONNECTED','REQUIRED_PIN','OUTPUT_CONTENTION'}<={f['rule'] for f in report['findings']}


def test_ldo_budget_and_thermal_not_just_connectivity():
    data=snapshot();data['project_netlist']['components']['u']['pinInfoMap']['2']['net']='OUT'
    report=analyze(build_graph(data),{'rails':[{'net':'SUPPLY','voltage':5,'source':'test'}, {'net':'OUT','voltage':3.3,'source':'test'}],
        'regulators':[{'ref':'U1','input_pin':'1','output_pin':'2','load_ma':500,'max_current_ma':400,
                       'theta_ja':200,'ambient_c':40,'max_junction_c':125,'source':'fixture package data'}]})
    assert {'LDO_CURRENT','LDO_THERMAL'}<={f['rule'] for f in report['findings']}


def test_query_page_boundary_pagination_and_unknown_external_driver():
    data=snapshot();data['project_netlist']['components']['remote']={
        'props':{'Designator':'U1'},'pinInfoMap':{'1':{'name':'OUT','net':'ENABLE'}}}
    graph=build_graph(data)
    assert len(graph['parts'])==3
    result=query_graph(graph,nets=['ENABLE'],limit=1)
    assert result['total']==2 and len(result['items'])==1 and result['next_offset']==1
    assert result['external_net_pin_counts']=={'ENABLE':1}
    assert query_graph(graph,refs=['U1'],hops=1)['total']==3
    report=analyze(graph,{'pins':[{'ref':'U1','pin':'2','role':'input','source':'test'}]})
    assert any(f['rule']=='INPUT_DRIVE_UNKNOWN' for f in report['findings'])


def test_multiunit_geometry_is_preserved_and_findings_resolve_pin_owner():
    data=snapshot(); first=data['devices'][0]
    first['SubPartName']='A'; first['pins']=[{'PinNumber':'1','NoConnected':True}]
    second=deepcopy(first);second.update(PrimitiveId='ub',SubPartName='B',pins=[{'PinNumber':'2','NoConnected':False}])
    data['devices'].append(second);data['records'].append({'type':'COMPONENT','id':'ub','properties':{}})
    graph=build_graph(data)
    assert len(graph['parts']['u']['units'])==2
    assert graph['parts']['u']['pins']['1']['primitive_id']=='u'
    assert graph['parts']['u']['pins']['2']['primitive_id']=='ub'
    assert '3' not in graph['parts']['u']['pins']  # other unit is not on this page
    report=analyze(graph,{})
    finding=next(f for f in report['findings'] if f['rule']=='NC_CONNECTED')
    assert finding['primitive_id']=='u'
    assert not any(f['rule']=='DUPLICATE_REFERENCE' for f in report['findings'])


def test_exact_profile_identity_required_and_value_units():
    report=analyze(build_graph(snapshot()),{'esp32_s3_refs':['U1']})
    assert any(f['rule']=='PROFILE_IDENTITY' for f in report['findings'])
    assert passive_value('1mΩ','R')==.001
    assert passive_value('1MΩ','R')==1e6
    assert passive_value('100nF','C')==pytest.approx(1e-7)
    assert passive_value('100','C') is None


@pytest.mark.asyncio
async def test_search_page_uses_undefined_not_null(tmp_path):
    from types import SimpleNamespace
    from exiaor_eda_mcp.store import Store
    from exiaor_eda_mcp.workflows import Workflows
    store=Store(tmp_path)
    workflow=Workflows(SimpleNamespace(store=store,extensions={'s':{'version':'0.1.89'}}))
    async def api(p,path,args):
        assert path=='lib_Device.search'
        assert args==['100nF',{'$undefined':True},{'$undefined':True},{'$undefined':True},20,1]
        return [{'uuid':'search-result','libraryUuid':'lib','name':'100nF','symbolUuid':'symbol'}]
    workflow.api=api
    result=await workflow.component_search({'session':'s','keyword':'100nF','limit':2})
    assert result['page']==1 and result['items'][0]['uuid']=='search-result'
    store.db.close()
