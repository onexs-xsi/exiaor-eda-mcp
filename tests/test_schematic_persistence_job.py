"""Exercise job ownership, editor boundaries and persistence with a synthetic CLI peer."""
import json

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.document_source import content_fingerprint, parse_source
from exiaor_eda_mcp.mcp_server import create_server
from exiaor_eda_mcp.service import Service


OWNER = {'id': 'tester'}
TARGET = dict(session='host', project_id='project', document_id='a')
DOC = dict(id='a', type=1, project_id='project', tab_id='a@project')
SOURCE = ('{"type":"DOCHEAD"}||{"docType":"SCH_PAGE","uuid":"a"}|'
          '{"type":"COMPONENT","id":"c"}||{"x":0,"y":0}|'
          '{"type":"TEXT","id":"t"}||{"value":"edited"}|')
EXPECTED = content_fingerprint(parse_source(SOURCE, DOC, 'sch'))
PARAMS = dict(**TARGET, expected_fingerprint=EXPECTED, exclusive_editor_control=True)
OP = 'schematic.save_reopen_verify'


class Native:
    extra_recovery_reads = ()

    def __init__(self, service):
        self.service = service
        self.writes = []
        self.reads = 0
        self.failure = None
        self.open = True
        self.reopened = False
        self.clock = 0
        service.coordinator._clock = lambda: self.clock

    async def __call__(self, session, action, p, **kwargs):
        assert session == 'host'
        locked = self.service.coordinator.current()
        if locked['operation'] == 'recovery.plan':
            assert locked['document_id'] == 'a'
            assert action == 'documents.list' or (action == 'api.call' and p['path'] in {
                'dmt_SelectControl.getCurrentDocumentInfo', 'sys_FileManager.getDocumentSource',
                *self.extra_recovery_reads})
        else:
            assert locked['document_id'] is None
        fail = self.failure
        if action == 'documents.list':
            tabs = [dict(tab_id='home', type=-1, split_screen_id='main')]
            if self.open:
                tabs.append(dict(tab_id='a@project', type=1, project_id='project',
                                 document_id='a', split_screen_id='main'))
            if fail == 'sibling':
                tabs.append(dict(tab_id='b@project', type=1, project_id='project',
                                 document_id='b', split_screen_id='main'))
            return dict(current=DOC if self.open else None, tabs=tabs, warnings=[])
        if action == 'documents.activate':
            assert not self.open
            self.writes.append('open')
            if fail == 'open':
                raise TimeoutError('Unknown reopen outcome')
            self.reopened = self.open = True
            return {'current': DOC}
        if action == 'schematic.native':
            if p['mode'] == 'canvas':
                return dict(document=DOC, canvas=dict(state='ready'))
            assert p['mode'] == 'persist' and p['doc_ids'] == ['a']
            if fail == 'expired':
                self.clock += 1000
            if fail == 'window':
                self.service.extensions[session]['instance_id'] = 'replacement'
            state = fail if fail in ('not_applicable', 'unconfirmed') else 'persisted'
            return dict(document=DOC, persistence={'state': state})
        assert action == 'api.call'
        path = p['path']
        if path == 'dmt_SelectControl.getCurrentDocumentInfo':
            if not self.open or fail == 'closed':
                return None
            return dict(uuid='a', parentProjectUuid='project', documentType=3 if fail == 'pcb' else 1,
                        tabId='a@project')
        if path == 'dmt_Schematic.getCurrentSchematicInfo':
            return dict(uuid='sch', parentProjectUuid='project', page=[{'uuid':'a'}, {'uuid':'b'}])
        if path == 'dmt_EditorControl.getTabsBySplitScreenId':
            tabs = [dict(tabId='home', data={'doctype':-1})]
            for doc in ['a', 'b'] if fail == 'sibling' else ['a']:
                tabs.append(dict(tabId=doc+'@project', data={
                    'doctype':1, 'pid':'project', 'data-model-sheet-uuid':doc, 'data-schematic-uuid':'sch'}))
            return dict(projection=p['result_projection'], tabs=tabs)
        if path == 'sch_SourceDocument.getPersistState':
            return dict(ok=True, value={'isFolder': fail != 'remote'})
        if path == 'sys_FileManager.getDocumentSource':
            self.reads += 1
            changed = (fail == 'backup' and self.reads == 2 or fail == 'pre_save' and self.reads == 3
                       or fail == 'post_save' and self.writes or fail == 'reopened' and self.reopened)
            return SOURCE.replace('edited', 'other') if changed else SOURCE
        if path == 'sch_PrimitiveComponent.getAllPrimitiveId':
            return [] if fail == 'missing_native' else ['c']
        if path == 'sch_PrimitiveComponent.get':
            return [dict(PrimitiveId='c', ComponentType='part',
                         X=1 if fail == 'native' and self.reopened else 0)]
        if path == 'sch_Document.save':
            self.writes.append('save')
            if fail == 'cancel':
                self.service.jobs.cancel(self.service.coordinator.current()['job_id'])
            return fail != 'save'
        assert path == 'dmt_EditorControl.closeDocument' and p['args'] == ['a@project']
        self.writes.append('close')
        self.open = fail == 'close'
        return not self.open


@pytest.fixture
def service(tmp_path):
    svc = Service(Settings(tmp_path, 0, 'test'))
    svc.extensions['host'] = dict(version='0.3.13', transport='official-cli', instance_id='window',
                                  delivery_protocol=1, document=DOC.copy())
    svc.call = Native(svc)
    yield svc
    svc.store.db.close()


async def submit(service, **extra):
    await service.coordinator.claim('host', 'project', 'a', OWNER, 300)
    receipt = await service.dispatch('job.submit', dict(
        _client=OWNER, operation=OP, parameters={**PARAMS, **extra}))
    key = receipt['job_id']
    await service.jobs.tasks[key]
    return service.jobs.status(key)


async def test_mcp_save_reopen_uses_a_persistent_job_and_returns_a_verifiable_backup(service):
    async def request(settings, op, parameters, **kwargs):
        return await service.dispatch(op, {**parameters, '_client': OWNER})
    server = create_server(service.settings, request_handler=request)
    lease = await service.coordinator.claim('host', 'project', 'a', OWNER, 300)
    response = await server.call_tool('schematic_save_reopen_verify', PARAMS)
    key = response.structured_content['job_id']
    await service.jobs.tasks[key]
    status = service.jobs.status(key)
    assert status['state'] == 'finished', status.get('error')
    result = status['result']
    assert result['lease_id'] == lease['lease_id'] and result['state'] == 'verified'
    assert result['closed'] and result['reopened'] and result['native_persistence']['state'] == 'persisted'
    assert result['persistence_verified'] and status['acceptance'] == 'verified_persistence'
    assert service.store.get(result['artifact_id'])['fingerprint'] == EXPECTED
    assert service.store.get(result['backup_id'])['source'] == SOURCE
    assert SOURCE not in json.dumps(status) and 'edited' not in json.dumps(result)
    assert service.call.writes == ['save', 'close', 'open']


async def test_mcp_place_then_save_non_folder_with_existing_non_pcb_part(service, monkeypatch):
    from unittest.mock import AsyncMock
    from exiaor_eda_mcp import embedded_devices, schematic_project_evidence
    from test_component_placement_flags import NativePlacement, descriptor

    placement = NativePlacement({})
    original = dict(PrimitiveId='c', ComponentType='part', UniqueId='original', Designator='C3',
                    AddIntoPcb=False, AddIntoBom=False)
    schematic = dict(uuid='sch', parentProjectUuid='project', page=[{'uuid': 'a'}])

    class Project(Native):
        async def __call__(self, session, action, p, **kwargs):
            path, args = p.get('path', ''), p.get('args', [])
            assert 'ManufactureData' not in path and 'Netlist' not in path
            if self.service.coordinator.current()['operation'] == 'component.place':
                assert self.service.coordinator.current()['document_id'] == 'a'
                if action == 'documents.ready':
                    return {'current': DOC}
                if path == 'dmt_SelectControl.getCurrentDocumentInfo':
                    return dict(uuid='a', parentProjectUuid='project', documentType=1, tabId='a@project')
            if path == 'sch_SourceDocument.getPersistState':
                return dict(ok=True, value={'isFolder': False})
            if action == 'schematic.native' and p['mode'] == 'persist':
                return dict(document=DOC, persistence=dict(state='not_applicable'))
            if path == 'dmt_Board.getAllBoardsInfo':
                return [dict(schematic=schematic)]
            if path in ('dmt_Schematic.getCurrentSchematicInfo', 'dmt_Schematic.getSchematicInfo'):
                return schematic
            if path == 'sys_FileManager.getDocumentSource':
                return SOURCE + ''.join(json.dumps(dict(type='COMPONENT', id=pid)) + '|'
                                        for pid in placement.instances)
            if path == 'sch_PrimitiveComponent.getAllPrimitiveId':
                return ['c', *placement.instances]
            if path == 'sch_PrimitiveComponent.get' and isinstance(args[0], list):
                return [original if k == 'c' else placement.instances[k] for k in args[0]]
            if path.startswith(('sch_Primitive', 'lib_Device.')):
                result = await placement.api(p, path, args)
                if path == 'sch_PrimitiveComponent.create':
                    placement.instances[result['PrimitiveId']]['Component'] = dict(args[0])
                return result
            return await super().__call__(session, action, p, **kwargs)

    service.call = Project(service)
    service.workflows.inspect_device = placement.inspect
    service.workflows.finish_visual_write = AsyncMock(return_value={'state': 'clear'})
    capture = AsyncMock(return_value=dict(all_parts_verified=True, project_export_identity_verified=True))
    monkeypatch.setattr(embedded_devices, 'capture', capture)
    compare = AsyncMock(return_value=dict(objects=17, exported_page_digest='1'*64))
    monkeypatch.setattr(schematic_project_evidence, 'compare_export', compare)

    async def request(settings, op, parameters, **kwargs):
        return await service.dispatch(op, {**parameters, '_client': OWNER})

    server = create_server(service.settings, request_handler=request)
    await service.coordinator.claim('host', 'project', 'a', OWNER, 300)

    async def job(tool, **fields):
        reply = await server.call_tool(tool, {**TARGET, **fields})
        key = reply.structured_content['job_id']
        await service.jobs.tasks[key]
        status = service.jobs.status(key)
        assert status['state'] == 'finished', status.get('error')
        return key, status['result']

    key, placed = await job('component_place', components=[
        descriptor(x=i * 100, designator=f'L{i}') for i in range(1, 16)])
    assert placed['state'] == 'completed' and len(placed['created']) == 15 and not service.call.writes
    _, saved = await job('schematic_save_reopen_verify', placement_job_id=key, verification='project_export',
                         expected_fingerprint=placed['after_fingerprint'], exclusive_editor_control=True)
    assert saved['placement_receipt_verified'] and saved['placement_ids'] == sorted(placement.instances)
    assert saved['editor_roundtrip_verified'] and saved['project_export_verified']
    assert not saved['persistence_verified'] and compare.await_count == 2
    assert capture.await_args_list[0].kwargs['placed'] == saved['placement_ids']
    assert service.call.writes == ['save', 'close', 'open']


@pytest.mark.parametrize('change', [
    dict(exclusive_editor_control=1), dict(exclusive_editor_control=False),
    dict(expected_fingerprint='wrong'), dict(project_id=''), dict(allow_project_save_all=True),
])
async def test_invalid_inputs_refused_before_scheduling(service, change):
    with pytest.raises(ValueError):
        await submit(service, **change)
    assert not service.jobs.tasks and not service.call.writes


async def test_submission_and_execution_require_the_exact_lease_and_durable_job(service):
    for owner in (None, {'id':'somebody-else'}):
        if owner:
            await service.coordinator.claim('host', 'project', 'a', owner)
        with pytest.raises(ValueError, match='lease'):
            service.jobs.submit(OP, PARAMS, client=OWNER)
    with pytest.raises(ValueError, match='persistent job'):
        await service._dispatch(OP, PARAMS)
    assert not service.jobs.tasks and not service.call.writes


@pytest.mark.parametrize(('failure', 'count'), [
    ('stale', 0), ('closed', 0), ('pcb', 0), ('sibling', 0), ('remote', 0),
    ('missing_native', 0), ('backup', 0), ('pre_save', 0), ('save', 1), ('unconfirmed', 1), ('not_applicable', 1),
    ('expired', 1), ('window', 1), ('post_save', 1), ('cancel', 1), ('close', 2),
    ('open', 3), ('reopened', 3), ('native', 3),
])
async def test_failed_verification_has_no_automatic_write_retry(service, failure, count):
    service.call.failure = failure
    status = await submit(service, expected_fingerprint='0'*64 if failure == 'stale' else EXPECTED)
    assert status['state'] == ('cancelled' if failure == 'cancel' else 'failed'), status
    assert status['requires_attention'] and 'result' not in status
    assert service.call.writes == ['save', 'close', 'open'][:count], status.get('error')
    if count:
        assert service.store.get(status['backup_id'])['fingerprint'] == EXPECTED
    if count == 3:
        assert status['progress']['closed'] and status['progress']['persisted']


def completed_edit(service, fault):
    key = 'a' * 32
    backup = service.store.save('document-backup', dict(
        document=DOC, fingerprint='old' if fault != 'backup' else 'different', source='original'))
    proof = {'pin_digest': 'different'} if fault == 'pins' else None
    edit = dict(document=DOC, state='patched', current_state_verified=True, native_accepted=True,
                backup_id=backup, expected_fingerprint='old', effective_target_fingerprint=EXPECTED,
                fingerprint='stale' if fault == 'stale' else EXPECTED, embedded_devices=proof,
                source_handoff=dict(embedded_devices=proof, complete_source_verified=fault != 'handoff'))
    artifact = service.store.save('workflow-step-result', edit)
    value = dict(**TARGET, id=key, operation='workflow.run', state='finished',
                 result=dict(state='completed'), owner=OWNER)
    if fault == 'session':
        value['session'] = 'other-window'
    if fault == 'owner':
        value['owner'] = {'id':'someone-else'}
    if fault == 'partial':
        value['result']['state'] = 'needs_review'
    service.store.job(key, value)
    service.store.job_step(key, 0, dict(id='text_patch', operation='document.text_patch',
                                      state='completed', result_state='patched', result_artifact_id=artifact))
    return key, backup


@pytest.mark.parametrize('fault', ['owner', 'stale', 'session', 'partial', 'backup', 'pins', 'handoff'])
async def test_wrong_edit_receipt_or_pin_proof_cannot_authorize_a_save(service, fault):
    key, _ = completed_edit(service, fault)
    status = await submit(service, text_patch_job_id=key)
    assert status['state'] == 'failed' and status['requires_attention']
    assert service.call.writes == []
    if fault == 'pins':
        assert 'pin or wire evidence changed' in status['error']


async def test_save_proves_the_exact_edit_receipt_and_both_backups(service):
    key, backup = completed_edit(service, None)
    status = await submit(service, text_patch_job_id=key)
    assert status['state'] == 'finished', status.get('error')
    result = status['result']
    assert result['edit_receipt_verified'] and result['text_patch_job_id'] == key
    assert result['edit_backup_id'] == backup != result['backup_id']
    assert service.call.writes == ['save', 'close', 'open']


OTHER = dict(DOC, id='b', tab_id='b@project')
SECOND = SOURCE.replace('"uuid":"a"', '"uuid":"b"')
SECOND_FP = content_fingerprint(parse_source(SECOND, OTHER, 'sch'))


class TwoPages(Native):
    active = 'a'
    failure_mode = None

    async def __call__(self, session, action, p, **kwargs):
        self.failure = 'sibling'
        path = p.get('path')
        if action == 'documents.ready':
            return {'current': OTHER if self.active == 'b' else DOC}
        if action == 'documents.activate':
            self.active = 'a'
        if action == 'schematic.native':
            if p['mode'] == 'persist':
                assert p['doc_ids'] == ['a', 'b']
                return dict(document=DOC, persistence=dict(state='persisted'))
            return dict(document=OTHER if self.active == 'b' else DOC, canvas=dict(state='ready'))
        if path == 'dmt_EditorControl.activateDocument':
            self.active = p['args'][0].split('@')[0]
            self.writes.append('select ' + self.active)
            return True
        if path == 'dmt_SelectControl.getCurrentDocumentInfo' and self.active == 'b':
            return dict(uuid='b', parentProjectUuid='project', documentType=1, tabId='b@project')
        if path == 'sys_FileManager.getDocumentSource' and self.active == 'b':
            if (self.failure_mode == 'changed' or (self.failure_mode == 'saved' and 'save' in self.writes)
                    or (self.failure_mode == 'reopened' and self.reopened)):
                return SECOND.replace('edited', 'changed')
            return SECOND
        if path == 'dmt_EditorControl.closeDocument':
            self.active = 'b'
        result = await super().__call__(session, action, p, **kwargs)
        if action == 'documents.list':
            result['current'] = DOC if self.active == 'a' else OTHER
        if path == 'dmt_EditorControl.getTabsBySplitScreenId' and self.failure_mode == 'foreign':
            result['tabs'][-1]['data']['data-schematic-uuid'] = 'outside'
        return result


async def preview_two(service):
    return await service.dispatch('schematic.save_scope', {**TARGET, '_client':OWNER})


async def test_preview_blocks_foreign_schematic_without_navigating(service):
    service.call = TwoPages(service)
    service.call.failure_mode = 'foreign'
    preview = await preview_two(service)
    assert preview['state'] == 'blocked' and 'scope_id' not in preview
    assert 'different schematic' in preview['conflicts'][0]
    assert not service.call.writes


@pytest.mark.parametrize('failure', ['lease', 'approval', 'mismatch', 'window', 'target', 'missing'])
async def test_multi_page_requires_own_preview_and_all_leases_before_scheduling(service, failure):
    service.call = TwoPages(service)
    preview = await preview_two(service)
    if failure != 'lease':
        await service.coordinator.claim('host', 'project', 'b', OWNER)
    if failure == 'window':
        service.extensions['host']['instance_id'] = 'other'
    args = dict(scope_id=preview['scope_id'], allow_schematic_save_all=failure != 'approval',
                sibling_fingerprints={'other' if failure == 'mismatch' else 'b':SECOND_FP})
    if failure == 'target':
        args['sibling_fingerprints']['a'] = EXPECTED
    if failure == 'missing':
        args.pop('scope_id')
    with pytest.raises(ValueError):
        await submit(service, **args)
    assert not service.call.writes


@pytest.mark.parametrize('failure,expected', [
    ('stale', []), ('foreign', []), ('saved', ['save']), ('reopened', ['save', 'close', 'open']),
    (None, ['save', 'close', 'open']),
])
async def test_multi_page_verifies_all_and_only_reopens_target(service, monkeypatch, failure, expected):
    from exiaor_eda_mcp import embedded_devices
    from unittest.mock import AsyncMock
    monkeypatch.setattr(embedded_devices, 'capture', AsyncMock(return_value=None))
    service.call = TwoPages(service)
    await service.coordinator.claim('host', 'project', 'b', OWNER)
    preview = await preview_two(service)
    assert not service.call.writes and preview['sibling_ids'] == ['b']
    service.call.failure_mode = failure
    status = await submit(service, scope_id=preview['scope_id'], allow_schematic_save_all=True,
                          sibling_fingerprints={'b':'f'*64 if failure == 'stale' else SECOND_FP})
    assert [v for v in service.call.writes if not v.startswith('select')] == expected, status.get('error')
    assert service.call.active == 'a'
    if failure:
        assert status['state'] == 'failed' and status['requires_attention']
    else:
        assert status['state'] == 'finished' and status['result']['siblings_verified']
        assert service.store.get(status['sibling_backup_ids']['b'])['source'] == SECOND
        assert service.store.get(status['backup_id'])['source'] == SOURCE


@pytest.mark.parametrize('fault,observation', [
    ('save', 'stable_active_source'), ('cancel', 'stable_active_source'), ('expired', 'stable_active_source'),
    ('unconfirmed', 'stable_active_source'), ('open', 'tab_absent'), ('window', 'window_unverified'),
    ('reopened', 'stable_active_source'),
])
async def test_persistence_recovery_never_activates_or_retries(service, fault, observation):
    service.call.failure = fault
    status = await submit(service)
    prior = list(service.call.writes)
    result = await service.dispatch('recovery.plan', dict(session='host', job_id=status['id'], _client=OWNER))
    assert service.call.writes == prior
    assert result['backup_ids'] == [status['backup_id']]
    assert result['read_only'] and result['requires_attention'] and result['unknown_steps']
    assert not result['replay_allowed'] and not result['auto_resume'] and not result['current_state_verified']
    review = result['schematic_observation']
    assert review['observation'] == observation and review['persistence_verified'] is False
    if observation == 'stable_active_source':
        assert review['matches']['backup_id'] == (fault != 'reopened')
    assert SOURCE not in json.dumps(result)
    with pytest.raises(ValueError, match='original session and client'):
        await service.dispatch('recovery.plan', dict(session='host', job_id=status['id'], _client=dict(id='other')))


async def test_multi_page_recovery_collects_sibling_and_original_edit_backups(service):
    from exiaor_eda_mcp.recovery_plans import _backups
    assert _backups(dict(backup_id='saved', edit_backup_id='before', sibling_backup_ids={'p':'other'})) == [
        'before', 'other', 'saved']


@pytest.mark.parametrize('fault', ['unapproved', 'other_plan', 'stale', 'changed', 'lost_lease', None])
async def test_multisheet_edit_requires_review_before_edit_and_recheck_before_save(service, monkeypatch, fault):
    from unittest.mock import AsyncMock
    from exiaor_eda_mcp import embedded_devices, schematic_pose_job, schematic_save_scope

    service.call = TwoPages(service)
    for page in ('a', 'b'):
        await service.coordinator.claim('host', 'project', page, OWNER)
    preview = await preview_two(service)
    identity = schematic_pose_job._identity(service, dict(**TARGET, _client=OWNER))
    key = service.store.save('schematic-component-pose', dict(
        workflow='component-pose', identity=identity, fingerprint=EXPECTED,
        sibling_ids=[] if fault == 'other_plan' else ['b']))
    params = dict(**TARGET, plan_id=key, exclusive_editor_control=True)
    if fault != 'unapproved':
        params.update(scope_id=preview['scope_id'], allow_schematic_save_all=True,
                      sibling_fingerprints={'b': 'f'*64 if fault == 'stale' else SECOND_FP})

    async def apply(w, p, before, native, group, checkpoint, exact_scope, progress):
        assert await exact_scope() == (group, schematic_save_scope.approved_tabs(p))
        backup = service.jobs.status(p['_job_id'])['sibling_backup_ids']['b']
        assert service.store.get(backup)['source'] == SECOND
        service.call.writes.append('edit')
        if fault == 'changed':
            service.call.failure_mode = 'changed'
        if fault == 'lost_lease':
            service.call.clock += 500
        return before, native, None, {}

    monkeypatch.setattr(embedded_devices, 'capture', AsyncMock(return_value=None))
    monkeypatch.setattr(schematic_pose_job, 'apply', apply)
    async def request(settings, op, parameters, **kwargs):
        return await service.dispatch(op, {**parameters, '_client': OWNER})
    async def submit_edit():
        server = create_server(service.settings, request_handler=request)
        result = await server.call_tool('schematic_component_transform_apply', params)
        return result.structured_content['job_id']

    if fault in ('unapproved', 'other_plan'):
        from mcp.server.mcpserver.exceptions import ToolError
        with pytest.raises(ToolError) as raised:
            await submit_edit()
        assert 'same open pages' in str(raised.value.__cause__)
        assert not service.call.writes
        return
    job = await submit_edit()
    await service.jobs.tasks[job]
    result = service.jobs.status(job)
    writes = [op for op in service.call.writes if not op.startswith('select ')]
    if fault is None:
        assert writes == ['edit', 'save', 'close', 'open'], result.get('error')
        assert result['acceptance'] == 'verified_persistence' and result['result']['siblings_verified']
    else:
        assert result['state'] == 'failed'
        assert writes == {'stale': [], 'changed': ['edit'], 'lost_lease': ['edit']}[fault]


@pytest.mark.parametrize('failure,storage', [(None, 'folder'), ('remote', 'non_folder')])
async def test_preview_reports_storage_without_saving(service, failure, storage):
    service.call.failure = failure
    result = await preview_two(service)
    assert result['project_storage'] == storage
    assert result['local_save_candidate'] == (storage == 'folder')
    assert result['state'] == 'single_page' and not service.call.writes


@pytest.mark.parametrize('fault,writes', [
    ('implicit', []), ('folder', []), ('denied', []), ('drift', []),
    ('incorrect_state', ['save']), ('bad_export', ['save']),
    ('changed', ['save', 'close', 'open']), (None, ['save', 'close', 'open']),
])
async def test_explicit_non_folder_verification_separates_reopen_from_durable_storage(service, monkeypatch, fault, writes):
    from unittest.mock import AsyncMock
    from exiaor_eda_mcp import embedded_devices, schematic_project_evidence

    class Project(Native):
        storage_checks = 0

        async def __call__(self, session, action, p, **kwargs):
            if p.get('path') == 'sch_SourceDocument.getPersistState':
                self.storage_checks += 1
                folder = fault == 'folder' or (self.storage_checks > 1 and fault == 'drift')
                return dict(ok=True, value={'isFolder': folder})
            if action == 'schematic.native' and p['mode'] == 'persist':
                status = 'persisted' if fault == 'incorrect_state' else 'not_applicable'
                return dict(document=DOC, persistence=dict(state=status))
            return await super().__call__(session, action, p, **kwargs)
    service.call = Project(service)
    capture = AsyncMock(return_value=dict(all_parts_verified=True, project_export_identity_verified=True))
    if fault == 'denied':
        capture.side_effect = ValueError('Project export unavailable')
    monkeypatch.setattr(embedded_devices, 'capture', capture)
    old = dict(objects=2, exported_page_digest='1'*64)
    new = dict(old, exported_page_digest='2'*64)
    compare = AsyncMock(side_effect=[ValueError('inconsistent') if fault == 'bad_export' else old,
                                     new if fault == 'changed' else old])
    monkeypatch.setattr(schematic_project_evidence, 'compare_export', compare)
    status = await submit(service, **({} if fault == 'implicit' else {'verification': 'project_export'}))
    assert service.call.writes == writes, status.get('error')
    assert 'persisted' not in status['progress']
    if fault:
        assert status['state'] == 'failed' and status['acceptance'] == 'needs_review'
        if fault in ('implicit', 'folder'):
            capture.assert_not_awaited()
    else:
        assert status['state'] == 'finished' and status['acceptance'] == 'verified_editor_roundtrip'
        assert status['result']['persistence_verified'] is False
        assert status['result']['project_export'] == old and status['result']['editor_roundtrip_verified']
        assert compare.await_count == 2


@pytest.mark.parametrize('fault', [None, 'net', 'move', 'geometry', 'export'])
async def test_non_folder_reload_checks_new_wire_without_placement_job(service, monkeypatch, fault):
    from unittest.mock import AsyncMock
    from exiaor_eda_mcp import embedded_devices, schematic_project_evidence
    from exiaor_eda_mcp.text_patch import source_records

    net = dict(parentId='w', key='NET', value='SIGNAL', x=20, y=-15, zIndex=12,
               keyVisible=False, valueVisible=True)

    def source(reopened):
        label = dict(net)
        edge = dict(lineGroup='w', startX=10, startY=-15, endX=30, endY=-15)
        if reopened:
            label.update(zIndex=1, strikeout=False)
            if fault == 'net': label['value'] = 'other'
            if fault == 'move': label['x'] = 25
            if fault == 'geometry': edge['endX'] = 40
        return SOURCE.replace('|{', '|\n{').replace('||\n{', '||{') + '\n' + '\n'.join(
            json.dumps(dict(type=kind, id=key)) + '||' + json.dumps(row) + '|'
            for kind, key, row in [('WIRE','w',dict(zIndex=12)), ('LINE','l',edge), ('ATTR','net',label)])

    class Remote(Native):
        async def __call__(self, session, action, p, **kwargs):
            if p.get('path') == 'sys_FileManager.getDocumentSource':
                return source(self.reopened)
            if p.get('path') == 'sch_SourceDocument.getPersistState':
                return dict(ok=True, value=dict(isFolder=False))
            if action == 'schematic.native' and p['mode'] == 'persist':
                return dict(document=DOC, persistence=dict(state='not_applicable'))
            return await super().__call__(session, action, p, **kwargs)

    service.call = Remote(service)
    page = {}
    for row in source_records(source(False)):
        kind, key = row['key']
        if kind != 'DOCHEAD':
            page.setdefault(kind, {})[key] = row['properties']
    page['ATTR']['net']['zIndex'] = None
    fresh = json.loads(json.dumps(page))
    if fault == 'export': fresh['ATTR']['net']['zIndex'] = 12
    monkeypatch.setattr(schematic_project_evidence, 'page', AsyncMock(side_effect=[page, fresh, fresh]))
    monkeypatch.setattr(embedded_devices, 'capture', AsyncMock(return_value={'all_parts_verified':True}))
    before = content_fingerprint(parse_source(source(False), DOC, 'sch'))
    status = await submit(service, expected_fingerprint=before, verification='project_export')
    assert service.call.writes == ['save', 'close', 'open'], status.get('error')
    if fault:
        assert status['state'] == 'failed'
    else:
        assert status['state'] == 'finished', status.get('error')
        saved = status['result']
        assert saved['editor_roundtrip_verified'] and not saved['persistence_verified']
        assert saved['reopen_defaults']['attributes'][0]['key'] == 'NET'
        assert saved['reopen_defaults']['export_digest'] == status['progress']['saved_export_digest']


@pytest.mark.parametrize('fault', [None, 'rename', 'extra_change', 'export', 'before_close', 'legacy', 'wrong_native'])
async def test_save_materialized_wire_pair_and_read_only_acknowledgement_review(service, monkeypatch, fault):
    from unittest.mock import AsyncMock
    from exiaor_eda_mcp import embedded_devices, schematic_export_reload, schematic_live_inventory
    from exiaor_eda_mcp import schematic_project_evidence as evidence
    from exiaor_eda_mcp.text_patch import source_records

    def source(saved=False, reopened=False):
        net = dict(parentId='w', key='NET', value='SIGNAL', x=20, y=-15, zIndex=2 if saved else None,
                   keyVisible=False, valueVisible=True)
        link = dict(parentId='w', key='Relevance', value='[]', zIndex=0 if saved else None,
                    x=None, y=None, rotation=None, keyVisible=None, valueVisible=None)
        if reopened:
            net.update(zIndex=1, strikeout=False)
        if saved and fault == 'rename':
            net['value'] = 'OTHER'
        line = dict(lineGroup='w', startX=10, startY=-15, endX=30, endY=-15)
        base = SOURCE.replace('|{', '|\n{').replace('||\n{', '||{')
        if saved and fault == 'extra_change':
            base = base.replace('edited', 'changed')
        return base + '\n' + '\n'.join(
            json.dumps(dict(type=k, id=i)) + '||' + json.dumps(row) + '|'
            for k, i, row in [('WIRE','w',dict(zIndex=12)), ('LINE','l',line), ('ATTR','net',net), ('ATTR','r',link)])

    wire = dict(PrimitiveId='w', Line=[10,15,30,15], Net='SIGNAL')

    class Remote(Native):
        extra_recovery_reads = ('sch_PrimitiveComponent.getAllPrimitiveId', 'sch_PrimitiveComponent.get',
                                'dmt_Schematic.getCurrentSchematicInfo')

        async def __call__(self, session, action, p, **kwargs):
            path = p.get('path')
            if path == 'sys_FileManager.getDocumentSource':
                self.reads += 1
                if fault == 'before_close' and self.reads > 4:
                    return source()
                return source(bool(self.writes), self.reopened)
            if path == 'sch_PrimitiveWire.getAll':
                return [wire]
            if path == 'sch_SourceDocument.getPersistState':
                return dict(ok=True, value=dict(isFolder=False))
            if action == 'schematic.native' and p['mode'] == 'persist':
                return dict(document=DOC, persistence=dict(state='not_applicable'))
            return await super().__call__(session, action, p, **kwargs)

    service.call = Remote(service)
    page = {}
    for row in source_records(source()):
        kind, key = row['key']
        if kind != 'DOCHEAD':
            page.setdefault(kind, {})[key] = row['properties']
    other = json.loads(json.dumps(page))
    if fault == 'export':
        other['ATTR']['net']['zIndex'] = 2
    monkeypatch.setattr(evidence, 'page', AsyncMock(side_effect=[page, other, page, page]))
    monkeypatch.setattr(embedded_devices, 'capture', AsyncMock(return_value={'all_parts_verified':True}))
    before = content_fingerprint(parse_source(source(), DOC, 'sch'))
    after = content_fingerprint(parse_source(source(True), DOC, 'sch'))
    legacy = fault in ('legacy', 'wrong_native')
    with monkeypatch.context() as patch:
        if legacy:
            def reject(*args):
                raise ValueError('The edited schematic fingerprint changed')
            patch.setattr(schematic_export_reload, 'verify_saved_layers', reject)
        status = await submit(service, expected_fingerprint=before, verification='project_export')
    assert service.store.get(status['backup_id'])['fingerprint'] == before
    if not fault:
        assert status['state'] == 'finished', status.get('error')
        assert service.call.writes == ['save','close','open']
        result = status['result']
        assert result['expected_fingerprint'] == before and result['saved_fingerprint'] == after
        assert result['fingerprint'] != after and result['reopen_defaults']['saved_fingerprint'] == after
        assert service.store.get(result['saved_source_id'])['fingerprint'] == after
        assert len(result['save_defaults']['attributes']) == 2 and result['editor_roundtrip_verified']
        return
    assert status['state'] == 'failed' and service.call.writes == ['save']
    if fault == 'before_close':
        assert 'Saved target or editor scope changed' in status['error']
    if legacy:
        assert status['progress']['stage'] == 'checking_saved_source'
        monkeypatch.setattr(evidence, 'location', AsyncMock(return_value='export'))
        monkeypatch.setattr(evidence, 'documents', AsyncMock(return_value={'SCH_PAGE':{'a':page}}))
        if fault == 'wrong_native':
            wire.update(Net='OTHER')
        monkeypatch.setattr(schematic_live_inventory, 'sample', AsyncMock(return_value=({},[wire])))
        monkeypatch.setattr(embedded_devices, 'verify_bindings', lambda *a, **k: dict(pin_count=0, wire_count=1))
        plan = await service.dispatch('recovery.plan', dict(session='host', job_id=status['id'], _client=OWNER))
        assert service.call.writes == ['save'] and service.jobs.status(status['id']) == status
        assert plan['read_only'] and not plan['replay_allowed'] and not plan['auto_resume']
        assert plan['current_state_verified'] == (fault == 'legacy')
        if fault == 'legacy':
            obs = plan['schematic_observation']
            assert not obs['persistence_verified'] and not obs['export_review']['reopen_verified']
            assert obs['export_review']['attributes_checked'] == 2
            assert obs['fingerprint'] == after and not obs['matches']['backup_id']
            assert len(plan['unknown_steps']) == 2
