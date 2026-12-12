from copy import deepcopy
import json
import pytest

from exiaor_eda_mcp import source_handoff as h
from exiaor_eda_mcp.text_patch import apply_text_patch,source_records
from test_text_patch import Workflows,snapshot,row,DOCUMENT

REF={'uuid':'1234567890abcdef','libraryUuid':'project-lib','name':'Verified C0402'}
NATIVE=[{'PrimitiveId':'part','ComponentType':'part','Component':REF}]


def source():
    return '|\n'.join([
        row('DOCHEAD',None,{'docType':'SCH_PAGE','uuid':'page'}),
        row('COMPONENT','part',{'x':10,'y':-20,'attrs':{'DeviceName':None}}),
        row('ATTR','device',{'parentId':'part','key':'Device','value':REF['uuid'],'valueVisible':False}),
        row('ATTR','supplier',{'parentId':'part','key':'Supplier Part','value':'C123'}),
        row('WIRE','wire',{}),
        row('LINE','line',{'lineGroup':'wire','startX':10,'startY':-20,'endX':30,'endY':-20}),
        row('ATTR','net',{'parentId':'wire','key':'NET','value':'3V3','valueVisible':False,'keyVisible':False}),
        row('ATTR','empty-net',{'parentId':'wire','key':'NET','value':'','valueVisible':False,'keyVisible':False}),
        row('TEXT','note',{'value':'minimum system','x':1,'y':-2,'fontSize':10}),
    ])+'|\n'


def rewrite(raw,fn):
    rows=source_records(raw);fn(rows)
    for r in rows:h._replace(r)
    return h._text(rows)


def loader(raw):
    def change(rows):
        device=next(r for r in rows if r['key']==('ATTR','device'))
        comp=next(r for r in rows if r['key']==('COMPONENT','part'))
        if comp['properties']['attrs']['DeviceName'] is None:
            comp['properties']['attrs']['DeviceName']=json.dumps({'name':'','source':'','uuid':REF['uuid']},separators=(',',':'))
        device['properties']['value']=''
        for r in rows:
            if r['properties'].get('key')=='NET':r['properties']['valueVisible']=True
    return rewrite(raw,change)


class Host(Workflows):
    def __init__(self,tmp):super().__init__(tmp);self.source=source()
    async def api(self,p,path,args=None):
        self.calls.append((path,args))
        if path=='sch_PrimitiveComponent.getAll':return deepcopy(NATIVE)
        if path=='sys_FileManager.setDocumentSource':self.source=loader(args[0]);return True
        if path=='sch_PrimitiveAttribute.modify':
            rewrite_args=args
            self.source=rewrite(self.source,lambda rows:next(r for r in rows if r['key']==('ATTR',rewrite_args[0]))['properties'].update(rewrite_args[1]))
            return True
        if path=='sch_PrimitiveAttribute.get':
            p=next(r['properties'] for r in source_records(self.source) if r['key']==('ATTR',args[0]))
            return {'Value':p.get('value'),'ValueVisible':p.get('valueVisible')}
        raise AssertionError(path)


def test_hydration_requires_complete_exact_independent_identity():
    prepared,changes=h.hydrate_device_caches(source(),NATIVE)
    assert len(changes)==1 and changes[0]['reference']==REF
    assert 'Verified C0402' in prepared
    for native in ([],NATIVE+NATIVE,[{**NATIVE[0],'Component':{**REF,'uuid':'f'*16}}]):
        with pytest.raises(ValueError):h.hydrate_device_caches(source(),native)


@pytest.mark.asyncio
async def test_actual_text_path_hydrates_device_and_restores_all_hidden_net_siblings(tmp_path):
    w=Host(tmp_path)
    result=await apply_text_patch(w,{'session':'s','project_id':'project','document_id':'page','expected_fingerprint':snapshot(w.source)['fingerprint'],
                                   'updates':[{'primitive_id':'note','y':55}],'delete_ids':[]})
    assert result['state']=='patched' and result['current_state_verified'] is True,result
    assert result['source_handoff']['hidden_net_attributes']==['net','empty-net']
    assert sum(path=='sys_FileManager.setDocumentSource' for path,_ in w.calls)==1
    effective,defaults=h.effective_device_source(w.store.get(result['requested_source_artifact_id'])['source'],w.source,
        result['device_cache_hydrations'],NATIVE)
    assert len(defaults)==1 and h.display_repairs(effective,w.source)==[]
    assert result['persistence_verified'] is False


@pytest.mark.asyncio
async def test_explicit_partial_reconciliation_does_not_replay_text_or_change_geometry(tmp_path):
    w=Host(tmp_path);wanted,_=h.hydrate_device_caches(source(),NATIVE);w.source=loader(wanted);after=snapshot(w.source)
    request=w.store.save('document-text-patch-source',{'source':wanted,'document':DOCUMENT})
    readback=w.store.save('document-text-patch-readback',after)
    partial=w.store.save('document-text-patch-result',{'state':'partial','native_accepted':True,'write_attempted':True,'document':DOCUMENT,
        'fingerprint':after['fingerprint'],'requested_source_artifact_id':request,'readback_artifact_id':readback})
    p={'session':'s','project_id':'project','document_id':'page','expected_fingerprint':after['fingerprint'],
       'updates':[],'delete_ids':[],'reconcile_artifact_id':partial}
    result=await apply_text_patch(w,p)
    assert result['state']=='reconciled' and result['updated_ids']==[] and result['deleted_ids']==[],result
    assert result['reconciled_artifact_id']==partial
    prepared,_=h.hydrate_device_caches(wanted,NATIVE)
    effective,_=h.effective_device_source(prepared,w.source,result['device_cache_hydrations'],NATIVE)
    assert h.display_repairs(effective,w.source)==[]
    assert sum(path=='sys_FileManager.setDocumentSource' for path,_ in w.calls)==0


@pytest.mark.parametrize('key,field,value',[(('LINE','line'),'endX',31),(('ATTR','supplier'),'value','OTHER'),
    (('ATTR','net'),'value','5V'),(('ATTR','device'),'value','f'*16),(('TEXT','note'),'x',100)])
def test_partial_reconciliation_refuses_any_unrelated_real_change(key,field,value):
    actual=rewrite(loader(source()),lambda rows:next(r for r in rows if r['key']==key)['properties'].update({field:value}))
    with pytest.raises(ValueError):h.reconcile_candidate(source(),actual,NATIVE)


def test_display_repair_never_accepts_net_value_geometry_or_identity_changes():
    expected,_=h.hydrate_device_caches(source(),NATIVE)
    actual=loader(expected);references=h.hydrate_device_caches(source(),NATIVE)[1]
    effective,_=h.effective_device_source(expected,actual,references,NATIVE)
    assert h.display_repairs(effective,actual)==['net','empty-net']
    bad=rewrite(loader(expected),lambda rows:next(r for r in rows if r['key']==('ATTR','net'))['properties'].update(value='WRONG'))
    with pytest.raises(ValueError):h.display_repairs(expected,bad)


@pytest.mark.parametrize('defect',['uuid','name','source','native','missing_proof','duplicate'])
def test_device_representation_requires_exact_cache_and_independent_reference(defect):
    expected,refs=h.hydrate_device_caches(source(),NATIVE);actual=loader(expected);native=deepcopy(NATIVE)
    if defect=='native':native[0]['Component']['libraryUuid']='another-library'
    elif defect=='missing_proof':refs=[]
    else:
        def change(rows):
            props=next(r['properties'] for r in rows if r['key']==('COMPONENT','part'));meta=json.loads(props['attrs']['DeviceName'])
            if defect=='duplicate':props['attrs']['DeviceName']='{"name":"WRONG","name":"Verified C0402","source":"","uuid":"1234567890abcdef"}'
            else:
                meta[defect]='WRONG';props['attrs']['DeviceName']=json.dumps(meta)
        actual=rewrite(actual,change)
    with pytest.raises(ValueError):h.effective_device_source(expected,actual,refs,native)


@pytest.mark.parametrize('defect',[None,'pose','symbol','native','proof','ordinary_part'])
def test_frame_symbol_position_requires_exact_derived_pose_and_identity(defect):
    ref={**REF,'name':'Sheet-Symbol_A3'}
    native=[{'PrimitiveId':'frame','Component':ref,'Symbol':{'uuid':'frame-symbol'}}]
    refs=[{'primitive_id':'frame','reference':deepcopy(ref)}]
    expected=row('ATTR','symbol',{'parentId':'frame','key':'Symbol','value':'frame-symbol',
        'x':2991,'y':116,'rotation':0})+'|\n'
    actual=rewrite(expected,lambda rows:rows[0]['properties'].update(symbolPos={'x':2991,'y':116,'rotation':0}))
    if defect=='pose':actual=rewrite(actual,lambda rows:rows[0]['properties']['symbolPos'].update(x=2992))
    if defect=='symbol':native[0]['Symbol']['uuid']='another-symbol'
    if defect=='native':native[0]['Component']={**ref,'libraryUuid':'another-library'}
    if defect=='proof':refs=[]
    if defect=='ordinary_part':native[0]['Component']=ref={**ref,'name':'Ordinary part'};refs[0]['reference']=ref
    effective,defaults=h.effective_device_source(expected,actual,refs,native)
    if defect:
        with pytest.raises(ValueError):h.display_repairs(effective,actual)
    else:
        assert defaults[0]['field']=='symbolPos'
        assert h.display_repairs(effective,actual)==[]


@pytest.mark.asyncio
async def test_integral_text_coordinates_match_native_integer_serialization(tmp_path):
    w=Host(tmp_path)
    result=await apply_text_patch(w,{'session':'s','project_id':'project','document_id':'page',
        'expected_fingerprint':snapshot(w.source)['fingerprint'],'updates':[{'primitive_id':'note','x':170.0,'y':340.0}],'delete_ids':[]})
    assert result['state']=='patched' and result['current_state_verified'],result
    props=next(r['properties'] for r in source_records(w.store.get(result['requested_source_artifact_id'])['source']) if r['key']==('TEXT','note'))
    assert type(props['x']) is int and type(props['y']) is int


@pytest.mark.asyncio
async def test_integral_coordinate_partial_reconciles_without_source_reload(tmp_path):
    w=Host(tmp_path);wanted,_=h.hydrate_device_caches(source(),NATIVE)
    wanted=rewrite(wanted,lambda rows:next(r['properties'] for r in rows if r['key']==('TEXT','note')).update(x=170.0,y=-340.0))
    w.source=rewrite(loader(wanted),lambda rows:next(r['properties'] for r in rows if r['key']==('TEXT','note')).update(x=170,y=-340));after=snapshot(w.source)
    request=w.store.save('document-text-patch-source',{'source':wanted,'document':DOCUMENT})
    readback=w.store.save('document-text-patch-readback',after)
    partial=w.store.save('document-text-patch-result',{'state':'partial','native_accepted':True,'write_attempted':True,
        'document':DOCUMENT,'fingerprint':after['fingerprint'],'updated_ids':['note'],
        'requested_source_artifact_id':request,'readback_artifact_id':readback})
    result=await apply_text_patch(w,{'session':'s','project_id':'project','document_id':'page',
        'expected_fingerprint':after['fingerprint'],'updates':[],'delete_ids':[],'reconcile_artifact_id':partial})
    assert result['state']=='reconciled' and result['current_state_verified'],result
    assert not any(path=='sys_FileManager.setDocumentSource' for path,_ in w.calls)
