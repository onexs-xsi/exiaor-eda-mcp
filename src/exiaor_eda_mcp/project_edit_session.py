"""Run a fixed set of schematic jobs against one newly created CLI renderer."""
from secrets import token_urlsafe
from uuid import uuid4

from .config import Settings
from .coordination import normalize_client
from .jlc_hidden import checkpoint
from .store import fingerprint

OPERATIONS = {'graphics': 'schematic.graphics', 'wire': 'schematic.wire',
              'transform': 'component.transform', 'remove': 'schematic.component_remove',
              'annotation': 'schematic.annotation'}


class CopyError(ValueError):
    """A fixed, client-facing explanation without project content, paths or CLI diagnostics."""


def reviewed(request, preview, stored, base, adapter):
    if (preview.get('state') != 'planned' or preview.get('sibling_ids') != []
            or preview.get('verification') != 'folder' or not stored.get('target_fingerprint')
            or preview.get('fingerprint') != stored['fingerprint']):
        raise CopyError('Expected a single-page plan with complete folder evidence')
    # IDs of windows and artifacts are unique to the disposable service.
    # Keep the complete user-facing edit, source and target digests instead.
    plan = {k: v for k, v in preview.items() if k not in ('plan_id', 'job_id')}
    plan['target_fingerprint'] = stored['target_fingerprint']
    token = fingerprint(dict(schema='exiaor.copy-edit.v2', request=request, preview=plan, source=base, adapter=adapter))
    return dict(state='planned', review_token=token, plan=plan)


def authorize(result, operation, token, allow_remove, allow_connectivity):
    if result['review_token'] != token:
        raise CopyError('Review token mismatch. Check the current source, client version and fresh preview')
    if operation == 'remove' and not allow_remove:
        raise CopyError('Removal requires --allow-remove after reviewing the listed parts')
    if result['plan'].get('connectivity_change') and not allow_connectivity:
        raise CopyError('Connection or network changes require --allow-connectivity-change')


def verified(status, page, group):
    data = status.get('result') or {}
    if (status.get('state') != 'finished' or status.get('acceptance') != 'verified_persistence'
            or data.get('persistence_verified') is not True or data.get('current_state_verified') is not True
            or data.get('closed') is not True or data.get('reopened') is not True
            or data.get('document_id') != page or data.get('schematic_id') != group):
        raise CopyError('The copy did not pass native save, close and reopen checks')
    keys = ('fingerprint', 'expected_fingerprint', 'persistence_verified', 'closed', 'reopened',
            'current_state_verified', 'terminal_contacts_preserved', 'terminal_contacts_verified',
            'parts_and_pins_unchanged', 'components_and_pins_unchanged', 'connectivity_changed',
            'placement_receipt_verified', 'replacement_on_disk_verified', 'placement_layout_review_required',
            'network_names_on_disk_verified', 'renamed_marker_ids', 'removed_ids', 'net_visibility_differences')
    proof = {key: data[key] for key in keys if key in data}
    if data.get('removal_on_disk_verified') is True:
        proof['removed_ids'] = [part['primitive_id'] for part in data['removed']]
        proof['removal_on_disk_verified'] = True
    measured = data.get('embedded_devices') or {}
    proof.update({key: measured[key] for key in ('pin_count','wire_count','pin_digest','wire_digest') if key in measured})
    return proof


async def _job(service, client, operation, params):
    receipt = await service.dispatch('job.submit', dict(operation=operation, parameters=params, _client=client))
    key = receipt['job_id']
    task = service.jobs.tasks.get(key)
    if task is not None:
        await task
    status = service.jobs.status(key)
    if status['state'] != 'finished':
        stage = (status.get('progress') or {}).get('stage')
        if not isinstance(stage, str) or stage not in {
            'preflight', 'checking_replacement', 'checking_placement', 'saving', 'waiting_for_persistence',
            'checking_saved_source', 'checking_saved_export', 'closing', 'observing_close', 'reopening',
            'reading_reopened_page', 'checking_readback', 'checking_reopened_export', 'verified',
        }:
            stage = 'job'
        causes = {
            'Reopened source has different record identities': 'record_identity',
            'Unexpected empty wire attribute on reload': 'wire_attribute',
            'Unexpected marker linkage attribute': 'marker_link',
            'Unexpected attribute change on first reload': 'attribute_change',
            'Reopened source differs from the saved source': 'source_mismatch',
            'Native attribute order changed on reload': 'label_order',
            'Reopened schematic identity or save scope changed': 'save_scope',
            'Reopened components differ from the edited native model': 'device_identity',
            'Reopened model did not yield two stable reads': 'unstable_readback',
        }
        error = str(status.get('error') or '').partition(': ')[2]
        reason = causes.get(error, 'native_failure')
        raise CopyError(f'Native {operation} failed at {stage} [{reason}]. No copy published')
    return status


async def _inventory(service, client, target):
    from .schematic_annotations import _view
    from .schematic_graphics import TYPES
    from .schematic_graphics_job import _expected
    from .text_patch import source_records
    result = (await _job(service, client, 'schematic.wire_inventory', target))['result']
    if not result['disk_identity_verified']:
        raise CopyError('This copy lacks independent disk verification')
    w = service.workflows
    parts = await w.api(target,'sch_PrimitiveComponent.getAll')
    current = await w.capture(target)
    if current['fingerprint'] != result['fingerprint']:
        raise CopyError('Page changed while reading the copy')
    types = {record: name for name,(record,_) in TYPES.items()}
    graphics, labels = [], []
    for row in source_records(current['source']):
        kind, key = row['key']
        if kind == 'ATTR' and row['properties'].get('key') in ('Name','Designator','NET'):
            data = row['properties']
            if data.get('value'):
                labels.append(dict(primitive_id=key, parent_id=data.get('parentId'), key=data['key'], **_view(data)))
        if kind in types:
            detail = dict(primitive_id=key, kind=types[kind])
            try:
                detail['fields'] = _expected(types[kind],row['properties'])
            except (KeyError, ValueError, TypeError):
                detail['geometry_unavailable'] = True
            if kind == 'TEXT':
                detail['text'] = row['properties'].get('value')
            graphics.append(detail)
    fields = ('PrimitiveId','ComponentType','Designator','Name','Net','X','Y','Rotation','Mirror')
    return dict(state='inspected', components=[{k: item[k] for k in fields if k in item} for item in parts],
                graphics=graphics, annotations=labels, inventory=result)


async def run(window, root, authorized, deadline, base, project, tab, request, token,
              allow_remove, allow_connectivity, exports=None):
    from .service import Service
    if not authorized():
        raise PermissionError('Authorization withdrawn before copy inspection')
    # No network listener, profile migration or persistent backend takeover.
    root.mkdir()
    service = Service(Settings(root, 0, token_urlsafe(32)), private_window=window)
    service.authorized = authorized
    client = normalize_client(dict(id='copy-' + uuid4().hex, name='CLI copy editor'))
    doc = base['document_id']
    target = dict(session=window.session_id, project_id=project, document_id=doc)
    lease = None
    try:
        await service.cli_host.refresh(force=True)
        peer = service.extensions.get(window.session_id)
        if (set(service.extensions) != {window.session_id} or peer.get('render_id') != window.render_id
                or peer.get('document') != dict(id=doc, project_id=project, tab_id=tab, type=1)
                or peer.get('eda_version') != base['eda_version']):
            raise CopyError('Official CLI cannot confirm the private target')
        if not request:
            return await _inventory(service, client, target)
        operation = request['operation']
        lease = await service.dispatch('document.claim', dict(**target, ttl_seconds=600, _client=client))
        from . import copy_steps
        if operation in copy_steps.OPERATIONS:
            from .copy_module import ModuleEditor, run as run_module
            editor = ModuleEditor(service, client, target, base, authorized, deadline, window.index, exports)
            return await run_module(editor, request, token, allow_connectivity)
        report, status = await fixed(service, client, target, request, base, authorized, deadline,
                                     token, allow_remove, allow_connectivity)
        if status is None:
            return report
        proof = verified(status, doc, base['schematic_id'])
        return {**report, 'state': 'verified', 'acceptance': status['acceptance'], 'readback': proof}
    finally:
        try:
            if lease and authorized():
                await service.dispatch('document.release', dict(lease_id=lease['lease_id'], _client=client))
        finally:
            await service.cli_host.close()
            await service.python_executions.close()
            service.store.db.close()


async def fixed(service, client, target, request, base, authorized, deadline, token=None,
                allow_remove=False, allow_connectivity=False, *, simulate=False):
    operation = request['operation']
    params = {k: v for k, v in request.items() if k != 'operation'}
    method = OPERATIONS[operation]
    snapshot = await service.workflows.capture(target)
    preview = (await _job(service, client, method+'_plan',
                          dict(**target, **params, expected_fingerprint=snapshot['fingerprint'],
                               verification='folder')))['result']
    stored = preview if operation == 'annotation' else service.store.get(preview['plan_id'])
    report = reviewed(request, preview, stored, base, service.cli_host.adapter_sha256)
    if token is None and not simulate:
        return report, None
    if simulate:
        # This path only mutates a disposable copy. The enclosing transaction
        # separately binds the request and the measured effects to publication.
        token = report['review_token']
        allow_remove = operation == 'remove'
        allow_connectivity = operation == 'wire'
    authorize(report, operation, token, allow_remove, allow_connectivity)
    checkpoint(None, deadline)
    if not authorized():
        raise PermissionError('Authorization withdrawn or copy edit cancelled')
    options = (dict(changes=params['changes'], expected_fingerprint=snapshot['fingerprint'])
               if operation == 'annotation' else dict(plan_id=preview['plan_id']))
    if operation == 'remove':
        options['allow_remove'] = allow_remove
    if operation == 'wire':
        options['allow_connectivity_change'] = allow_connectivity
    status = await _job(service, client, method+'_apply',
                        dict(**target, exclusive_editor_control=True, **options))
    return report, status
