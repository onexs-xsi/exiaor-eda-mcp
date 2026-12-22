import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp.library_native import operate, save_scope, localized_marker_owner, marker_guard_was_undispatched, SYSTEM_LIBRARY
from exiaor_eda_mcp.library_workflows import native_library_metadata


def record(kind, identity, properties):
    return json.dumps({'type':kind,'id':identity})+'||'+json.dumps(properties)+'|'


@pytest.fixture
def native(tmp_path):
    service=Service(Settings(tmp_path,18799,'isolated-owned-save'))
    w=service.workflows
    plan=w.library_plan({'library_uuid':'personal','spec':{
        'kind':'symbol','name':'Owned','source':'Current-host scoped save fixture',
        'classification':['exiaor-eda-mcp'],'symbol':{'pins':[{'number':'1'}]},
    }})
    key=plan['plan_id']; spec=w.store.get(key)['spec']
    marker=native_library_metadata(key,spec)['description']
    receipt={'plan_id':key,'assets':{'symbol':{'uuid':'owned','libraryUuid':'personal'}}}
    w.store.library_run(key,receipt)
    source='\n'.join([record('DOCHEAD','head',{'uuid':'owned','docType':'SYMBOL'}),
                      record('PART','part',{'title':'Owned.1'}),
                      record('PIN','pin',{'partId':'part','x':-60,'y':0,'pinLength':20})])
    calls=[]; state={'timeout':False,'current_uuid':'owned','tree':[{'name':'exiaor-eda-mcp','children':[]}]}

    async def raw(mode,**values):
        if mode=='libraries':return {'personal_library':'personal','libraries':[]}
        if mode=='get':return {'uuid':'owned','libraryUuid':'personal','description':marker,'name':'Owned','classification':['exiaor-eda-mcp']}
        if mode=='current':return {'uuid':state['current_uuid'],'documentType':2}
        if mode=='inspect':return {'source':source}
        if mode=='restore':return {'accepted':True,'current':dict(id='owned',tab_id='owned@personal',type=2,project_id=None)}
        raise AssertionError(mode)

    async def call(session,action,parameters,timeout=60):
        calls.append(deepcopy(parameters))
        path=parameters['path']
        if path=='dmt_EditorControl.getSplitScreenTree':
            return {'tabs':[{'tabId':'owned@personal','data':{'doctype':2,'data-model-sheet-uuid':'owned'}}]}
        if path=='sys_FileManager.getDocumentSource':return source
        if path=='lib_Classification.getAllClassificationTree':return deepcopy(state['tree'])
        if path=='lib_Classification.createClassification':
            names=parameters['args'][2]
            state['tree'].append({'name':names[0],'children':[{'name':names[1]}] if len(names)==2 else []})
            return True
        assert path=='sch_Document.save'
        if state['timeout']:raise TimeoutError('Unknown native save outcome')
        return True

    w.service.call=call
    yield SimpleNamespace(w=w,raw=raw,key=key,receipt=receipt,source=source,calls=calls,state=state,
                          values={'kind':'symbol','uuid':'owned','libraryUuid':'personal'})
    service.store.db.close()


@pytest.mark.asyncio
async def test_save_targets_owned_library_uuid_with_confirmed_scope(native):
    result=await operate(native.w,{'session':'s'},'save',native.values,native.raw)
    assert result['accepted'] is True
    writes=[call for call in native.calls if call['path']=='sch_Document.save']
    assert writes==[{'document_id':'owned','path':'sch_Document.save','args':[],
                     'expected_library_uuid':'personal','expected_library_type':2}]
    native.w.store.library_run(native.key,native.receipt)
    assert native.w.store.library_run(native.key)['native_dispatches']['persist:symbol:owned']['accepted'] is True


@pytest.mark.asyncio
async def test_save_refuses_changed_active_editor_before_dispatch(native):
    native.state['current_uuid']='unrelated'
    with pytest.raises(ValueError,match='not active'):
        await operate(native.w,{'session':'s'},'save',native.values,native.raw)
    assert not native.calls


@pytest.mark.asyncio
async def test_saved_draw_receipt_blocks_unrelated_source_edits_before_save(native):
    receipt=native.w.store.library_run(native.key)
    receipt['assets']['symbol']['drawn_artifact_id']=native.w.store.save(
        'library-drawn-editor',dict(source=native.source.replace('Owned.1','other')))
    native.w.store.library_run(native.key,receipt)
    with pytest.raises(ValueError,match='verified drawing'):
        await operate(native.w,{'session':'s'},'save',native.values,native.raw)
    assert not native.calls


@pytest.mark.parametrize('fault',[None,'wrong_tab','wrong_sheet','other_project','source','refused','after'])
async def test_library_save_pins_real_sheet_and_projectless_asset_separately(native, fault):
    original = native.w.service.call
    selected, saved = [], []
    scope = dict(session='s', save_project_id='project', save_schematic_id='sch')
    async def raw(mode, **values):
        if mode!='restore':
            return await native.raw(mode,**values)
        tab=values['tab_id']
        selected.append(tab)
        if tab=='owned@personal':
            return await native.raw(mode,**values)
        assert tab=='sheet@project'
        return dict(accepted=fault!='refused', current=dict(id='sheet',type=1,project_id='project',
                    tab_id='other' if fault=='wrong_tab' else tab))
    async def call(session, action, parameters, timeout=60):
        path=parameters['path']
        if path=='dmt_EditorControl.getSplitScreenTree':
            tree=await original(session,action,parameters)
            tree['tabs'].append(dict(tabId='sheet@project',data={'doctype':1,'data-model-sheet-uuid':'sheet',
                'data-schematic-uuid':'sch','pid':'other' if fault=='other_project' else 'project'}))
            return tree
        if parameters['document_id']=='sheet':
            assert selected[-1]=='sheet@project' and path=='sys_FileManager.getDocumentSource'
            assert parameters['project_id']=='project' and parameters['expected_tab_id']=='sheet@project'
            assert parameters['expected_document_type']==1 and 'expected_library_uuid' not in parameters
            return record('DOCHEAD','head',dict(uuid='other' if fault=='wrong_sheet' else 'sheet',docType='SCH_PAGE'))+'\n'+record(
                'TEXT','t',dict(value='changed' if saved and fault=='after' else 'unchanged'))
        assert selected[-1]=='owned@personal'
        assert parameters['expected_library_uuid']=='personal' and parameters['expected_library_type']==2
        assert 'project_id' not in parameters and parameters['document_id']=='owned'
        if path=='sch_Document.save':
            saved.append(True)
        if path=='sys_FileManager.getDocumentSource' and fault=='source':
            return native.source.replace('Owned.1','other')
        return await original(session,action,parameters)
    native.w.service.call=call
    if fault:
        with pytest.raises(ValueError):
            await operate(native.w,scope,'save',native.values,raw)
    else:
        result=await operate(native.w,scope,'save',native.values,raw)
        assert result['save_scope_document_ids']==['owned','sheet']
    assert saved==([True] if fault in (None,'after') else [])


@pytest.mark.asyncio
async def test_unknown_save_is_journaled_and_never_replayed(native):
    native.state['timeout']=True
    with pytest.raises(TimeoutError):
        await operate(native.w,{'session':'s'},'save',native.values,native.raw)
    native.w.store.library_run(native.key,native.receipt)
    with pytest.raises(ValueError,match='no dispatch retry'):
        await operate(native.w,{'session':'s'},'save',native.values,native.raw)
    assert len([call for call in native.calls if call['path']=='sch_Document.save'])==1


def test_save_scope_refuses_any_unrelated_editor():
    owned={'tabId':'owned@personal','data':{'doctype':2,'data-model-sheet-uuid':'owned'}}
    related={'tabId':'page@project','data':{'doctype':1,'pid':'project','data-schematic-uuid':'schematic','data-model-sheet-uuid':'page'}}
    assert len(save_scope({'tabs':[owned,related]},'symbol','owned','personal','project','schematic'))==2
    with pytest.raises(ValueError,match='outside'):
        save_scope({'tabs':[owned,related]},'symbol','owned','personal')
    unrelated={**related,'data':{**related['data'],'pid':'other'}}
    with pytest.raises(ValueError,match='outside'):
        save_scope({'tabs':[owned,unrelated]},'symbol','owned','personal','project','schematic')


def test_save_scope_allows_only_clean_native_read_only_views():
    owned={'tabId':'owned@personal','data':{'doctype':2,'data-model-sheet-uuid':'owned'}}
    preview={'tabId':'2d-pcb@project','data':{'doctype':15,'pcbid':'pcb@project'}}
    stock={'tabId':'stock@'+SYSTEM_LIBRARY,'data':{'doctype':4,'owner':SYSTEM_LIBRARY,'creator':SYSTEM_LIBRARY,'pid':None}}
    scope=save_scope({'tabs':[owned,preview,stock]},'symbol','owned','personal')
    assert len(scope)==3 and sum(bool(row.get('read_only_view')) for row in scope)==2
    invalid=[{**preview,'isUnSaved':True},{**stock,'isUnSaved':True},
             {**preview,'tabId':'unrelated'},
             {**stock,'data':{**stock['data'],'owner':'personal'}},
             {**stock,'tabId':'stock@personal'},
             {**stock,'data':{**stock['data'],'pid':'project'}}]
    for tab in invalid:
        with pytest.raises(ValueError,match='outside'):
            save_scope({'tabs':[owned,tab]},'symbol','owned','personal')


def test_reopened_footprint_tab_uses_exact_tab_identity_when_sheet_uuid_is_omitted():
    tab={'tabId':'owned@personal','data':{'doctype':4,'owner':'personal'}}
    assert save_scope({'tabs':[tab]},'footprint','owned','personal')[0]['document_id']=='owned'
    for field,value in [('data-model-sheet-uuid','other'),('doctype',2)]:
        bad=deepcopy(tab);bad['data'][field]=value
        with pytest.raises(ValueError,match='outside'):
            save_scope({'tabs':[bad]},'footprint','owned','personal')


@pytest.mark.asyncio
async def test_save_does_not_read_preview_as_an_editable_document(native):
    original=native.w.service.call
    async def call(session,action,parameters,timeout=60):
        if parameters['path']=='dmt_EditorControl.getSplitScreenTree':
            return {'tabs':[{'tabId':'owned@personal','data':{'doctype':2,'data-model-sheet-uuid':'owned'}},
                            {'tabId':'2d-pcb@project','data':{'doctype':15,'pcbid':'pcb@project'}}]}
        assert parameters['document_id']=='owned'
        return await original(session,action,parameters,timeout)
    native.w.service.call=call
    result=await operate(native.w,{'session':'s'},'save',native.values,native.raw)
    assert result['save_scope_document_ids']==['owned']


@pytest.mark.asyncio
async def test_current_category_names_are_confirmed_and_case_sensitive(native):
    values={'kind':'symbol','libraryUuid':'personal','names':['exiaor-eda-mcp']}
    assert await operate(native.w,{'session':'s'},'classification',values,native.raw)==['exiaor-eda-mcp']
    assert all(row['path'].endswith('getAllClassificationTree') for row in native.calls)
    values['names']=['Exiaor-eda-mcp','MCU']
    assert await operate(native.w,{'session':'s'},'classification',values,native.raw)==['Exiaor-eda-mcp','MCU']
    writes=[row for row in native.calls if row['path'].endswith('createClassification')]
    assert len(writes)==1 and writes[0]['args']==['personal','2',['Exiaor-eda-mcp','MCU']]


def localized_fixture():
    source={'uuid':'stock','libraryUuid':'system'}
    ref={'uuid':'new','libraryUuid':'personal'}
    plan={'library_uuid':'personal','spec':{'kind':'device','footprint_ref':source}}
    evidence={'source_ref':source,'source_export_artifact_id':'source-export'}
    receipt={'assets':{'footprint':{**ref,'source_ref':source,'origin':'native-device-localization'},
                       'device':{'localization_candidates':{'footprint':{**ref,'kind':'footprint','source_ref':source,'newly_created':True}}}},
             'association_localization':{'footprint':{'source_ref':source,'local_ref':ref,'newly_created':True,
                 'verification':{'verified':True},'source_export_artifact_id':'source-export'}},
             'localization_inventory':{'footprint':{'libraryUuid':'personal','source_ref':source,'items':[{'uuid':'older'}]}},
             'association_sources':{'footprint':evidence}}
    return receipt,plan,source,evidence


def test_first_localized_marker_requires_complete_creation_evidence():
    receipt,plan,source,evidence=localized_fixture()
    assert localized_marker_owner(receipt,plan,'footprint','new','personal')==(source,evidence)
    for field in ['association_sources','localization_inventory','association_localization']:
        changed=deepcopy(receipt);changed.pop(field)
        with pytest.raises(ValueError,match='ownership evidence'):
            localized_marker_owner(changed,plan,'footprint','new','personal')
    changed=deepcopy(receipt);changed['localization_inventory']['footprint']['items'].append({'uuid':'new'})
    with pytest.raises(ValueError,match='ownership evidence'):
        localized_marker_owner(changed,plan,'footprint','new','personal')


def test_only_known_marker_guard_rejection_is_recoverable():
    previous={'state':'partial','stage':'marking_localized_footprint',
              'error':'ValueError: Library write target has no creation-plan marker'}
    assert marker_guard_was_undispatched(previous,'footprint','new')
    previous['native_dispatches']={'copy_mark:footprint:new':{'attempted_at':'unknown'}}
    assert not marker_guard_was_undispatched(previous,'footprint','new')
    previous.pop('native_dispatches');previous['error']='TimeoutError: native outcome unknown'
    assert not marker_guard_was_undispatched(previous,'footprint','new')
