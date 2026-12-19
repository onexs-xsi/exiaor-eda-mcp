"""Exact category read-back for current native names and stored UUID receipts."""
from copy import deepcopy

from .store import fingerprint, now


def classification_matches(actual, expected):
    if isinstance(expected, list):
        return isinstance(actual, list) and actual == expected
    if isinstance(expected, dict):
        # Old completed receipts can retain UUID indexes. This is persisted
        # evidence validation, not an alternate native API implementation.
        fields = ('primaryClassificationUuid', 'secondaryClassificationUuid')
        return isinstance(actual, dict) and all(actual.get(k) == expected.get(k) for k in fields)
    return False


async def ensure_owned_classification(w,p,key,plan,receipt,kind,identity):
    """Repair only category metadata after independently proving saved geometry."""
    from .library_copy import verify_copy
    from .library_workflows import native_library_metadata
    ref={k:identity[k] for k in ['uuid','libraryUuid']}
    if kind not in {'symbol','footprint'} or ref['libraryUuid']!=plan['library_uuid']:
        raise ValueError('Classification repair needs an exact owned geometry asset')
    recorded=receipt.get('assets',{}).get(kind,{})
    if any(recorded.get(k)!=v for k,v in ref.items()) or not recorded.get('export_artifact_id'):
        raise ValueError('Classification repair has no saved ownership/export receipt')
    libraries=await w.library_api(p,'libraries')
    if libraries.get('personal_library')!=ref['libraryUuid']:
        raise ValueError('Classification repair requires the exact personal target')
    meta=await w.library_api(p,'get',kind=kind,**ref)
    description=native_library_metadata(key,plan['spec'],plan)['description']
    if any(meta.get(k)!=v for k,v in ref.items()) or meta.get('description')!=description:
        raise ValueError('Classification repair target does not match its creation marker')
    live=await w.library_api(p,'export',kind=kind,**ref)
    verify_copy(w.store.get(recorded['export_artifact_id']),live,kind,ref,ref)
    expected=await w.library_api(p,'classification',kind=kind,libraryUuid=ref['libraryUuid'],names=plan['spec']['classification'])
    journal=receipt.setdefault('classification_repairs',{})
    if not classification_matches(meta.get('classification'),expected):
        if journal.get(kind,{}).get('attempted_at'):
            raise ValueError('Previous classification repair is uncertain; no write retry')
        entry={'attempted_at':now(),'expected':deepcopy(expected),
               'metadata_backup':w.store.save('library-classification-backup',meta),
               'export_backup':w.store.save('library-classification-export-backup',live),
               'fingerprint':fingerprint({'metadata':meta,'export':live})}
        journal[kind]=entry;w.store.library_run(key,receipt)
        await w.library_api(p,'adopt',kind=kind,**ref,plan_id=key)
        await w.library_api(p,'classify',kind=kind,**ref,classification=expected)
    after=await w.library_api(p,'get',kind=kind,**ref)
    if not classification_matches(after.get('classification'),expected):
        raise ValueError('Classification repair did not persist')
    def stable(value):
        data={k:v for k,v in value.items() if k not in {'classification','ordinal'}}
        if isinstance(data.get('name'),str):data['name']=data['name'].casefold()
        return data
    if stable(after)!=stable(meta):raise ValueError('Classification repair changed unrelated metadata')
    exported=await w.library_api(p,'export',kind=kind,**ref)
    verification=verify_copy(live,exported,kind,ref,ref)
    recorded.update(classification=deepcopy(expected),classification_metadata_artifact_id=w.store.save('library-classified-metadata',after),
                    classification_export_artifact_id=w.store.save('library-classified-export',exported))
    if kind in journal:journal[kind].update(confirmed_at=now(),verification=verification)
    w.store.library_run(key,receipt)
    return after


async def repair_completed_classification(w,p,key,plan,previous):
    if plan['spec']['kind'] not in {'symbol','footprint'}:
        raise ValueError('Completed category repair is limited to a standalone symbol or footprint plan')
    receipt=deepcopy(previous);kind=plan['spec']['kind']
    try:
        await ensure_owned_classification(w,p,key,plan,receipt,kind,receipt['assets'][kind])
        receipt.update(classification_repair_state='verified',current_state_verified=True)
        w.store.library_run(key,receipt)
        return {**receipt,'reused':True,'note':'Saved geometry was reverified; only the exact category metadata was repaired. No create/draw/save replay.'}
    except Exception as error:
        receipt.update(classification_repair_state='partial',current_state_verified=False,classification_repair_error=str(error))
        w.store.library_run(key,receipt)
        return {**receipt,'state':'partial','warnings':[str(error)],'reused':True}
