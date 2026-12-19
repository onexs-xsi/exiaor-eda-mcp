import base64
from copy import deepcopy
import io
import json
from pathlib import Path
import socket
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock
import zipfile

import pytest
from exiaor_eda_mcp.config import Settings, default_directory, settings
from exiaor_eda_mcp.engineering_values import canonical_net, close_coordinate, close_angle, normalize_spec, drc_summary
from exiaor_eda_mcp.component_inspection import symbol_parts
from exiaor_eda_mcp.profile_migration import migrate_profile
from exiaor_eda_mcp.workflows import Workflows
from exiaor_eda_mcp.jobs import Jobs


def exported(numbers=('1','G1')):
    rows=[['DOCTYPE','SYMBOL','1.1'],['PART','TEST.1',{'BBOX':[-10,-10,10,10]}]]
    for i,n in enumerate(numbers):
        rows += [['PIN',f'p{i}',1,None,-20,i*10,10,0,None,0,0],['ATTR',f'a{i}',f'p{i}','NUMBER',n,0,1,0,0,0,'st',0]]
    stream=io.BytesIO()
    with zipfile.ZipFile(stream,'w') as z:z.writestr('SYMBOL/sym.esym','\n'.join(json.dumps(v) for v in rows))
    return {'kind':'file','base64':base64.b64encode(stream.getvalue()).decode()}


def test_network_policy_is_explicit_and_case_aliases_do_not_silently_merge():
    spec={'parts':[{'pins':{'1':'Dbg_Voltage','2':None}}]}
    result=normalize_spec(spec)
    assert result['parts'][0]['pins']=={'1':'DBG_VOLTAGE','2':None}
    assert result['net_normalizations']==[{'source':'Dbg_Voltage','canonical':'DBG_VOLTAGE'}]
    assert spec['parts'][0]['pins']['1']=='Dbg_Voltage'
    conflicting={'parts':[{'pins':{'1':'Reset','2':'RESET'}}]}
    with pytest.raises(ValueError,match='collide'):normalize_spec(conflicting)
    conflicting['net_aliases']={'Reset':'RESET'}
    assert normalize_spec(conflicting)['parts'][0]['pins']['1']=='RESET'
    with pytest.raises(ValueError):canonical_net(' A ')


def test_tolerance_does_not_hide_real_geometry_changes():
    assert close_coordinate(235,234.99999999999997)
    assert close_angle(360,0)
    assert not close_coordinate(235,235.001)
    assert not close_coordinate(True,1)
    assert not close_coordinate(float('nan'),0)


def test_symbol_inspection_keeps_named_ground_pins_and_rejects_ambiguity():
    assert symbol_parts(exported())['parts']['TEST.1']['pin_numbers']==['1','G1']
    with pytest.raises(ValueError,match='ambiguous'):symbol_parts(exported(('1','1')))
    with pytest.raises(ValueError,match='identity differs'):symbol_parts(exported(), 'other-symbol')


def test_transform_source_does_not_accept_unrelated_or_metadata_changes():
    from exiaor_eda_mcp.transform_workflows import TransformWorkflows, check_transform_changes
    original={'records':[{'type':'COMPONENT','id':'c','properties':{'x':0,'y':0}},
                         {'type':'ATTR','id':'a','properties':{'parentId':'c','key':'Supplier Part','value':'C1'}},
                         {'type':'TEXT','id':'other','properties':{'value':'Keep'}}]}
    plan={'source':original,'details':{'c':{'attributes':[]}}}
    after=deepcopy(original);after['records'][0]['properties']['rotation']=90
    TransformWorkflows._verify_transform_source(plan,after)
    after['records'][1]['properties']['value']='C2'
    with pytest.raises(ValueError,match='attribute data'):TransformWorkflows._verify_transform_source(plan,after)
    after=deepcopy(original);after['records'][2]['properties']['value']='changed'
    with pytest.raises(ValueError,match='unrelated'):TransformWorkflows._verify_transform_source(plan,after)
    with pytest.raises(ValueError,match='ordinary parts'):check_transform_changes([{'primitive_id':'c','rotation':90}],{'c':{'ComponentType':'netport'}})


def test_transform_allows_only_exact_hidden_inherited_materialization():
    from exiaor_eda_mcp.transform_workflows import TransformWorkflows
    original={'records':[{'type':'COMPONENT','id':'c','properties':{'x':0,'y':0}}]}
    plan={'source':original,'details':{'c':{'attributes':[{'PrimitiveId':'inherited','Key':'Supplier Part','Value':'C1'}]}}}
    after=deepcopy(original);after['records'].append({'type':'ATTR','id':'new','properties':{'parentId':'c','key':'Supplier Part','value':'C1','valueVisible':None,'x':None,'y':None,'zIndex':5}})
    assert len(TransformWorkflows._verify_transform_source(plan,after))==1
    after['records'][-1]['properties']['value']='C2'
    with pytest.raises(ValueError,match='unplanned'):TransformWorkflows._verify_transform_source(plan,after)
    after['records'][-1]['properties'].update(value='C1',valueVisible=True)
    with pytest.raises(ValueError,match='unplanned'):TransformWorkflows._verify_transform_source(plan,after)


@pytest.mark.asyncio
async def test_entire_batch_pin_preflight_finishes_before_any_write():
    parts=[dict(ref='J1',uuid='a',libraryUuid='lib',supplierId='C1',x=0,y=0,pins={'1':'GND'}),
           dict(ref='J2',uuid='b',libraryUuid='lib',supplierId='C1',x=100,y=0,pins={'121':'GND'})]
    plan={'spec':{'parts':parts},'document':{'id':'d'},'fingerprint':'f'}
    w=Workflows(SimpleNamespace(store=SimpleNamespace(get=lambda _:plan)))
    w.check_target=AsyncMock();w.capture=AsyncMock(return_value={'document':{'id':'d'},'fingerprint':'f'})
    w.backup=AsyncMock()
    calls=[]
    async def api(p,path,args=None):
        calls.append(path)
        if path=='lib_Device.get':return {'uuid':args[0],'libraryUuid':'lib','association':{'symbolUuid':'sym'},'property':{'supplierId':'C1'}}
        if path=='sys_FileManager.getSymbolFileBySymbolUuid':return exported()
        raise AssertionError('Unexpected write: '+path)
    w.api=api
    with pytest.raises(ValueError,match='pin preflight failed'):
        await w.circuit_apply({'session':'s','plan_id':'plan'})
    w.backup.assert_not_awaited()
    assert all(p in ['lib_Device.get','sys_FileManager.getSymbolFileBySymbolUuid'] for p in calls)


@pytest.mark.asyncio
async def test_existing_supplier_is_captured_without_inventing_one_and_checked_again():
    current={'PrimitiveId':'c','ComponentType':'part','Designator':'U1','SubPartName':'Custom.1','SupplierId':None}
    w=Workflows(SimpleNamespace(store=None))
    async def api(p,path,args=None):
        if path=='sch_PrimitiveComponent.get':return dict(current)
        if path=='sch_PrimitiveComponent.getAllPinsByPrimitiveId':return [{'PinNumber':'1'}]
        raise AssertionError('Unexpected write')
    w.api=api
    spec={'parts':[{'ref':'U1','existing_id':'c','pins':{'1':None}}]}
    await w.preflight_spec({'session':'s'},spec)
    assert 'supplierId' in spec['parts'][0] and spec['parts'][0]['supplierId'] is None
    current['SupplierId']='changed'
    with pytest.raises(ValueError,match='supplier identity differs'):await w.preflight_spec({'session':'s'},spec)


def test_shared_profile_ignores_packaged_appdata_and_requires_explicit_migration(tmp_path,monkeypatch):
    monkeypatch.setenv('USERPROFILE',str(tmp_path/'user'))
    monkeypatch.setenv('LOCALAPPDATA',str(tmp_path/'isolated'))
    monkeypatch.delenv('EXIAOR_EDA_MCP_DATA_DIR',raising=False)
    legacy=tmp_path/'isolated'/'OTool'/'JLCEDA';legacy.mkdir(parents=True);(legacy/'token').write_text('private')
    assert default_directory()==tmp_path/'user'/'.exiaor-eda-mcp'/'jlceda'
    with pytest.raises(RuntimeError,match='migrate-profile'):settings()
    assert not default_directory().exists()
    assert 'private' not in repr(Settings(legacy,18767,'private'))


def test_profile_migration_preserves_both_profiles_and_sqlite(tmp_path):
    source=tmp_path/'old';source.mkdir();(source/'token').write_text('keep-pairing')
    extra=tmp_path/'isolated';extra.mkdir();(extra/'token').write_text('different')
    with sqlite3.connect(source/'state.sqlite3') as db:db.execute('create table sample (value text)');db.execute("insert into sample values ('saved artifact')")
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    target=tmp_path/'shared'/'profile';report=migrate_profile(source,target,port=port,additional_sources=[extra])
    assert (source/'token').read_text()==(target/'token').read_text()=='keep-pairing'
    assert (Path(report['backup_directory'])/'additional-0'/'token').read_text()=='different'
    with sqlite3.connect(target/'state.sqlite3') as db:assert db.execute('select value from sample').fetchone()==('saved artifact',)
    assert 'keep-pairing' not in json.dumps(report)
    with pytest.raises(ValueError,match='already exists'):migrate_profile(source,target,port=port)


def test_migration_refuses_a_listening_service(tmp_path):
    source=tmp_path/'old';source.mkdir();(source/'token').write_text('keep')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));sock.listen()
        with pytest.raises(ValueError,match='Stop the EXIAOR'):migrate_profile(source,tmp_path/'new',port=sock.getsockname()[1])
    assert not (tmp_path/'new').exists()


def test_finished_is_not_acceptance_and_drc_counts_remain_counts():
    row={'id':'j','state':'finished','result':{'state':'partial'}}
    jobs=object.__new__(Jobs);jobs.service=SimpleNamespace(store=SimpleNamespace(job=lambda _:deepcopy(row)))
    assert jobs.status('j')['requires_attention'] and jobs.status('j')['result_state']=='partial'
    row['result']={'state':'electrical_pass','drc':[{'type':'warn','count':9}]}
    assert jobs.status('j')['acceptance']=='needs_review'
    summary=drc_summary(row['result']['drc'])
    assert summary['warnings']==9 and summary['detail_level']=='summary_only' and not summary['fully_accepted']


def test_rename_shared_profile_offline_keeps_identity_and_consent(tmp_path, monkeypatch):
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.delenv('EXIAOR_EDA_MCP_DATA_DIR', raising=False)
    source = tmp_path / '.otool' / 'jlceda'
    source.mkdir(parents=True)
    (source / 'token').write_text('fixture')
    (source / 'profile.json').write_text('{"schema":1,"profile_id":"preserved"}')
    with pytest.raises(RuntimeError, match='migrate-profile'):
        settings()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    report = migrate_profile(port=port)
    assert report['profile_id'] == 'preserved'
    assert (source / 'token').is_file()
    assert settings().token == 'fixture'
    assert not (default_directory() / 'usage-consent-v2').exists()
