from copy import deepcopy

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


@pytest.fixture
def service(tmp_path):
    value = Service(Settings(tmp_path, 18799, 'isolated-progress-recovery'))
    value.extensions['s'] = {'version': '0.1.35', 'instance_id': 'host',
        'document': {'id': 'page', 'project_id': 'project', 'type': 1}}
    yield value
    value.store.db.close()


def configure(service, *, response=None, error=None, change=False, wrong_target=False, document_type=1):
    calls = []
    state = {'recovered': False}
    source = '{"type":"DOCHEAD"}||{"docType":"SCH_PAGE","uuid":"page"}|\n{"type":"TEXT","id":"text"}||{"value":"unchanged","x":1,"y":2}'
    async def host(session, action, parameters, timeout=40):
        calls.append((action, deepcopy(parameters)))
        if action == 'api.call':
            if parameters['path'] == 'dmt_SelectControl.getCurrentDocumentInfo':
                return {'uuid': 'wrong-page' if wrong_target else 'page', 'parentProjectUuid': 'project', 'documentType': document_type}
            if parameters['path'] == 'sys_FileManager.getDocumentSource':
                return source.replace('unchanged', 'unexpected mutation') if change and state['recovered'] else source
            raise AssertionError(parameters['path'])
        if action == 'ui.recover_progress':
            assert parameters == {'project_id': 'project', 'document_id': 'page'}
            assert service.coordinator.current()['operation'] == action
            assert service.mutation_locks[('project', 'project')].locked()
            assert service.store.db.execute("SELECT COUNT(*) FROM artifacts WHERE kind='progress-recovery-before'").fetchone()[0] == 1
            state['recovered'] = True
            if error:
                raise error
            return response if response is not None else {'state': 'cleared'}
        raise AssertionError('Recovery must never activate, close or otherwise mutate a document: ' + action)
    service.call = host
    # Any autoactivation would violate the strictly-current-document contract.
    async def no_activation(*args, **kwargs):
        raise AssertionError('Progress recovery must not switch the active document')
    service.activate_target = no_activation
    return calls


async def recover(service):
    return await service.dispatch('ui.recover_progress', {'session': 's', 'project_id': 'project', 'document_id': 'page'})


@pytest.mark.asyncio
@pytest.mark.parametrize('document_type,kind', [(1, 'sch'), (3, 'pcb')])
async def test_recovery_is_scoped_serialized_and_audits_unchanged_source(service, document_type, kind):
    calls = configure(service, document_type=document_type)
    service.extensions['s']['document']['type'] = document_type
    result = await recover(service)
    assert result['state'] == 'cleared' and result['source_unchanged'] is True
    assert result['before_fingerprint'] == result['after_fingerprint']
    assert service.store.get(result['before_artifact_id'])['kind'] == kind
    assert service.store.get(result['artifact_id'])['state'] == 'cleared'
    assert sum(action == 'ui.recover_progress' for action, _ in calls) == 1
    assert not service.active_operations and service.coordinator.snapshot()['active'] == []


@pytest.mark.asyncio
async def test_runtime_gate_and_wrong_target_make_no_recovery_call(service):
    calls = configure(service, wrong_target=True)
    service.extensions['s']['version'] = '0.1.34'
    with pytest.raises(ValueError, match='0.1.35'):
        await recover(service)
    assert calls == []
    service.extensions['s']['version'] = '0.1.35'
    with pytest.raises(ValueError, match='Active document/project'):
        await recover(service)
    assert not any(action == 'ui.recover_progress' for action, _ in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('document_type', [2, 4, True])
async def test_recovery_refuses_library_editors_and_invalid_document_types(service, document_type):
    calls = configure(service, document_type=document_type)
    with pytest.raises(ValueError, match='schematic page or PCB'):
        await recover(service)
    assert not any(action == 'ui.recover_progress' for action, _ in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('response', [{'state': 'busy'}, {'state': 'failed'}, {'accepted': True}, False])
async def test_native_busy_failed_or_malformed_result_never_claims_cleared(service, response):
    calls = configure(service, response=response)
    result = await recover(service)
    assert result['state'] == 'rejected' and result['source_unchanged'] is True
    assert result['native_result'] == response and result['error']
    assert sum(action == 'ui.recover_progress' for action, _ in calls) == 1


@pytest.mark.asyncio
async def test_native_exception_is_audited_failed_without_retry(service):
    calls = configure(service, error=TimeoutError('Host did not acknowledge the UI recovery'))
    result = await recover(service)
    assert result['state'] == 'failed' and result['source_unchanged'] is True
    assert 'TimeoutError' in result['error']
    assert result['after_artifact_id']
    assert service.store.get(result['artifact_id'])['state'] == 'failed'
    assert sum(action == 'ui.recover_progress' for action, _ in calls) == 1


@pytest.mark.asyncio
async def test_recovery_detects_content_change_without_rollback(service):
    calls = configure(service, change=True)
    result = await recover(service)
    assert result['state'] == 'verification_failed'
    assert result['source_unchanged'] is False
    assert result['before_fingerprint'] != result['after_fingerprint']
    assert sum(action == 'ui.recover_progress' for action, _ in calls) == 1


@pytest.mark.asyncio
async def test_mcp_recovery_exposes_only_three_scope_fields(service, monkeypatch):
    from exiaor_eda_mcp import mcp_server
    monkeypatch.setattr(mcp_server, 'settings', lambda: service.settings)
    calls = []
    async def request(settings, operation, parameters):
        calls.append((operation, parameters));return {'state': 'cleared'}
    monkeypatch.setattr(mcp_server, 'request', request)
    server = mcp_server.create_server()
    tool = next(t for t in await server.list_tools() if t.name == 'eda_recover_progress')
    data = tool.model_dump(by_alias=True)
    assert set(data['inputSchema']['properties']) == {'session', 'project_id', 'document_id'}
    assert data['annotations']['readOnlyHint'] is False
    assert data['annotations']['destructiveHint'] is False
    await server.call_tool('eda_recover_progress', {'session': 's', 'project_id': 'project', 'document_id': 'page'})
    assert calls == [('ui.recover_progress', {'session': 's', 'project_id': 'project', 'document_id': 'page'})]
