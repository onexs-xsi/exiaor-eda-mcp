"""Exercise same-plan continuation with a synthetic personal library and no live editor."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import library_classification, library_export, library_native, recovery_plans
from exiaor_eda_mcp.library_spec import MIL
from exiaor_eda_mcp.library_workflows import native_library_metadata
from test_library_native import record
from test_library_scope import service


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', [None, 'missing_marker', 'wrong_pin', 'wrong_body', 'moved', 'empty',
                                   'late_empty', 'uncertain', 'other_library', 'wrong_receipt', 'duplicate',
                                   'source', 'editor_drift', 'symbol_backup', 'footprint_backup', 'association'])
async def test_resume_owned_symbol_before_creating_footprint_and_device_once(service, monkeypatch, fault):
    w=service.workflows
    spec=dict(kind='device', name='Button', source='Isolated button fixture',
              symbol=dict(width=80,height=40,pins=[dict(number='1',name='A',side='left',offset=0)]),
              footprint=dict(pads=[dict(number='1',x=0,y=0,width=1,height=1,kind='smd',shape='rect')]))
    key=w.library_plan(dict(spec=spec,library_uuid='personal'))['plan_id']
    plan=w.store.get(key)
    symbol=dict(kind='symbol',uuid='sym',libraryUuid='personal')
    drawn=dict(current=dict(uuid='sym',tabId='sym@personal',documentType=2,parentLibraryUuid='personal'),
               items=[dict(PinNumber='1',PinName='A',X=-60,Y=0,Rotation=180,PinLength=20,PinType='Passive')],
               graphics=[dict(PrimitiveId='box',TopLeftX=-40,Width=80,Height=40,Rotation=0)],
               source='\n'.join([record('DOCHEAD','head',dict(uuid='sym',docType='SYMBOL')),
                   record('PART','p',dict(title='Button.1')),
                   record('RECT','box',dict(partId='p',dotX1=-40,dotX2=40,dotY1=-20,dotY2=20))]))
    if fault=='wrong_receipt':
        drawn['current']['uuid']='foreign'
    drawn['source']+='\n'+record('PIN','pin',dict(x=-60,y=0,partId='p'))+'\n'+record('ATTR','name',
        dict(key='Pin Name',parentId='pin',partId='p',value='A',zIndex=None))
    stored=drawn['source']
    canvas=record('CANVAS','CANVAS',dict(originX=0,originY=0))
    drawn['source']+='\n'+canvas
    draw_id=w.store.save('library-drawn-editor',drawn)
    drawn['source']=stored.replace('"zIndex": null','"zIndex": 2')
    prior=dict(plan_id=key,spec_hash=plan['spec_hash'],library_uuid='personal',state='partial',
               attempted_creates=['symbol'],stage='saving_symbol',warnings=[],
               assets=dict(symbol=dict(symbol,drawn_artifact_id=draw_id)))
    if fault=='uncertain':
        prior['native_dispatches']={'persist:symbol:sym':dict(attempted_at=1)}
    w.store.library_run(key,prior)
    marker=native_library_metadata(key,plan['spec'],plan)['description']
    meta={'symbol':dict(symbol,name='Button_SYM',description='' if fault=='missing_marker' else marker)}
    pins=[dict(number='1',name='A',type='Passive',x=-60,y=3 if fault=='wrong_pin' else 0,length=20,rotation=0)]
    bbox=[-40,-20,40,22 if fault=='wrong_body' else 20]
    exports={'symbol':dict(symbol,parts=[dict(pins=pins,bbox=bbox)],pin_count=1,pin_numbers=['1'],
                           record_counts=dict(RECT=1),graphics_count=1,source_sha256='a'*64,verified=True),
             'footprint':dict(electrical_pad_count=1,npth_count=0,graphics=[],pad_numbers=['1'],verified=True,
                 pads=[dict(number='1',pad=['RECT',MIL,MIL,0],x=0,y=0,rotation=0,has_hole=False,layer=1,
                            mask_expansion=dict.fromkeys(('topSolderMask','bottomSolderMask',
                                                         'topPasteMask','bottomPasteMask')))])}
    fp=dict(items=[dict(PrimitiveId='pad',PadNumber='1',X=0,Y=0,Rotation=0,Pad=['RECT',MIL,MIL,0],Layer=1)],
            graphics=[],source=record('PAD','pad',dict(num='1',centerX=0,centerY=0,padAngle=0,
                            defaultPad=dict(padType='RECT',width=MIL,height=MIL))))
    fp['source']=record('DOCHEAD','h',dict(uuid='footprint',docType='FOOTPRINT'))+'\n'+fp['source']
    calls=[]
    dispatches=[]
    async def save(p, identity):
        kind,uid=identity['kind'],identity['uuid']
        doc_type=2 if kind=='symbol' else 4
        target=uid+'@personal'
        editor=drawn if kind=='symbol' else fp
        sheet=record('DOCHEAD','sheet',dict(uuid='sheet',docType='SCH_PAGE'))
        async def raw(mode,**values):
            if mode=='libraries':return dict(personal_library='personal')
            if mode=='current':return dict(uuid=uid,documentType=doc_type)
            if mode=='get':return meta[kind]
            if mode=='inspect':return editor
            assert mode=='restore'
            tab=values['tab_id']
            assert tab in ('sheet@project',target)
            current=dict(id=uid,tab_id=target,type=doc_type,project_id=None) if tab==target else dict(
                id='sheet',tab_id=tab,type=1,project_id='project')
            return dict(accepted=True,current=current)
        async def invoke(session,action,parameters,timeout):
            assert action=='api.call'
            path=parameters['path']
            if path=='dmt_EditorControl.getSplitScreenTree':
                return dict(tabs=[dict(tabId=target,data=dict(doctype=doc_type)),
                    dict(tabId='sheet@project',data={'doctype':1,'pid':'project','data-schematic-uuid':'sch',
                                                    'data-model-sheet-uuid':'sheet'})])
            if parameters['document_id']=='sheet':
                assert parameters['project_id']=='project' and path=='sys_FileManager.getDocumentSource'
                return sheet
            assert parameters['expected_library_type']==doc_type and parameters['expected_library_uuid']=='personal'
            if path=='sys_FileManager.getDocumentSource':
                if fault==kind+'_backup':return editor['source']+'\n'+record('TEXT','other',dict(value='change'))
                return editor['source']+'\n'+canvas
            assert path==('sch_Document.save' if kind=='symbol' else 'pcb_Document.save')
            dispatches.append(kind)
            return True
        monkeypatch.setattr(service,'call',invoke)
        return await library_native.operate(w,p,'save',identity,raw)
    async def host(p,mode,**args):
        kind=args.get('kind')
        calls.append((mode,kind))
        if mode=='current':return dict(tabId='sheet@project')
        if mode=='libraries':return dict(personal_library='other' if fault=='other_library' else 'personal',
                                         libraries=[dict(uuid='personal')])
        if mode=='search':
            if kind=='footprint' and fault=='duplicate':
                return [dict(name='Button_FP',uuid='other'),dict(name='Button_FP',uuid='other2')]
            return [meta[kind]] if kind in meta else []
        if mode=='get':return meta[kind]
        if mode=='source':return stored.replace('Button.1','other') if fault=='source' else stored
        if mode=='export':return exports[kind]
        if mode=='adopt':
            assert kind=='symbol' and args['uuid']=='sym' and args['plan_id']==key
            return symbol
        if mode=='classification':return []
        if mode=='create':
            assert kind in ('footprint','device') and kind not in meta
            identity=dict(kind=kind,uuid=kind,libraryUuid='personal')
            meta[kind]=dict(identity,name=args['name'],description=marker,classification=[],
                            association=deepcopy(args.get('association',{})))
            if kind=='device' and fault=='association':meta[kind]['association']['symbol']['uuid']='other'
            return identity
        if mode=='save':return await save(p,args)
        if mode in ('open','close','restore','render'):return dict(accepted=True,base64='AA==')
        if mode=='inspect':
            if kind=='footprint':
                return fp if ('draw','footprint') in calls else dict(items=[],graphics=[],source=record('DOCHEAD','h',{}))
            if fault=='empty' or fault=='late_empty' and calls.count(('inspect','symbol'))>1:
                return dict(items=[],graphics=[],source='')
            result=deepcopy(drawn)
            if fault=='moved':result['items'][0]['Y']=2
            if fault=='editor_drift' and calls.count(('inspect','symbol'))>1:
                result['source']=result['source'].replace('Button.1','other')
            return result
        if mode=='draw':
            assert kind=='footprint'
            return {}
        raise AssertionError(mode)
    w.library_api=host
    w.inspect_device=AsyncMock(return_value=dict(supplierId='',source_sha256='a'*64))
    monkeypatch.setattr(library_classification,'ensure_owned_classification',AsyncMock())
    monkeypatch.setattr(library_export,'inspect_library_export',lambda value,*args:value)
    monkeypatch.setattr(recovery_plans,'inspect_library_export',library_export.inspect_library_export)
    p=dict(session='s',plan_id=key,save_project_id='project',save_schematic_id='sch')
    assert (await w.library_apply(p))['reused'] and not calls
    if fault is None:
        async def read(session,action,args,**kw):
            assert action=='library.operation' and args['mode'] in ('get','export','source')
            return await host({},**args)
        service.call=read
        service.extensions['s']=dict(version='0.3.41')
        report=await service.dispatch('recovery.plan',dict(session='s',plan_id=key,_client={'id':'tester'}))
        assert report['assets']['symbol']['state']=='drawn_export_matches_plan'
        assert not report['replay_allowed'] and not report['current_state_verified']
        assert [step['plan_id'] for step in report['remaining_steps'] if step.get('plan_id')]==[key]*3
        assert w.store.library_run(key)==prior
    if fault in ('symbol_backup','footprint_backup','association'):
        result=await w.library_apply(dict(p,resume=True))
        assert result['state']=='partial'
        if fault=='association':
            assert dispatches==['symbol','footprint'] and 'association' in result['error']
        else:
            assert dispatches==([] if fault=='symbol_backup' else ['symbol'])
            assert 'Source evidence' in result['error']
            assert w.store.get(result['error'].split()[-1])['stage']=='Owned editor changed before library save'
        return
    if fault in ('empty','late_empty','moved','editor_drift'):
        result=await w.library_apply(dict(p,resume=True))
        assert result['state']=='partial'
    elif fault:
        with pytest.raises(ValueError):
            await w.library_apply(dict(p,resume=True))
    else:
        result=await w.library_apply(dict(p,resume=True))
        assert result['state']=='created',result.get('error')
        assert result['assets']['symbol']['drawn_artifact_id']==draw_id
        assert result['assets']['symbol']['verified_save_artifact_id']!=draw_id
        assert result['assets']['symbol']['editor_source_check']['pin_defaults']==1
        assert result['assets']['symbol']['library_source_check']['zero_canvas_omitted']
        assert dispatches==['symbol','footprint']
        for kind in dispatches:
            evidence=w.store.get(result['assets'][kind]['save_scope_artifact_id'])
            assert len(evidence['backups'])==2 and 'sheet' in evidence['backups']
        assert result['assets']['symbol']['uuid']=='sym'
        assert meta['device']['association']=={'symbol':dict(uuid='sym',libraryUuid='personal'),
                                               'footprint':dict(uuid='footprint',libraryUuid='personal')}
        assert [kind for mode,kind in calls if mode=='create']==['footprint','device']
        assert [kind for mode,kind in calls if mode=='draw']==['footprint']
        assert [kind for mode,kind in calls if mode=='save']==['symbol','footprint']
        count=len(calls)
        assert (await w.library_apply(dict(p,resume=True)))['reused'] and len(calls)==count
        return
    assert not {'create','draw','symbol_body','symbol_orient','classify','save'} & {mode for mode,_ in calls}
