"""Copy saved symbols/footprints once; certify all native geometry before marking.

Only explicit document/primitive identities and document/subpart names may vary.
All remaining native fields, including pin names/numbers, text, shapes, layers,
drill data, styles, and attached resource bytes, participate in the comparison.
"""
from copy import deepcopy
from .library_classification import classification_matches
import hashlib
import math
from pathlib import PurePosixPath

from .jobs import JobCancelled
from .library_export import _raw, _members, _source, inspect_library_export, _identity
from .store import fingerprint, now
from .updates import version
from .text_patch import source_records


_PRIMITIVES = {'PIN','ATTR','RECT','CIRCLE','ELLIPSE','ARC','POLY','POLYLINE','POLYGON','LINE','TEXT',
               'IMAGE','BEZIER','PAD','FILL','STRING','REGION','OBJ'}
SYSTEM_LIBRARY = '0819f05c4eef4c71ace90d822a990e87'


def derive_native_source(source, target, kind, source_uuid, target_uuid):
    """Keep the new target identity and every source geometry record verbatim."""
    if kind not in ('symbol','footprint'):
        raise ValueError('Only symbol/footprint native source may be derived')
    def parse(value, uuid):
        if not isinstance(value,str) or not value or len(value)>4*1024*1024:
            raise ValueError('Source derivation requires bounded native editor source')
        records=source_records(value)
        heads=[r for r in records if r['key'][0]=='DOCHEAD']
        native_types={'SYMBOL'} if kind=='symbol' else {'FOOTPRINT','PCB'}
        if len(heads)!=1 or heads[0]['properties'].get('uuid')!=uuid or heads[0]['properties'].get('docType') not in native_types:
            raise ValueError('Source derivation document identity or type differs')
        if any(r['key'][0] in {'META','DOCDETAIL','EDIT_HEAD'} for r in records):
            raise ValueError('Source derivation refuses unreviewed document metadata records')
        return records,heads[0]
    original,_=parse(source,source_uuid);blank,head=parse(target,target_uuid)
    if not any(r['key'][0]==('PIN' if kind=='symbol' else 'PAD') for r in original):
        raise ValueError('Source derivation requires a complete symbol pin or footprint pad source')
    allowed={'DOCHEAD','CANVAS','PART'} if kind=='symbol' else {
        'DOCHEAD','CANVAS','LAYER','LAYER_PHYS','ACTIVE_LAYER','RULE_TEMPLATE','RULE',
        'PRIMITIVE','SILK_OPTS','PREFERENCE','ATTR'}
    if any(r['key'][0] not in allowed for r in blank):
        raise ValueError('Source derivation target is not empty; no geometry overwrite was attempted')
    if kind=='symbol':
        parts=[r for r in blank if r['key'][0]=='PART']
        if (len(parts)!=1 or set(parts[0]['properties'])!={'title'}
                or not isinstance(parts[0]['properties']['title'],str) or not parts[0]['properties']['title']):
            raise ValueError('Source derivation requires the observed single empty PART template')
        if any(set(r['properties'])-{'originX','originY'} or any(type(v) not in (int,float) or v!=0 for v in r['properties'].values())
               for r in blank if r['key'][0]=='CANVAS'):
            raise ValueError('Empty symbol canvas template changed')
    else:
        attributes=[r['properties'] for r in blank if r['key'][0]=='ATTR']
        if len(attributes)>1 or any(p.get('key')!='Footprint' or p.get('parentId')!=''
                or p.get('keyVisible') is not False or p.get('valueVisible') is not False
                or p.get('x') is not None or p.get('y') is not None for p in attributes):
            raise ValueError('Empty footprint target contains non-template attributes')
        if any(set(r['properties'])-{'display','pick'} or any(type(v) is not bool for v in r['properties'].values())
               for r in blank if r['key'][0]=='PRIMITIVE'):
            raise ValueError('Empty footprint primitive-visibility template changed')
    return '|\n'.join([head['raw'],*[r['raw'] for r in original if r['key'][0]!='DOCHEAD']])


def _native_body(value):
    return [{'key':r['key'],'properties':r['properties']} for r in source_records(value) if r['key'][0]!='DOCHEAD']


def _numbers(value):
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError('Non-finite native copy field')
        return int(value) if value.is_integer() else value
    if isinstance(value, list):
        return [_numbers(item) for item in value]
    if isinstance(value, dict):
        return {key:_numbers(item) for key,item in value.items()}
    return value


def copy_geometry(file_value, kind, identity):
    """Canonicalize narrowly typed identities; retain every geometric field."""
    if kind not in ('symbol','footprint'):
        raise ValueError('Only symbol and footprint geometry can be copied')
    uuid = _identity(identity.get('uuid'), 'copy asset UUID')
    library = _identity(identity.get('libraryUuid'), 'copy library UUID')
    inspection = inspect_library_export(file_value, kind, uuid, library)
    members = _members(_raw(file_value))
    _, rows = _source(members, kind, uuid)
    maps, scope, ordinal = {}, -1 if kind=='symbol' else 0, 0
    for row in rows:
        if row[0]=='PART':
            scope+=1
        elif row[0] in _PRIMITIVES:
            if len(row)<2 or not isinstance(row[1],str) or not row[1]:
                raise ValueError('Copied primitive has no bounded identity')
            key=(scope,row[1])
            if key in maps:
                raise ValueError('Copied source repeats a primitive identity')
            maps[key]=f'primitive-{ordinal}';ordinal+=1
    canonical=[];scope=-1 if kind=='symbol' else 0
    for original in rows:
        row=deepcopy(original)
        if row[0]=='HEAD':
            if len(row)!=2 or not isinstance(row[1],dict):
                raise ValueError('Unsupported copied source HEAD')
            head=row[1]
            if head.get('uuid') not in (None,'',uuid):
                raise ValueError('Copied source HEAD belongs to another identity')
            head.pop('uuid',None)
            for field in ('name','title'):
                if field in head:
                    if head[field] is not None and not isinstance(head[field],str):
                        raise ValueError('Invalid copied source name field')
                    head.pop(field)
        elif row[0]=='PART':
            scope+=1;row[1]=f'part-{scope}'
        elif row[0] in _PRIMITIVES:
            row[1]=maps[(scope,row[1])]
            if row[0]=='ATTR' and len(row)>2 and isinstance(row[2],str) and (scope,row[2]) in maps:
                row[2]=maps[(scope,row[2])]
            # V3 library metadata updates lowercase this hidden root identity
            # label. Only the observed 12-column non-rendered Symbol attribute
            # may vary in case; visible text and pin/linked attributes stay exact.
            if (kind=='symbol' and row[0]=='ATTR' and len(row)==12 and row[2]=='' and row[3]=='Symbol'
                    and isinstance(row[4],str) and all(type(row[i]) is int and row[i]==0 for i in (5,6,9,11))
                    and row[7] is None and row[8] is None and isinstance(row[10],str)):
                row[4]=row[4].casefold()
        canonical.append(_numbers(row))
    extension='.esym' if kind=='symbol' else '.efoo'
    attachments={name:hashlib.sha256(data).hexdigest() for name,data in members.items()
                 if name!=kind+'.json' and not (PurePosixPath(name).suffix.casefold()==extension
                                               and PurePosixPath(name).stem==uuid)}
    geometry={'records':canonical,'attachments':attachments}
    return {'geometry_hash':fingerprint(geometry),'record_count':len(canonical),
            'source_content_hash':fingerprint({'records':_numbers(rows),'attachments':attachments}),
            'pin_numbers':inspection.get('pin_numbers',[]),'pad_numbers':inspection.get('pad_numbers',[]),
            'inspection':inspection,'geometry':geometry}


def verify_copy(source_file, target_file, kind, source_identity, target_identity):
    source=copy_geometry(source_file,kind,source_identity)
    target=copy_geometry(target_file,kind,target_identity)
    if source['geometry_hash']!=target['geometry_hash']:
        raise ValueError('Copied native geometry differs: only document/primitive identities and document/subpart names may change')
    return {'verified':True,'geometry_hash':source['geometry_hash'],'record_count':source['record_count'],
            'pin_numbers':target['pin_numbers'],'pad_numbers':target['pad_numbers'],
            'source_archive_sha256':source['inspection']['archive_sha256'],
            'target_archive_sha256':target['inspection']['archive_sha256'],
            'scope':'All native source fields and attachment bytes, except explicit identities and document/subpart names'}


async def apply_library_copy(workflows,p,plan,previous=None):
    from .library_workflows import native_library_metadata
    key=p['plan_id'];spec=plan['spec'];kind=spec['kind'];library=plan['library_uuid']
    peer=workflows.service.extensions.get(p['session'],{})
    source_identity=spec['copy_from']
    derived=source_identity['libraryUuid']==SYSTEM_LIBRARY
    minimum=(0,1,37) if derived else (0,1,36)
    if version(peer.get('version','0.0.0'))<minimum:
        raise ValueError(f'Native library copy requires EDA runtime {".".join(map(str,minimum))} or newer')
    native_metadata=native_library_metadata(key,spec,plan)
    selected=await workflows.library_api(p,'libraries')
    if selected.get('personal_library')!=library:
        raise ValueError('Native copy target must be the explicitly selected personal library')
    receipt=deepcopy(previous) if previous else {'plan_id':key,'spec_hash':plan['spec_hash'],
        'library_uuid':library,'kind':kind,'mode':'copy','copy_from':source_identity,'state':'applying',
        'assets':{},'started_at':now(),'warnings':[],'owner':deepcopy(p.get('_client'))}
    if receipt.get('mode')!='copy' or receipt.get('copy_from')!=source_identity:
        raise ValueError('Copy receipt does not match the saved source identity')
    strategy='source-derived' if derived else 'native-copy'
    if receipt.get('strategy',strategy)!=strategy or derived and previous and receipt.get('copy_attempted_at'):
        raise ValueError('An already attempted native copy cannot switch to source derivation; use a new plan')
    receipt['strategy']=strategy
    attempted_creates=receipt.setdefault('attempted_creates',[])
    if not isinstance(attempted_creates,list) or any(value not in ('symbol','footprint') for value in attempted_creates):
        raise ValueError('Invalid copy creation-attempt journal')
    receipt.update(state='applying',warnings=[],native_metadata=native_metadata)
    receipt.pop('error',None)
    previous_focus=None

    def journal(stage):
        receipt['stage']=stage;workflows.store.library_run(key,receipt)

    async def metadata(identity):
        value=await workflows.library_api(p,'get',**identity)
        if not isinstance(value,dict) or value.get('uuid')!=identity['uuid'] or value.get('libraryUuid')!=identity['libraryUuid']:
            raise ValueError('Native copy metadata identity differs')
        return value

    def target_metadata(value):
        if str(value.get('name','')).casefold()!=spec['name'].casefold():
            raise ValueError('Copied asset name differs from the plan')
        classification=receipt['classification']
        actual=value.get('classification') or ([] if isinstance(classification,list) else {})
        if not classification_matches(actual,classification):
            raise ValueError('Copied asset classification differs from the plan')

    def record_export(file_value):
        artifact=workflows.store.save('library-copy-export',file_value)
        receipt['assets'][kind]['export_artifact_id']=artifact
        receipt['assets'][kind].setdefault('export_artifact_ids',[]).append(artifact)

    async def derive_once(identity,seen):
        nonlocal previous_focus
        for step in ('derive','save','close'):
            if receipt.get(step+'_attempted_at') and not receipt.get(step+'_confirmed_at'):
                raise ValueError(f'Previous {step} outcome is unconfirmed; no write/close retry was made')
        if receipt.get('create_attempted_at') and not identity:
            raise ValueError('Previous create outcome is unknown; no create retry was made')
        previous_focus=await workflows.library_api(p,'current')
        receipt['previous_focus']=deepcopy(previous_focus);journal('source_editor_read')
        await workflows.library_api(p,'open',kind=kind,**source_identity)
        source_editor=await workflows.library_api(p,'inspect',kind=kind,**source_identity)
        captured=await workflows.library_api(p,'copy_source',kind=kind,**source_identity,plan_id=key)
        if not isinstance(captured,dict) or captured.get('source')!=source_editor.get('source'):
            raise ValueError('Source editor changed during read-only source capture')
        if receipt.get('source_native_artifact_id'):
            prior=workflows.store.get(receipt['source_native_artifact_id'])
            if _native_body(prior['source'])!=_native_body(captured['source']):
                raise ValueError('Recorded source editor geometry changed; source derivation was not repeated')
        receipt['source_editor_artifact_id']=workflows.store.save('library-copy-source-editor',source_editor)
        receipt['source_native_artifact_id']=workflows.store.save('library-copy-native-source',captured)
        journal('native_source_captured')
        if not identity:
            classification=await workflows.library_api(p,'classification',kind=kind,libraryUuid=library,names=spec['classification'])
            receipt['classification']=classification
            if kind not in attempted_creates:attempted_creates.append(kind)
            receipt['create_attempted_at']=now();journal('creating_'+kind)
            returned=await workflows.library_api(p,'create',kind=kind,libraryUuid=library,name=spec['name'],
                classification=classification,description=native_metadata['description'],plan_id=key)
            if (not isinstance(returned,dict) or returned.get('kind')!=kind or returned.get('libraryUuid')!=library
                    or not isinstance(returned.get('uuid'),str) or not returned['uuid']):
                raise ValueError('Create returned no valid target identity; no create retry was made')
            identity={name:returned[name] for name in ('kind','uuid','libraryUuid')}
            receipt['assets'][kind]=identity;journal('created_empty_'+kind)
            if identity['uuid'] in seen:
                receipt['copy_identity_rejected']=True
                raise ValueError('Create returned a preexisting target identity; no source was written')
        else:
            identity={name:identity[name] for name in ('kind','uuid','libraryUuid')}
        target=await metadata(identity);target_metadata(target)
        if target.get('description')!=native_metadata['description']:
            raise ValueError('New source-derived target lacks its exact plan/source marker')
        await workflows.library_api(p,'adopt',**identity,plan_id=key)
        await workflows.library_api(p,'open',**identity)
        before=await workflows.library_api(p,'inspect',**identity)
        if receipt.get('derive_confirmed_at'):
            prior_source=workflows.store.get(receipt['derived_source_artifact_id'])['source']
            if _native_body(before['source'])!=_native_body(prior_source):
                raise ValueError('Previously derived target changed; no further save or close was attempted')
        if not receipt.get('derive_confirmed_at'):
            receipt['assets'][kind]['before_artifact_id']=workflows.store.save('library-copy-empty-target',before)
            source=derive_native_source(captured['source'],before['source'],kind,source_identity['uuid'],identity['uuid'])
            receipt['derived_source_artifact_id']=workflows.store.save('library-copy-derived-source',{'source':source})
            receipt['derive_attempted_at']=now();journal('deriving_'+kind)
            accepted=await workflows.library_api(p,'derive_source',**identity,copy_from=source_identity,plan_id=key,
                source=source,target_before_source=before['source'])
            if not isinstance(accepted,dict) or accepted.get('accepted') is not True:
                raise ValueError('Host did not confirm source derivation; no source-write retry was made')
            after=await workflows.library_api(p,'inspect',**identity)
            receipt['assets'][kind]['derived_artifact_id']=workflows.store.save('library-copy-derived-editor',after)
            if _native_body(after['source'])!=_native_body(source):
                raise ValueError('Derived editor geometry differs from the complete source records')
            receipt['derive_confirmed_at']=now();journal('source_derived')
        if not receipt.get('save_confirmed_at'):
            receipt['save_attempted_at']=now();journal('saving_'+kind)
            saved=await workflows.library_api(p,'save',**identity)
            if not isinstance(saved,dict) or saved.get('accepted') is not True:
                raise ValueError('Host did not confirm derived target save; no save retry was made')
            # An export independently proves persistence before closing.
            saved_file=await workflows.library_api(p,'export',**identity);record_export(saved_file)
            receipt['assets'][kind]['verification']=verify_copy(source_file,saved_file,kind,source_identity,identity)
            receipt['save_confirmed_at']=now();journal('derived_save_verified')
        if not receipt.get('close_confirmed_at'):
            receipt['close_attempted_at']=now();journal('closing_saved_'+kind)
            closed=await workflows.library_api(p,'close',**identity)
            if not isinstance(closed,dict) or closed.get('accepted') is not True or closed.get('tab_absent') is not True:
                raise ValueError('A true library tab close was not confirmed; no close retry was made')
            receipt['close_confirmed_at']=now();journal('derived_tab_closed')
        await workflows.library_api(p,'open',**identity)
        reopened=await workflows.library_api(p,'inspect',**identity)
        receipt['assets'][kind]['reopened_artifact_id']=workflows.store.save('library-copy-reopened-editor',reopened)
        expected_source=workflows.store.get(receipt['derived_source_artifact_id'])['source']
        if _native_body(reopened['source'])!=_native_body(expected_source):
            raise ValueError('Source-derived geometry changed after genuine close and reopen')
        reopened_file=await workflows.library_api(p,'export',**identity);record_export(reopened_file)
        receipt['assets'][kind]['verification']=verify_copy(source_file,reopened_file,kind,source_identity,identity)
        receipt['reopened_verified_at']=now();journal('derived_reopen_verified')
        return identity

    try:
        if receipt.get('copy_identity_rejected'):
            raise ValueError('A prior copy returned a preexisting identity; automatic recovery is refused')
        identity=receipt['assets'].get(kind)
        if receipt.get('copy_attempted_at') and not identity:
            raise ValueError('Previous copy outcome is unknown; no copy retry was made. Inspect native results before any new plan')
        seen=set();found=[]
        for page in range(1,11):
            rows=await workflows.library_api(p,'search',kind=kind,libraryUuid=library,classification=[],query='',page=page)
            if not isinstance(rows,list) or len(rows)>100:
                raise ValueError('Copy target enumeration returned an invalid page')
            for item in rows:
                if not isinstance(item,dict) or not isinstance(item.get('uuid'),str) or not item['uuid'] or item.get('libraryUuid')!=library or item['uuid'] in seen:
                    raise ValueError('Copy target enumeration has ambiguous identities or repeated pages')
                seen.add(item['uuid'])
                if str(item.get('name','')).casefold()==spec['name'].casefold():found.append(item['uuid'])
            if len(rows)<100:break
        else:raise ValueError('Copy target library exceeds the bounded duplicate-name check')
        if found and (not identity or found!=[identity['uuid']]):
            raise ValueError('A library asset with the requested copy name already exists')
        if receipt.get('source_export_artifact_id'):
            source_file=workflows.store.get(receipt['source_export_artifact_id'])
        else:
            source_meta=await metadata({'kind':kind,**source_identity})
            source_file=await workflows.library_api(p,'export',kind=kind,**source_identity)
            source_geometry=copy_geometry(source_file,kind,source_identity)
            receipt.update(source_export_artifact_id=workflows.store.save('library-copy-source',source_file),
                           source_metadata_artifact_id=workflows.store.save('library-copy-source-metadata',source_meta),
                           source_geometry_hash=source_geometry['geometry_hash'],
                           source_content_hash=source_geometry['source_content_hash'])
            journal('source_verified')
        if copy_geometry(source_file,kind,source_identity)['geometry_hash']!=receipt.get('source_geometry_hash'):
            raise ValueError('Persisted copy source evidence changed')
        if receipt.get('source_content_hash') and copy_geometry(source_file,kind,source_identity)['source_content_hash']!=receipt['source_content_hash']:
            raise ValueError('Persisted source identities or native record contents changed')
        if derived:
            identity=await derive_once(identity,seen)
        elif not identity:
            classification=await workflows.library_api(p,'classification',kind=kind,libraryUuid=library,names=spec['classification'])
            receipt['classification']=classification
            if kind not in attempted_creates:attempted_creates.append(kind)
            receipt['copy_attempted_at']=now();journal('copying_'+kind)
            returned=await workflows.library_api(p,'copy',kind=kind,libraryUuid=library,copy_from=source_identity,
                                                 name=spec['name'],classification=classification,plan_id=key)
            if (not isinstance(returned,dict) or returned.get('kind')!=kind or returned.get('libraryUuid')!=library
                    or not isinstance(returned.get('uuid'),str) or not returned['uuid']):
                raise ValueError('Copy returned no valid new identity; no copy retry was made')
            identity={name:returned[name] for name in ('kind','uuid','libraryUuid')}
            receipt['assets'][kind]=identity;journal('copied_'+kind)
            if identity['uuid'] in seen:
                receipt['copy_identity_rejected']=True
                raise ValueError('Copy returned a preexisting target identity; no metadata was changed')
        else:
            identity={name:identity[name] for name in ('kind','uuid','libraryUuid')}
        target_meta=await metadata(identity)
        target_metadata(target_meta)
        target_file=await workflows.library_api(p,'export',**identity)
        record_export(target_file)
        checked=verify_copy(source_file,target_file,kind,source_identity,identity)
        receipt['assets'][kind]['verification']=checked;journal('copy_geometry_verified')
        if target_meta.get('description')!=native_metadata['description']:
            if receipt.get('mark_attempted_at'):
                raise ValueError('Previous copy marker outcome is unconfirmed; no metadata write retry was made')
            receipt['mark_attempted_at']=now();journal('marking_'+kind)
            await workflows.library_api(p,'copy_mark',**identity,plan_id=key,description=native_metadata['description'])
            target_meta=await metadata(identity)
            if target_meta.get('description')!=native_metadata['description']:
                raise ValueError('Copied asset plan/source marker did not persist')
            target_metadata(target_meta)
        receipt['assets'][kind]['verification']={'verified':False,'scope':'Final independent export is pending'}
        final_file=await workflows.library_api(p,'export',**identity)
        record_export(final_file)
        receipt['assets'][kind]['verification']=verify_copy(source_file,final_file,kind,source_identity,identity)
        target_meta=await metadata(identity)
        target_metadata(target_meta)
        if target_meta.get('description')!=native_metadata['description']:
            raise ValueError('Copied asset plan/source marker changed before final verification')
        receipt['assets'][kind]['metadata_artifact_id']=workflows.store.save('library-copy-metadata',target_meta)
        # The source editor is only read, never modified. A repeat export
        # also catches accidental source changes during the copy transaction.
        source_after=await workflows.library_api(p,'export',kind=kind,**source_identity)
        receipt['source_after_artifact_id']=workflows.store.save('library-copy-source-after',source_after)
        source_before_content=copy_geometry(source_file,kind,source_identity)['source_content_hash']
        if copy_geometry(source_after,kind,source_identity)['source_content_hash']!=source_before_content:
            raise ValueError('Source library geometry changed during copying; inspect both saved exports')
        source_meta_after=await metadata({'kind':kind,**source_identity})
        source_meta_before=workflows.store.get(receipt['source_metadata_artifact_id'])
        preserved=('uuid','libraryUuid','libraryType','type','name','description','classification','association','property','otherProperty','subPartNames')
        if fingerprint({key:source_meta_after.get(key) for key in preserved})!=fingerprint({key:source_meta_before.get(key) for key in preserved}):
            raise ValueError('Source library metadata changed during copying; no automatic recovery was attempted')
        receipt.update(state='created',finished_at=now(),current_state_verified=True,
                       scope='Independent saved copy geometry and numbering; manufacturing and placement acceptance are separate')
        receipt[kind+'_ref']={name:identity[name] for name in ('uuid','libraryUuid')}
        receipt['usage']=f'This is a saved copied {kind}. Use {kind}_ref when creating a device; copying alone does not place it.'
        workflows.store.library_preference('last_library',library)
        journal('complete')
    except BaseException as error:
        receipt.update(state='partial',error=f'{type(error).__name__}: {error}',finished_at=now())
        journal('copy_incomplete')
        if isinstance(error,JobCancelled) or not isinstance(error,Exception):raise
    finally:
        if previous_focus and previous_focus.get('tabId'):
            try:
                restored=await workflows.library_api({k:v for k,v in p.items() if k!='_job_id'},'restore',tab_id=previous_focus['tabId'])
                if not isinstance(restored,dict) or restored.get('accepted') is not True:
                    raise ValueError('Host did not confirm previous editor focus')
                receipt['focus_restored']=True;journal(receipt['stage'])
            except Exception as error:
                receipt.update(state='partial',current_state_verified=False)
                receipt['warnings'].append(f'Could not restore previous focus: {error}')
                journal('focus_restore_failed')
    return receipt
