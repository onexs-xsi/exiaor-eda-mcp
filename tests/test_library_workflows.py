from copy import deepcopy
from types import SimpleNamespace
import json

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp.library_spec import validate_spec, commands, preview_svg, MIL
from exiaor_eda_mcp.library_workflows import verify_geometry
from exiaor_eda_mcp.circuit_workflows import validate_spec as circuit_spec
from exiaor_eda_mcp.component_inspection import ComponentInspection


def sample():
    return {'kind':'device','name':'Test <two>','source':'Defined fixture dimensions, not a catalog part',
            'symbol':{'pins':[{'number':'1','name':'A'},{'number':'2','name':'B'}]},
            'footprint':{'pads':[{'number':'1','x':-1.27,'y':0,'width':2,'height':2,'drill':1},
                                 {'number':'2','x':1.27,'y':0,'width':2,'height':2,'drill':1}],
                         'body':{'width':5,'height':3}}}


def test_library_dimensions_and_commands_are_explicit():
    raw=sample();copy=deepcopy(raw);s=validate_spec(raw)
    assert raw==copy
    cmd=commands(s,'symbol')
    assert cmd[0]['args']==[-40,20,80,40]  # Top-left + width/height, not two corners.
    assert cmd[1]['args']==[-60,5,'1','A',180,20,None,'None','Passive']
    pad=commands(s,'footprint')[0]['args']
    assert pad[:5]==[12,'1',pytest.approx(-50),0,0]
    assert pad[7]==['ROUND',pytest.approx(MIL)]
    svg=preview_svg(s)
    assert 'Test &lt;two&gt;' in svg and '<two>' not in svg
    assert 'not saved to EDA' in svg


@pytest.mark.parametrize('mutate,match',[
    (lambda s:s.pop('source'),'source'),
    (lambda s:s['symbol']['pins'][1].update(number='1'),'Duplicate'),
    (lambda s:s['footprint']['pads'][1].update(number='1'),'match'),
    (lambda s:s['footprint']['pads'][1].update(number='3'),'match'),
    (lambda s:s['footprint']['pads'][0].update(x=float('nan')),'finite'),
    (lambda s:s['footprint']['pads'][0].pop('drill'),'drill'),
    (lambda s:s['footprint']['pads'][0].update(drill=1.9),'annular'),
    (lambda s:s['footprint']['pads'][1].update(x=-1.27),'clearance'),
    (lambda s:s['footprint']['pads'][0].update(kind='smd'),'SMD'),
    (lambda s:s.update(symbol_ref={'uuid':'x','libraryUuid':'lib'}),'either'),
    (lambda s:s['footprint'].update(holes=[{'x':-1.27,'y':0,'diameter':1}]),'conflicts'),
])
def test_library_rejects_unsafe_or_ambiguous_geometry(mutate,match):
    s=sample();mutate(s)
    with pytest.raises(ValueError,match=match):validate_spec(s)


def test_symbol_only_and_smd_footprint_only():
    s=sample();s.update(kind='symbol');s.pop('footprint')
    assert len(validate_spec(s)['symbol']['pins'])==2
    s=sample();s.update(kind='footprint');s.pop('symbol')
    for p in s['footprint']['pads']:p['kind']='smd';p.pop('drill')
    f=validate_spec(s);assert commands(f,'footprint')[0]['args'][0]==1
    assert commands(f,'footprint')[0]['args'][7] is None


def test_geometry_verifies_numbers_types_dimensions_and_not_only_count():
    s=validate_spec(sample())
    rows=[{'PinNumber':'1','PinName':'A','X':-60,'Y':5,'Rotation':180,'PinLength':20,'pinType':'Passive'},
          {'PinNumber':'2','PinName':'B','X':-60,'Y':-5,'Rotation':180,'PinLength':20,'pinType':'Passive'}]
    graphics=[{'PrimitiveId':'r','TopLeftX':-40,'TopLeftY':-20,'Width':80,'Height':40,'Rotation':0}]
    source='{"type":"PART","id":"p"}||{"title":"part"}|\n{"type":"RECT","id":"r"}||{"partId":"p","dotX1":-40,"dotX2":40,"dotY1":-20,"dotY2":20}'
    assert verify_geometry('symbol',s['symbol'],{'items':rows,'source':source,'graphics':graphics})['verified']
    with pytest.raises(ValueError,match='association'):verify_geometry('symbol',s['symbol'],{'items':rows,'source':source.replace('"partId":"p"','"partId":"other"'),'graphics':graphics})
    rows[1]['PinName']='wrong'
    with pytest.raises(ValueError,match='differs'):verify_geometry('symbol',s['symbol'],{'items':rows,'source':source,'graphics':graphics})


def test_custom_circuit_identity_requires_source_not_fake_supplier():
    part={'ref':'J1','origin':'custom-library','uuid':'device','libraryUuid':'personal','source_sha256':'a'*64,'pins':{'1':'GND'}}
    out=circuit_spec({'parts':[part]})
    assert out['parts'][0]['supplierId'] is None and 'supplierId' not in part
    bad=deepcopy(part);bad.pop('source_sha256')
    with pytest.raises(ValueError,match='source'):circuit_spec({'parts':[bad]})
    bad=deepcopy(part);bad.pop('origin')
    with pytest.raises(ValueError,match='supplier'):circuit_spec({'parts':[bad]})


@pytest.mark.asyncio
async def test_local_plan_persistence_and_failed_apply_are_never_replayed(tmp_path):
    service=Service(Settings(tmp_path,18799,'fixture-only'))
    try:
        w=service.workflows
        plan=w.library_plan({'spec':sample(),'library_uuid':'personal'})
        assert service.store.get(plan['plan_id'])['schema']=='exiaor-eda-mcp-library-v1'
        assert service.store.library_run(plan['plan_id']) is None
        calls=[]
        async def api(p,mode,**args):
            calls.append((mode,args))
            if mode=='current':return {'tabId':'old-tab'}
            if mode=='libraries':return {'personal_library':'personal','libraries':[]}
            if mode=='search':return []
            if mode=='classification':return []
            if mode=='create':return {'kind':args['kind'],'libraryUuid':'personal','uuid':'new-sym'}
            if mode=='get':return {'name':'Test <two>_SYM','uuid':'new-sym','libraryUuid':'personal'}
            if mode=='open':raise ValueError('Native editor fixture rejected opening')
            if mode=='restore':return {'accepted':True}
            raise AssertionError(mode)
        w.library_api=api
        result=await w.library_apply({'session':'s','plan_id':plan['plan_id']})
        assert result['state']=='partial' and result['assets']['symbol']['uuid']=='new-sym'
        before=len(calls)
        retried=await w.library_apply({'session':'s','plan_id':plan['plan_id']})
        assert retried['reused'] and len(calls)==before
        assert sum(mode=='create' for mode,_ in calls)==1
        assert calls[-1][0]=='restore'
        # Receipt survives process replacement.
        from exiaor_eda_mcp.store import Store
        reopened=Store(tmp_path)
        assert reopened.library_run(plan['plan_id'])['state']=='partial'
        reopened.db.close()
    finally:service.store.db.close()


@pytest.mark.asyncio
async def test_duplicate_names_fail_before_mutation(tmp_path):
    service=Service(Settings(tmp_path,18799,'fixture-only'))
    try:
        w=service.workflows;s=sample();s['kind']='symbol';s.pop('footprint')
        plan=w.library_plan({'spec':s,'library_uuid':'personal'})
        async def api(p,mode,**args):
            if mode=='current':return {}
            if mode=='libraries':return {'personal_library':'personal','libraries':[]}
            if mode=='search':return [{'name':s['name']}]
            raise AssertionError('No write should be started')
        w.library_api=api
        with pytest.raises(ValueError,match='already exists'):await w.library_apply({'session':'s','plan_id':plan['plan_id']})
        assert service.store.library_run(plan['plan_id']) is None
    finally:service.store.db.close()
