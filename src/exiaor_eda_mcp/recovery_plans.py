"""Read-only recovery evidence; producing a plan never executes or retries it."""
from copy import deepcopy

from .library_identity import matches_schema, PLAN_SCHEMA
from .library_export import inspect_library_export
from . import schematic_persistence_review


INCOMPLETE = {'partial', 'delete_partial', 'incomplete', 'failed', 'interrupted',
              'cancelled', 'needs_review', 'needs_attention', 'needs_layout',
              'electrical_failed', 'verification_failed', 'unavailable', 'unknown'}
COMPLETE = {'created', 'updated', 'transformed', 'merged', 'deleted', 'clear',
            'electrical_pass', 'completed', 'verified'}
MAX_STEPS = 100


def business_state(result):
    """An execution finish alone has no business acceptance meaning."""
    return result.get('state', 'unknown') if isinstance(result, dict) else 'unknown'


def _parameters(w, job):
    key = job.get('input_artifact_id')
    if not key:
        return {}
    return w.store.get(key).get('parameters', {})


def prepare_target(w, p):
    """Resolve explicit read scope before the service acquires its normal lock."""
    target = deepcopy(p)
    target.pop('_recovery_plan_id', None)
    session = target.get('session')
    if not isinstance(session, str) or not session.strip():
        raise ValueError('Recovery requires an explicit session')
    peer = w.service.extensions.get(session)
    if not peer or peer.get('updating'):
        raise ValueError('Recovery requires a connected session that is not updating')
    if bool(target.get('job_id')) == bool(target.get('plan_id')):
        raise ValueError('Provide exactly one job_id or plan_id; library plan IDs are not job IDs')
    if target.get('job_id'):
        job = w.store.job(target['job_id'])
        if job.get('operation') in schematic_persistence_review.OPERATIONS and (
                job.get('session') != session or not target.get('_client', {}).get('id')
                or job.get('owner', {}).get('id') != target['_client']['id']):
            raise ValueError('Use the original session and client for schematic persistence recovery')
        parameters = _parameters(w, job)
        plan_id = parameters.get('plan_id') if job.get('operation') == 'library.apply' else None
        if plan_id:
            target['_recovery_plan_id'] = plan_id
        else:
            target['project_id'] = job.get('project_id')
            target['document_id'] = job.get('document_id')
    else:
        plan_id = target['plan_id']
    if plan_id:
        plan = w.store.get(plan_id)
        receipt = w.store.library_run(plan_id)
        if not matches_schema(plan.get('schema'), PLAN_SCHEMA) or not receipt:
            raise ValueError('Recovery needs an existing native library plan and attempt receipt')
        library = plan.get('library_uuid')
        if not library or receipt.get('plan_id') != plan_id or receipt.get('library_uuid') != library:
            raise ValueError('Library plan and receipt identity do not match')
        if receipt.get('spec_hash') and receipt['spec_hash'] != plan.get('spec_hash'):
            raise ValueError('Library plan and receipt specification hashes do not match')
        target.update(library_uuid=library, project_id='library:' + library, document_id=None)
    return target


def _entry(identifier, description, **evidence):
    return {'id': identifier, 'description': description, **evidence}


def _backups(value):
    """Collect references only, without loading or copying backup payloads."""
    found = set()
    def visit(node, depth=0):
        if depth > 12:
            return
        if isinstance(node, dict):
            for key, child in node.items():
                if (key in {'backup_id', 'edit_backup_id', 'backup_artifact_id', 'before_artifact_id'}
                        and isinstance(child, str)):
                    found.add(child)
                elif key in ('backup_ids', 'sibling_backup_ids') and isinstance(child, (list, dict)):
                    values = child.values() if isinstance(child, dict) else child
                    found.update(x for x in values if isinstance(x, str) and x.strip())
                elif isinstance(child, (dict, list)):
                    visit(child, depth + 1)
        elif isinstance(node, list):
            for child in node[:MAX_STEPS]:
                visit(child, depth + 1)
    visit(value)
    return sorted(found)


def _dispatches(receipt, output):
    for token, row in receipt.get('native_dispatches', {}).items():
        item = _entry('native_dispatch.' + token, 'Recorded native dispatch outcome',
                      receipt=deepcopy(row), replay_allowed=False)
        if row.get('accepted') is True:
            output['completed_steps'].append(item)
        elif row.get('rejected') is True and row.get('confirmed_at'):
            output['remaining_steps'].append({**item, 'action': 'review_rejection'})
        else:
            output['unknown_steps'].append(item)
            output['remaining_steps'].append({**item, 'action': 'reconcile_native_receipt',
                'description': 'Reconcile this uncertain native write; do not replay it'})


async def _asset(w, p, kind, asset, prior, expected_refs, *, drawn=None):
    identity = {k: asset.get(k) for k in ('uuid', 'libraryUuid')}
    evidence = {'kind': kind, **identity, 'state': 'exists_unverified',
                'prior_export': deepcopy(prior), 'artifact_ids': {
                    k: v for k, v in asset.items() if k.endswith('_artifact_id')}}
    if not all(identity.values()) or identity['libraryUuid'] != p['library_uuid']:
        return {**evidence, 'state': 'identity_unknown', 'error': 'Incomplete or contradictory asset identity'}
    async def read(mode):
        # Unlike library_api, these reads do not set force_activation, adopt an
        # editor, checkpoint a job, or create a local receipt/artifact.
        return await w.service.call(p['session'], 'library.operation',
            {'mode': mode, 'kind': kind, **identity}, timeout=60)
    try:
        meta = await read('get')
        if not isinstance(meta, dict) or any(meta.get(k) != v for k, v in identity.items()):
            raise ValueError('Fresh native library identity does not match the receipt')
        evidence['metadata_identity_verified'] = True
        exported = await read('export')
        inspected = inspect_library_export(exported, kind, identity['uuid'], identity['libraryUuid'])
        evidence['fresh_export'] = inspected
        if drawn:
            from .library_resume import check_drawn_symbol
            key, plan, receipt = drawn
            proof = check_drawn_symbol(w.store, key, plan, receipt, meta, inspected, await read('source'))
            return {**evidence, 'state': 'drawn_export_matches_plan', 'drawn_geometry': proof,
                    'creation_marker_verified': True, 'save_acknowledged': False, 'reopen_verified': False}
        if kind == 'device':
            from .library_workflows import device_association_refs
            live = device_association_refs(meta, identity['libraryUuid'])
            if not expected_refs or live != expected_refs:
                raise ValueError('Fresh device associations differ from exact expected library identities')
            associations = inspected.get('associations', {})
            if set(associations) != set(expected_refs) or any(
                    associations[k].get('uuid') != v['uuid'] for k, v in expected_refs.items()):
                raise ValueError('Exported device associations differ from the receipt')
            evidence['associations_verified'] = True
            old_associations = (prior or {}).get('associations', {})
            if set(old_associations) != set(associations) or any(
                    not old_associations[k].get('source_sha256')
                    or old_associations[k].get('uuid') != associations[k].get('uuid')
                    or old_associations[k]['source_sha256'] != associations[k].get('source_sha256')
                    for k in associations):
                raise ValueError('Associated device geometry lacks a matching verified prior export')
        if (isinstance(prior, dict) and prior.get('verified') is True
                and prior.get('uuid') == identity['uuid']
                and prior.get('libraryUuid') == identity['libraryUuid']
                and prior.get('source_sha256')
                and prior['source_sha256'] == inspected.get('source_sha256')):
            evidence['state'] = 'verified_persisted'
        elif isinstance(prior, dict) and prior.get('source_sha256'):
            evidence['error'] = 'Fresh geometry or prior identity differs from verified prior export'
        else:
            evidence['error'] = 'Fresh export exists; matching planned geometry has not been independently verified'
    except Exception as error:
        evidence['error'] = f'{type(error).__name__}: {error}'
    return evidence


async def recovery_plan(w, p):
    """Return bounded evidence and proposed next steps. No action is executable here."""
    p = prepare_target(w, p)
    job = w.store.job(p['job_id']) if p.get('job_id') else None
    result = (job or {}).get('result') or {}
    output = {'schema': 'exiaor-eda-mcp-recovery-plan-v1', 'session': p['session'],
              'job_id': p.get('job_id'), 'plan_id': p.get('plan_id') or p.get('_recovery_plan_id'),
              'execution_state': job['state'] if job else 'not_a_job',
              'business_state': business_state(result), 'read_only': True,
              'auto_resume': False, 'replay_allowed': False, 'requires_review': True,
              'completed_steps': [], 'unknown_steps': [], 'remaining_steps': [],
              'backup_ids': [], 'assets': {}, 'current_state_verified': False,
              'scope': {k: p.get(k) for k in ('session', 'project_id', 'document_id', 'library_uuid')}}
    key = output['plan_id']
    if key:
        plan = w.store.get(key); receipt = w.store.library_run(key)
        output.update(business_state=receipt.get('state', 'unknown'), stage=receipt.get('stage'),
                      error=receipt.get('error'), backup_ids=_backups(receipt))
        _dispatches(receipt, output)
        spec = plan['spec']; assets = receipt.get('assets', {})
        from .library_resume import pending_symbol
        review_drawn = (pending_symbol(receipt) and receipt.get('state') == 'partial'
                        and receipt.get('stage') == 'saving_symbol' and spec.get('kind') == 'device'
                        and set(assets) == {'symbol'} and receipt.get('attempted_creates') == ['symbol']
                        and not receipt.get('native_dispatches') and 'footprint' in spec)
        kinds = [kind for kind in ('symbol', 'footprint', 'device')
                 if kind in assets or kind in spec or spec.get('kind') == kind]
        refs = {}
        for kind in ('symbol', 'footprint'):
            ref = spec.get(kind + '_ref') or assets.get(kind)
            if ref:
                refs[kind] = {k: ref.get(k) for k in ('uuid', 'libraryUuid')}
        for kind in kinds:
            asset = assets.get(kind)
            if asset:
                state = await _asset(w, p, kind, asset, asset.get('persisted_export'), refs,
                                     drawn=(key, plan, receipt) if review_drawn and kind == 'symbol' else None)
            else:
                attempted = kind in receipt.get('attempted_creates', []) or receipt.get('stage') == 'creating_' + kind
                state = {'kind': kind, 'state': 'create_outcome_unknown' if attempted else 'not_created'}
            output['assets'][kind] = state
            identifier = kind + '.persisted_geometry'
            if state['state'] == 'verified_persisted':
                output['completed_steps'].append(_entry(identifier, 'Fresh export matches verified prior geometry',
                                                        identity={k: state[k] for k in ('uuid', 'libraryUuid')}))
            elif state['state'] == 'drawn_export_matches_plan':
                output['completed_steps'].append(_entry('symbol.geometry',
                    'The original drawn symbol and a fresh export match the plan and creation marker'))
                output['unknown_steps'].append(_entry('symbol.persistence',
                    'No save dispatch was recorded. Save and reopen are still unverified'))
                output['remaining_steps'].append(_entry('symbol.resume_review',
                    'Review the original save scope, then use library_apply with the same plan_id and resume=True. '
                    'The existing symbol must pass live inspection before saving',
                    action='review_same_plan', plan_id=key, executable=False))
            elif state['state'] == 'not_created' and review_drawn:
                output['remaining_steps'].append(_entry(kind + '.create_review',
                    'Keep this dependency in the original plan. Verify the existing symbol before continuing',
                    action='review_same_plan', plan_id=key, prerequisite='existing_assets_verified', executable=False))
            elif state['state'] == 'not_created':
                output['remaining_steps'].append(_entry(kind + '.create_review',
                    'Review a new creation plan after all existing dependencies are verified',
                    action='prepare_new_creation_plan', prerequisite='existing_assets_verified', executable=False))
            else:
                output['unknown_steps'].append(_entry(identifier, state.get('error') or state['state']))
                output['remaining_steps'].append(_entry(kind + '.reconcile',
                    'Inspect the exact existing object and verify planned geometry before any write',
                    action='reconcile_existing_asset', replay_allowed=False))
        output['remaining_steps'].append(_entry('workflow.acceptance',
            'Review remaining classifications, device associations, save/reopen and final workflow acceptance',
            action='review_acceptance', executable=False))
    elif job and job.get('operation') in schematic_persistence_review.OPERATIONS:
        review = await schematic_persistence_review.observe(w, p, job, _parameters(w, job))
        output.update(backup_ids=_backups(job), schematic_observation=review)
        for name, acknowledged in review['acknowledgements'].items():
            if acknowledged:
                output['completed_steps'].append(_entry(name, 'Recorded at the original job boundary',
                                                       evidence_scope='persisted_receipt_only'))
        if (review.get('transform_review') or {}).get('state') == 'verified_unsaved':
            output['current_state_verified'] = True
            output['completed_steps'].append(_entry('schematic.transform',
                'Original marker and lead match the active source, native contacts and current export. Do not replay.',
                evidence_scope='read_only_unsaved_transform'))
            output['unknown_steps'].append(_entry('schematic.persistence',
                'No save or reopen acknowledged. Review the page before a separate save-only verification.'))
        elif (review.get('export_review') or {}).get('current_export_verified'):
            output['completed_steps'].append(_entry('schematic.current_export',
                'Fresh native model and project export agree with the reviewed and current page sources',
                evidence_scope='read_only_current_export'))
            output['current_state_verified'] = True
            if not review['export_review']['reopen_verified']:
                output['unknown_steps'].append(_entry('schematic.reopen',
                    'Save was acknowledged. The job stopped before closing or reopening the page'))
            output['unknown_steps'].append(_entry('schematic.remote_sync',
                'This non-folder project has no disk persistence or remote synchronization proof'))
        elif job['state'] != 'finished' or result.get('persistence_verified') is not True:
            output['unknown_steps'].append(_entry('schematic.persistence',
                'The original job did not prove save and reopen. A matching active source cannot confirm disk persistence',
                stage=review['last_stage']))
        output['remaining_steps'].append(_entry('schematic.inspect',
            'Review tab state, source comparison and backups before deciding on any further edits',
            action='review_acceptance', executable=False))
    elif job:
        steps = w.store.job_steps(job['id'])['items']
        for step in steps[:MAX_STEPS]:
            if step.get('result_artifact_id'):
                try:
                    step['result'] = w.store.get(step['result_artifact_id'])
                except ValueError as error:
                    step['result_unavailable'] = str(error)
        output['backup_ids'] = _backups([job, *steps])
        for step in steps[:MAX_STEPS]:
            item = _entry(step.get('id', str(step['position'])), 'Recorded workflow step',
                          execution_state=step['state'], result_state=business_state(step.get('result')),
                          evidence=deepcopy(step), evidence_scope='persisted_receipt_only')
            if (step['state'] in {'finished', 'completed'} and item['result_state'] in COMPLETE
                    and (step.get('result') or {}).get('current_state_verified') is not False):
                output['completed_steps'].append(item)
            elif step['state'] in {'pending', 'queued', 'skipped'}:
                output['remaining_steps'].append({**item, 'action': 'review_step', 'executable': False})
            else:
                output['unknown_steps'].append(item)
        if len(steps) > MAX_STEPS:
            output['unknown_steps'].append(_entry('steps.truncated', 'More than 100 recorded steps; inspect job.steps'))
        if not steps:
            output['unknown_steps'].append(_entry('job.result',
                'Stored execution/result is not fresh native acceptance', result_state=business_state(result),
                evidence=deepcopy(result)))
        _dispatches(result, output)
        output['remaining_steps'].append(_entry('job.verify_current_state',
            'Inspect current native document identity, backups and recorded outcomes before preparing any change',
            action='verify_current_state', executable=False))
    output['truncated_steps'] = {}
    for field in ('completed_steps', 'unknown_steps', 'remaining_steps'):
        omitted = max(0, len(output[field]) - (MAX_STEPS - 1))
        if omitted:
            output['truncated_steps'][field] = omitted
            output[field] = output[field][:MAX_STEPS - 1]
    if output['truncated_steps']:
        output['remaining_steps'].append(_entry('evidence.truncated',
            'This bounded response omits recorded steps; inspect source receipts and job.steps before any decision',
            action='inspect_full_receipt', executable=False))
    output['requires_attention'] = bool(output['unknown_steps'] or output['remaining_steps'])
    return output
