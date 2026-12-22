"""Current-host library contracts executed by the backend's guarded workflows.

The installed shell remains a transport for official API calls. These private
operations are not exposed by eda_api_call: ownership, live source, creation
receipts and one-dispatch journals remain mandatory for every library write.
"""
import re
from copy import deepcopy

from .store import fingerprint, now
from .library_identity import has_marker
from .library_sources import require_match
from .text_patch import source_records
from .editor_previews import SYSTEM_LIBRARY, is_read_only_preview

MODES = {'classification', 'save', 'copy_source', 'derive_source', 'copy_mark', 'outline_draw', 'region_draw'}
TYPES = {'symbol':'2', 'footprint':'4', 'device':'3'}
OWNERS = {'symbol':'lib_Symbol', 'footprint':'lib_Footprint', 'device':'lib_Device'}


def body_hash(source):
    return fingerprint([{'key':r['key'],'properties':r['properties']}
                        for r in source_records(source) if r['key'][0]!='DOCHEAD'])


def localized_marker_owner(receipt, plan, kind, uuid, library):
    """Prove ownership before an auto-localized asset has its first marker."""
    ref={'uuid':uuid,'libraryUuid':library}
    source=plan['spec'].get(kind+'_ref')
    asset=receipt.get('assets',{}).get(kind,{})
    candidate=receipt.get('assets',{}).get('device',{}).get('localization_candidates',{}).get(kind,{})
    entry=receipt.get('association_localization',{}).get(kind,{})
    inventory=receipt.get('localization_inventory',{}).get(kind,{})
    evidence=receipt.get('association_sources',{}).get(kind,{})
    valid=(plan['spec'].get('kind')=='device' and plan.get('library_uuid')==library
           and isinstance(source,dict) and source.get('libraryUuid')!=library
           and asset.get('origin')=='native-device-localization'
           and all(asset.get(k)==v for k,v in ref.items()) and asset.get('source_ref')==source
           and candidate=={**ref,'kind':kind,'source_ref':source,'newly_created':True}
           and entry.get('local_ref')==ref and entry.get('source_ref')==source
           and entry.get('newly_created') is True and entry.get('verification',{}).get('verified') is True
           and inventory.get('libraryUuid')==library and inventory.get('source_ref')==source
           and isinstance(inventory.get('items'),list)
           and not any(row.get('uuid')==uuid for row in inventory['items'])
           and evidence.get('source_ref')==source and evidence.get('source_export_artifact_id')
           and entry.get('source_export_artifact_id')==evidence.get('source_export_artifact_id'))
    if not valid:
        raise ValueError('Unmarked localized asset has no complete creation and ownership evidence')
    return source, evidence


def marker_guard_was_undispatched(previous, kind, uuid):
    """Only this known pre-dispatch guard rejection can clear an attempt flag."""
    return (isinstance(previous,dict)
            and previous.get('error')=='ValueError: Library write target has no creation-plan marker'
            and previous.get('stage')=='marking_localized_'+kind
            and previous.get('state')=='partial'
            and f'copy_mark:{kind}:{uuid}' not in previous.get('native_dispatches',{}))


def save_scope(tree, kind, uuid, library, project=None, schematic=None):
    """V4 Save All is allowed only for this owned asset and explicit schematic."""
    if bool(project)!=bool(schematic):
        raise ValueError('Library save needs both save_project_id and save_schematic_id')
    tabs=[]
    def visit(node):
        if not isinstance(node,dict):raise ValueError('Unreadable library save editor tree')
        tabs.extend(node.get('tabs',[]))
        for child in node.get('children',[]):visit(child)
    visit(tree)
    if len(tabs)>200:raise ValueError('Library save scope exceeds its bound')
    result=[]; target=f'{uuid}@{library}'
    for tab in tabs:
        data=tab.get('data') or {};doctype=data.get('doctype')
        if isinstance(doctype,int) and doctype<0:continue
        document=data.get('data-model-sheet-uuid');tab_id=tab.get('tabId')
        if is_read_only_preview(tab):
            result.append({'document_id':document,'tab_id':tab_id,'owned_library':False,'read_only_view':True})
            continue
        # V4 footprint tabs retain the exact UUID@library identity but omit
        # data-model-sheet-uuid after reopening. A contradictory UUID is rejected.
        owned=doctype==int(TYPES[kind]) and document in (None,uuid) and tab_id==target
        if owned:document=uuid
        related=(bool(project) and doctype==1 and data.get('pid')==project
                 and data.get('data-schematic-uuid')==schematic
                 and isinstance(document,str) and tab_id==f'{document}@{project}')
        if not owned and not related:
            raise ValueError('Library Save All would affect a tab outside the owned asset and explicitly selected schematic')
        result.append({'document_id':document,'tab_id':tab_id,'owned_library':owned})
    editable=[row for row in result if not row.get('read_only_view')]
    if len({row['document_id'] for row in editable})!=len(editable):
        raise ValueError('Ambiguous library save document identity')
    if sum(row['owned_library'] for row in result)!=1:
        raise ValueError('Owned library save target is not uniquely opened')
    return sorted(result,key=lambda row:row['tab_id'])


async def operate(w, p, mode, values, raw):
    kind=values.get('kind'); owner=OWNERS.get(kind)
    if not owner:
        raise ValueError('Native library operation needs an exact asset kind')

    async def api(path, args, document='', *, sheet=None):
        pins={}
        if sheet:
            pins=dict(project_id=p['save_project_id'], expected_tab_id=sheet['tab_id'], expected_document_type=1)
        elif document:
            if document!=values['uuid'] or kind not in ('symbol','footprint'):
                raise ValueError('Unexpected library editor target')
            pins=dict(expected_library_uuid=values['libraryUuid'], expected_library_type=int(TYPES[kind]))
        return await w.service.call(p['session'],'api.call',
            {'document_id':document,'path':path,'args':args,**pins},timeout=60)

    def complete_source(source, uuid):
        records=source_records(source)
        heads=[r for r in records if r['key'][0]=='DOCHEAD']
        types={'SYMBOL'} if kind=='symbol' else {'FOOTPRINT','PCB'}
        if len(heads)!=1 or heads[0]['properties'].get('uuid')!=uuid or heads[0]['properties'].get('docType') not in types:
            raise ValueError('Library source identity or format is not confirmed')
        if any(r['key'][0] in {'META','DOCDETAIL','EDIT_HEAD'} for r in records):
            raise ValueError('Unreviewed native library metadata in source')
        return records

    async def owned_scope():
        uuid=values.get('uuid'); library=values.get('libraryUuid')
        if not isinstance(uuid,str) or not isinstance(library,str):
            raise ValueError('Exact library identity is required')
        selected=await raw('libraries')
        if selected.get('personal_library')!=library and not any(
                isinstance(item,dict) and item.get('uuid')==library for item in selected.get('libraries',[])):
            raise ValueError('Library write target is not an explicitly available library')
        meta=await raw('get',kind=kind,uuid=uuid,libraryUuid=library)
        marker=re.search(r'(?:exiaor-eda-mcp|OTool) plan ([a-f0-9]{32}); source:',meta.get('description',''))
        localized_initial=not marker and mode=='copy_mark'
        if not marker and not localized_initial:
            raise ValueError('Library write target has no creation-plan marker')
        key=values.get('plan_id') if localized_initial else marker.group(1)
        if not isinstance(key,str) or not re.fullmatch('[a-f0-9]{32}',key):
            raise ValueError('First localized marker needs its exact creation plan')
        receipt=w.store.library_run(key); plan=w.library_saved_plan(key)
        if marker and not has_marker(meta.get('description'), key, plan):
            raise ValueError('Library creation marker differs from its saved plan')
        if localized_initial:
            if selected.get('personal_library')!=library:
                raise ValueError('First localized marker requires the personal target library')
            source,evidence=localized_marker_owner(receipt or {},plan,kind,uuid,library)
            from .library_workflows import device_association_refs
            from .library_copy import verify_copy
            device=receipt['assets']['device']
            live=await raw('get',kind='device',uuid=device['uuid'],libraryUuid=library)
            if device_association_refs(live,library).get(kind)!={'uuid':uuid,'libraryUuid':library}:
                raise ValueError('Localized asset is no longer associated with its creation device')
            exported=await raw('export',kind=kind,uuid=uuid,libraryUuid=library)
            verify_copy(w.store.get(evidence['source_export_artifact_id']),exported,
                        kind,source,{'uuid':uuid,'libraryUuid':library})
        identity=(receipt or {}).get('assets',{}).get(kind,{})
        if (plan.get('library_uuid')!=library or identity.get('uuid')!=uuid
                or identity.get('libraryUuid')!=library):
            raise ValueError('Library write target is not the object in its creation receipt')
        if values.get('plan_id') not in (None,key):
            raise ValueError('Library write plan does not match its creation marker')
        current=await raw('current')
        if mode!='copy_mark':
            if current.get('uuid')!=uuid or str(current.get('documentType'))!=TYPES[kind]:
                raise ValueError('The exact owned library editor is not active')
            inspected=await raw('inspect',kind=kind,uuid=uuid,libraryUuid=library)
            complete_source(inspected['source'],uuid)
        else:
            inspected=None
        return key,receipt,plan,meta,inspected

    async def dispatch_once(key,receipt,path,args,source=None,dispatch_mode=None):
        token=f'{dispatch_mode or mode}:{kind}:{values["uuid"]}'
        journal=receipt.setdefault('native_dispatches',{})
        prior=journal.get(token)
        expected=body_hash(source) if source is not None else fingerprint(args)
        if prior:
            if prior.get('accepted') is True and prior.get('fingerprint')==expected:
                return {'accepted':True,'confirmed_dispatch_reused':True}
            raise ValueError('Previous native library write is uncertain or changed; no dispatch retry')
        entry={'attempted_at':now(),'fingerprint':expected,'path':path}
        journal[token]=entry;w.store.library_run(key,receipt)
        accepted=await api(path,args,values['uuid'] if mode!='copy_mark' else '')
        if accepted is not True:
            raise ValueError('Native library write was not confirmed; no dispatch retry')
        # Read the latest receipt: the running workflow may have journaled an
        # intervening stage. Keep its fields and this exact dispatch outcome.
        fresh=w.store.library_run(key)
        fresh.setdefault('native_dispatches',{})[token]={**entry,'accepted':True,'confirmed_at':now()}
        w.store.library_run(key,fresh)
        # The caller holds this receipt while journaling subsequent stages.
        receipt['native_dispatches']=deepcopy(fresh['native_dispatches'])
        return {'accepted':True,'persistence':'exact owned library UUID; independent export/reopen still required'}

    if mode=='classification':
        names=values.get('names'); library=values.get('libraryUuid')
        if not isinstance(names,list) or len(names)>2 or any(not isinstance(n,str) or not n.strip() or len(n)>80 for n in names):
            raise ValueError('At most two exact category names are supported')
        if not names:return []
        def contains(tree):
            if not isinstance(tree,list):raise ValueError('Native category tree is unreadable')
            primary=next((r for r in tree if isinstance(r,dict) and r.get('name')==names[0]),None)
            if not primary:return False
            if len(names)==1:return True
            children=primary.get('children')
            if not isinstance(children,list):raise ValueError('Native secondary category tree is unreadable')
            return any(isinstance(r,dict) and r.get('name')==names[1] for r in children)
        args=[library,TYPES[kind]]
        if not contains(await api('lib_Classification.getAllClassificationTree',args)):
            selected=await raw('libraries')
            if selected.get('personal_library')!=library:
                raise ValueError('New categories require the selected personal library')
            accepted=await api('lib_Classification.createClassification',[*args,names])
            if accepted is not True or not contains(await api('lib_Classification.getAllClassificationTree',args)):
                raise ValueError('Native category creation was not confirmed; inspect before retry')
        return list(names)

    if mode=='copy_source':
        if values.get('libraryUuid')!=SYSTEM_LIBRARY or not re.fullmatch('[a-f0-9]{32}',values.get('plan_id','')):
            raise ValueError('Native copy capture requires the exact system-library source and saved plan')
        plan=w.store.get(values['plan_id'])
        if plan['spec'].get('copy_from')!={'uuid':values['uuid'],'libraryUuid':values['libraryUuid']}:
            raise ValueError('Copy source differs from the saved plan')
        current=await raw('current')
        if current.get('uuid')!=values['uuid'] or str(current.get('documentType'))!=TYPES[kind]:
            raise ValueError('Copy source library editor is not active')
        inspected=await raw('inspect',kind=kind,uuid=values['uuid'],libraryUuid=values['libraryUuid'])
        records=complete_source(inspected['source'],values['uuid'])
        if not any(r['key'][0]==('PIN' if kind=='symbol' else 'PAD') for r in records):
            raise ValueError('Copy source has no complete pin/pad geometry')
        return {'source':inspected['source'],'uuid':values['uuid'],'libraryUuid':values['libraryUuid']}

    key,receipt,plan,meta,inspected=await owned_scope()
    if mode=='region_draw':
        if kind!='footprint':raise ValueError('Native regions require an owned footprint')
        from .library_regions import planned, editor_regions, verify_regions
        from .library_workflows import verify_geometry
        fp=plan['spec']['footprint'];expected=planned(fp)
        verify_geometry(kind,fp,inspected,pads_only=True)
        completed=verify_regions(fp,editor_regions(inspected['source']),prefix=True)
        for index,region in enumerate(expected):
            if index<completed:continue
            if region['kind']=='REGION':
                from .library_regions import append_native_region
                source=inspected['source']
                identity=fingerprint({'plan':key,'region':index})[:16]
                updated=append_native_region(source,region,identity)
                verify_regions(fp,editor_regions(updated),prefix=True)
                fresh=await raw('inspect',kind=kind,uuid=values['uuid'],libraryUuid=values['libraryUuid'])
                complete_source(fresh['source'],values['uuid'])
                if body_hash(fresh['source'])!=body_hash(source):raise ValueError('Owned footprint changed before region source reconciliation')
                evidence=w.store.save('library-region-source-backup',{'identity':values,'source':source,'region':region})
                receipt.setdefault('region_source_reconciliation',{})[str(index)]={'backup_artifact_id':evidence,'source_hash':body_hash(source)}
                w.store.library_run(key,receipt)
                await dispatch_once(key,receipt,'sys_FileManager.setDocumentSource',
                                    [updated],updated,dispatch_mode=f'region_editor_source_framed:{index}')
                inspected=await raw('inspect',kind=kind,uuid=values['uuid'],libraryUuid=values['libraryUuid'])
                if verify_regions(fp,editor_regions(inspected['source']),prefix=True)!=index+1:raise ValueError('Native region source write differs')
                continue
            token=f'region:{kind}:{values["uuid"]}:{index}'
            if token in receipt.get('native_dispatches',{}):
                raise ValueError('Previous native region write is uncertain; no dispatch retry')
            polygon=await api('pcb_MathPolygon.createPolygon',[region['paths'][0]],values['uuid'])
            if not isinstance(polygon,dict) or not polygon.get('$handle'):raise ValueError('Native region polygon was not constructed')
            handle={'$handle':polygon['$handle']}
            if region['kind']=='FILL':path='pcb_PrimitiveFill.create';args=[region['layer'],handle,'',0,region['width'],False]
            else:path='pcb_PrimitiveRegion.create';args=[12,handle,region['rules'],'',1,False]
            entry={'attempted_at':now(),'fingerprint':fingerprint(region),'path':path}
            receipt.setdefault('native_dispatches',{})[token]=entry;w.store.library_run(key,receipt)
            result=await api(path,args,values['uuid'])
            if not isinstance(result,dict) or not result.get('PrimitiveId'):raise ValueError('Native region creation was not confirmed; inspect before resume')
            receipt['native_dispatches'][token]={**entry,'accepted':True,'primitive_id':result['PrimitiveId'],'confirmed_at':now()}
            w.store.library_run(key,receipt)
            inspected=await raw('inspect',kind=kind,uuid=values['uuid'],libraryUuid=values['libraryUuid'])
            if verify_regions(fp,editor_regions(inspected['source']),prefix=True)!=index+1:raise ValueError('Native region prefix differs')
        return verify_geometry(kind,fp,inspected)
    if mode=='outline_draw':
        if kind!='footprint':raise ValueError('Native contours require an owned footprint')
        from .library_outlines import contours, equivalent_path
        from .library_workflows import verify_geometry, close
        from .library_spec import MIL
        fp=plan['spec']['footprint']; expected=contours(fp)
        verify_geometry(kind,fp,inspected,pads_only=True)
        def check_prefix(current):
            records=source_records(current['source'])
            polys=[r['properties'] for r in records if r['key'][0]=='POLY']
            if current['graphics'] or len(polys)>len(expected):raise ValueError('Unexpected existing footprint outline geometry')
            for actual,wanted in zip(polys,expected):
                if (actual.get('layerId')!=wanted['layer'] or not close(actual.get('width'),wanted['width'],.001)
                        or not equivalent_path(actual.get('path'),wanted['path'],.001)):
                    raise ValueError('Existing native contour differs from its exact planned prefix')
            return len(polys)
        completed=check_prefix(inspected)
        for index,contour in enumerate(expected):
            token=f'outline:{kind}:{values["uuid"]}:{index}'
            if index<completed:continue
            if token in receipt.get('native_dispatches',{}):
                raise ValueError('Previous native contour write is uncertain; no dispatch retry')
            polygon=await api('pcb_MathPolygon.createPolygon',[contour['path']],values['uuid'])
            if not isinstance(polygon,dict) or not polygon.get('$handle'):raise ValueError('Native outline polygon was not constructed')
            entry={'attempted_at':now(),'fingerprint':fingerprint(contour),'path':'pcb_PrimitivePolyline.create'}
            receipt.setdefault('native_dispatches',{})[token]=entry;w.store.library_run(key,receipt)
            result=await api('pcb_PrimitivePolyline.create',['',contour['layer'],{'$handle':polygon['$handle']},contour['width'],False],values['uuid'])
            if not isinstance(result,dict) or not result.get('PrimitiveId'):raise ValueError('Native contour creation was not confirmed; inspect before resume')
            receipt['native_dispatches'][token]={**entry,'accepted':True,'primitive_id':result['PrimitiveId'],'confirmed_at':now()}
            w.store.library_run(key,receipt)
            inspected=await raw('inspect',kind=kind,uuid=values['uuid'],libraryUuid=values['libraryUuid'])
            if check_prefix(inspected)!=index+1:raise ValueError('Native contour write did not match its exact prefix')
            verify_geometry(kind,fp,inspected,pads_only=True)
        return verify_geometry(kind,fp,inspected,pads_only=bool(fp.get('cutouts') or fp.get('keepouts') or fp.get('apertures')))
    if mode=='save':
        if kind not in {'symbol','footprint'}:raise ValueError('Only geometry library assets use exact source saving')
        source=inspected['source']
        asset=receipt['assets'][kind]
        verified=asset.get('verified_save_artifact_id') or asset.get('drawn_artifact_id')
        if verified:
            require_match(w.store,w.store.get(verified)['source'],source,kind,values['uuid'],
                          'Owned editor differs from the verified drawing')
        w.store.save('library-native-save-backup',{'identity':values,'source':source})
        async def scope():
            tree=await api('dmt_EditorControl.getSplitScreenTree',[])
            return save_scope(tree,kind,values['uuid'],values['libraryUuid'],
                              p.get('save_project_id'),p.get('save_schematic_id'))
        opened=await scope(); backups={}
        owned=next(tab for tab in opened if tab['owned_library'])

        async def restore(tab):
            reply=await raw('restore',tab_id=tab['tab_id'])
            expected=dict(id=tab['document_id'],tab_id=tab['tab_id'],
                          type=int(TYPES[kind]) if tab['owned_library'] else 1,
                          project_id=None if tab['owned_library'] else p['save_project_id'])
            if reply.get('accepted') is not True or reply.get('current')!=expected:
                raise ValueError('Library save tab activation was not confirmed')

        async def capture(tab):
            await restore(tab)
            doc=tab['document_id']
            value=await api('sys_FileManager.getDocumentSource',[],doc,sheet=None if tab['owned_library'] else tab)
            if tab['owned_library']:
                complete_source(value,doc)
            else:
                heads=[r['properties'] for r in source_records(value) if r['key'][0]=='DOCHEAD']
                if len(heads)!=1 or heads[0].get('uuid')!=doc or heads[0].get('docType')!='SCH_PAGE':
                    raise ValueError('Schematic backup does not belong to the selected page')
            return value

        try:
            for tab in opened:
                if tab.get('read_only_view'):continue
                captured=await capture(tab)
                if tab['owned_library']:
                    require_match(w.store,source,captured,kind,values['uuid'],'Owned editor changed before library save')
                backups[tab['document_id']]={'source':captured,'fingerprint':body_hash(captured)}
        finally:
            await restore(owned)
        if await scope()!=opened:
            raise ValueError('Library save scope changed before persistence')
        evidence=w.store.save('library-save-scope-backups',{'scope':opened,'backups':backups})
        # updateDocumentSource is an editor-model update on the current V4 host.
        # Native save is mandatory; exporting the active editor alone does not
        # prove disk/server persistence, so genuine close/reopen remains required.
        accepted=await dispatch_once(key,receipt,'sch_Document.save' if kind=='symbol' else 'pcb_Document.save',
                                     [],source,dispatch_mode='persist')
        try:
            for tab in opened:
                if tab.get('read_only_view'):continue
                captured=await capture(tab)
                doc=tab['document_id']
                require_match(w.store,backups[doc]['source'],captured,kind if tab['owned_library'] else 'sheet',doc,
                              'Scoped document changed while saving; close was not attempted',
                              pin_defaults=tab['owned_library'] and kind=='symbol' and bool(verified))
        finally:
            await restore(owned)
        if await scope()!=opened:
            raise ValueError('Library save scope changed after persistence')
        return {**accepted,'save_scope_artifact_id':evidence,'save_scope_document_ids':sorted(backups)}
    if mode=='derive_source':
        from .library_copy import derive_native_source
        original=w.store.get(receipt['source_native_artifact_id'])
        source_ref=plan['spec']['copy_from']
        if values.get('copy_from')!=source_ref or values.get('target_before_source')!=inspected['source']:
            raise ValueError('Source derivation inputs or live empty target changed')
        expected=derive_native_source(original['source'],inspected['source'],kind,source_ref['uuid'],values['uuid'])
        if values.get('source')!=expected:
            raise ValueError('Source derivation must retain every original native record and the new target head')
        return await dispatch_once(key,receipt,owner+'.updateDocumentSource',
                                   [values['uuid'],values['libraryUuid'],expected],expected)
    if mode=='copy_mark':
        from .library_workflows import native_library_metadata
        expected=native_library_metadata(key,plan['spec'],plan)['description']
        if values.get('description')!=expected:
            raise ValueError('Copy metadata marker differs from its saved plan')
        return await dispatch_once(key,receipt,owner+'.modify',
            [values['uuid'],values['libraryUuid'],meta['name'],meta.get('classification',[]),expected])
    raise ValueError('Unsupported native library operation')
