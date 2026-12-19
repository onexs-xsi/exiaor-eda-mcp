"""MCP routing, durable job semantics and cleanup authorization; no live host."""
import asyncio

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


@pytest.fixture
def service(tmp_path):
    value = Service(Settings(tmp_path, 18799, 'isolated-cleanup-test'))
    value.extensions['s'] = {'version': '0.1.28', 'instance_id': 'host-1',
                             'document': {'project_id': 'test-project', 'id': 'test-page'}}
    yield value
    value.store.db.close()


def saved_plan(service, *, copies=False, state='created'):
    planned = service.workflows.library_plan({'library_uuid': 'personal', 'spec': {
        'kind': 'symbol', 'name': 'exiaor-eda-mcp_Test_cleanup', 'source': 'Isolated fixture',
        'symbol': {'pins': [{'number': '1'}]}}})
    key = planned['plan_id']
    plan = service.workflows.library_saved_plan(key)
    receipt = {'plan_id': key, 'spec_hash': plan['spec_hash'], 'library_uuid': 'personal',
               'state': state, 'assets': {'symbol': {'kind': 'symbol', 'uuid': 'owned-symbol', 'libraryUuid': 'personal'}}}
    if copies:
        receipt['project_copies'] = [{'libraryUuid': 'test-project', 'assets': {
            'symbol': {'kind': 'symbol', 'uuid': 'copied-symbol', 'libraryUuid': 'test-project'}}}]
    service.store.library_run(key, receipt)
    return key


@pytest.mark.asyncio
@pytest.mark.parametrize('state', ['deleted', 'deleting', 'delete_partial'])
@pytest.mark.parametrize('resume', [False, True])
async def test_cleanup_receipts_never_recreate_assets_even_with_explicit_resume(service, state, resume):
    key = saved_plan(service, state=state)
    async def api(*args, **kwargs):
        raise AssertionError('A retired creation plan must make no host call')
    service.workflows.library_api = api
    result = await service.workflows.library_apply({'session': 's', 'plan_id': key, 'resume': resume})
    assert result['state'] == state and result['reused'] is True
    assert result['current_state_verified'] is False
    assert 'cannot be recreated' in result['note']


@pytest.mark.asyncio
async def test_cleanup_wrapper_calls_real_bounded_cleanup_for_primary_assets(service):
    key = saved_plan(service)
    calls = []
    async def api(p, mode, **identity):
        calls.append((mode, identity))
        assert mode == 'exists' and identity['uuid'] == 'owned-symbol'
        return {'exists': False}
    service.workflows.library_api = api
    result = await service.workflows.library_remove_test_assets({'session': 's', 'plan_id': key})
    assert result['state'] == 'deleted'
    assert len(calls) == 1
    assert service.store.library_run(key)['cleanup']['assets']['symbol:personal:owned-symbol']['status'] == 'already_absent'


@pytest.mark.asyncio
async def test_wrapper_authorizes_project_copies_and_persists_adapter_audit(service, monkeypatch):
    import exiaor_eda_mcp.library_cleanup as cleanup
    key = saved_plan(service, copies=True)
    authorized = []
    async def lab_info(p):
        authorized.append(p['project_id'])
        return {'uuid': 'test-project', 'friendlyName': 'Test project'}
    service.workflows._lab_info = lab_info
    artifact = service.store.save('test-export', {'fixture': True})
    async def remove(adapter, p):
        assert adapter._projects == {'test-project'}
        assert authorized == ['test-project']
        adapter.export_artifacts.append(artifact)
        value = service.store.library_run(key)
        value.update(state='deleted', cleanup={'schema': 'otool-library-cleanup-v1', 'assets': {}})
        service.store.library_run(key, value)
        return value
    monkeypatch.setattr(cleanup, 'remove_test_assets', remove)
    result = await service.workflows.library_remove_test_assets({'session': 's', 'plan_id': key})
    assert result['state'] == 'deleted'
    assert result['cleanup']['project_export_artifact_ids'] == [artifact]
    assert service.store.library_run(key)['cleanup']['project_export_artifact_ids'] == [artifact]


@pytest.mark.asyncio
async def test_wrapper_retains_export_audit_when_cleanup_is_cancelled(service, monkeypatch):
    import exiaor_eda_mcp.library_cleanup as cleanup
    from exiaor_eda_mcp.jobs import JobCancelled
    key = saved_plan(service)
    artifact = service.store.save('test-export', {'fixture': True})
    async def remove(adapter, p):
        adapter.export_artifacts.append(artifact)
        raise JobCancelled('Stopped before native deletion')
    monkeypatch.setattr(cleanup, 'remove_test_assets', remove)
    with pytest.raises(JobCancelled):
        await service.workflows.library_remove_test_assets({'session': 's', 'plan_id': key})
    assert service.store.library_run(key)['cleanup']['project_export_artifact_ids'] == [artifact]


@pytest.mark.asyncio
async def test_wrapper_rejects_another_session_on_test_project_before_cleanup(service, monkeypatch):
    import exiaor_eda_mcp.library_cleanup as cleanup
    key = saved_plan(service, copies=True)
    service.extensions['other'] = {'version': '0.1.28', 'instance_id': 'host-2', 'document': {'project_id': 'test-project'}}
    async def forbidden(*args, **kwargs):
        raise AssertionError('No project/API/cleanup call should occur')
    service.workflows._lab_info = forbidden
    monkeypatch.setattr(cleanup, 'remove_test_assets', forbidden)
    with pytest.raises(ValueError, match='Another EDA session'):
        await service.workflows.library_remove_test_assets({'session': 's', 'plan_id': key})
    assert service.store.library_run(key)['state'] == 'created'


@pytest.mark.asyncio
async def test_wrapper_refuses_unauthorized_project_copies_before_cleanup(service, monkeypatch):
    import exiaor_eda_mcp.library_cleanup as cleanup
    key = saved_plan(service, copies=True)
    async def unauthorized(p):
        raise ValueError('No local test project has been authorized')
    async def forbidden(*args, **kwargs):
        raise AssertionError('Unauthorized copies must never reach cleanup')
    service.workflows._lab_info = unauthorized
    monkeypatch.setattr(cleanup, 'remove_test_assets', forbidden)
    with pytest.raises(ValueError, match='authorized'):
        await service.workflows.library_remove_test_assets({'session': 's', 'plan_id': key})


@pytest.mark.asyncio
async def test_wrapper_keeps_minimum_runtime_gate(service):
    key = saved_plan(service)
    service.extensions['s']['version'] = '0.1.25'
    with pytest.raises(ValueError, match='0.1.28'):
        await service.workflows.library_remove_test_assets({'session': 's', 'plan_id': key})


@pytest.mark.asyncio
async def test_cleanup_dispatch_serializes_primary_library_with_apply_across_hosts(service):
    key = saved_plan(service)
    entered, release, applied = asyncio.Event(), asyncio.Event(), asyncio.Event()
    service.extensions['other'] = {'version': '0.1.28', 'instance_id': 'host-2', 'document': {}}
    async def remove(p):
        current = service.coordinator.current()
        assert current['project_id'] == 'library:personal'
        assert current['operation'] == 'library.remove_test_assets'
        entered.set()
        await release.wait()
        return {'state': 'deleted'}
    async def apply(p):
        applied.set()
        return {'state': 'created'}
    service.workflows.library_remove_test_assets = remove
    service.workflows.library_apply = apply
    first = asyncio.create_task(service.dispatch('library.remove_test_assets', {'session': 's', 'plan_id': key}))
    await entered.wait()
    second = asyncio.create_task(service.dispatch('library.apply', {'session': 'other', 'plan_id': key}))
    await asyncio.sleep(0)
    assert not applied.is_set()
    assert len(service.coordinator.snapshot()['queued']) == 1
    release.set()
    assert await first == {'state': 'deleted'}
    assert await second == {'state': 'created'}
    assert not service.active_operations
    assert not service.coordinator.snapshot()['active']


@pytest.mark.asyncio
@pytest.mark.parametrize('result,attention,acceptance', [
    ({'state': 'deleted'}, False, 'verified_deletion'),
    ({'state': 'delete_partial', 'error': 'unknown deletion'}, True, 'needs_review'),
    ({'state': 'created', 'reused': True, 'current_state_verified': False}, False, 'not_fully_verified'),
    ({'state': 'deleted', 'reused': True, 'current_state_verified': False}, False, 'not_fully_verified'),
])
async def test_cleanup_job_routes_and_reports_current_validation_separately(service, result, attention, acceptance):
    key = saved_plan(service)
    async def remove(p):
        assert p['library_uuid'] == 'personal'
        assert p['project_id'] == 'library:personal'
        return result
    service.workflows.library_remove_test_assets = remove
    submitted = service.jobs.submit('library.remove_test_assets', {'session': 's', 'plan_id': key})
    task = service.jobs.tasks[submitted['job_id']]
    await task
    status = service.jobs.status(submitted['job_id'])
    assert status['execution_state'] == 'finished'
    assert status['result_state'] == result['state']
    assert status['requires_attention'] is attention
    assert status['acceptance'] == acceptance
    assert status['project_id'] == 'library:personal'
    assert not service.active_operations


@pytest.mark.asyncio
async def test_mcp_cleanup_tool_is_destructive_and_only_accepts_session_and_plan(service, monkeypatch):
    from exiaor_eda_mcp import mcp_server
    monkeypatch.setattr(mcp_server, 'settings', lambda: service.settings)
    calls = []
    async def request(settings, operation, parameters):
        calls.append((operation, parameters))
        return {'job_id': 'cleanup-job', 'state': 'queued'}
    monkeypatch.setattr(mcp_server, 'request', request)
    server = mcp_server.create_server()
    tool = next(v for v in await server.list_tools() if v.name == 'library_remove_test_assets')
    advertised = tool.model_dump(by_alias=True)
    assert advertised['annotations']['readOnlyHint'] is False
    assert advertised['annotations']['destructiveHint'] is True
    assert advertised['annotations']['idempotentHint'] is True
    assert set(advertised['inputSchema']['properties']) == {'session', 'plan_id'}
    assert set(advertised['inputSchema']['required']) == {'session', 'plan_id'}
    await server.call_tool('library_remove_test_assets', {'session': 's', 'plan_id': 'plan'})
    assert calls == [('job.submit', {'operation': 'library.remove_test_assets',
                                    'parameters': {'session': 's', 'plan_id': 'plan'}})]
