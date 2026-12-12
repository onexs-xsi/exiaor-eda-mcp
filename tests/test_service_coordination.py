import asyncio
import json
import socket

import pytest
from websockets.asyncio.client import connect

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.coordination import CoordinationBusy
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp.transport import RequestError, request
from test_coordination import A, B, spin_until


def test_dashboard_keeps_active_page_when_inventory_has_same_page_id_in_another_project(tmp_path):
    from exiaor_eda_mcp.dashboard import document_rows
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    service.extensions['host'] = {'document': {'id': 'shared-sheet', 'project_id': 'active', 'type': 1}}
    service.workspaces['host'] = {'projects': [
        {'id': 'other', 'documents': [{'id': 'shared-sheet', 'type': 1}]}
    ]}
    try:
        rows = {(row['project_id'], row['id']): row['active'] for row in document_rows(service)}
        assert rows == {('other', 'shared-sheet'): False, ('active', 'shared-sheet'): True}
    finally:
        service.store.db.close()


def test_schematic_drc_honors_explicit_project_in_a_same_page_id_collision(tmp_path):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    service.extensions['host'] = {'document': {'id': 'shared-sheet', 'project_id': 'active', 'type': 1}}
    service.workspaces['host'] = {'projects': [
        {'id': 'other', 'documents': [{'id': 'shared-sheet', 'type': 1}]}
    ]}
    try:
        explicit = {'session': 'host', 'project_id': 'other', 'document_id': 'shared-sheet'}
        assert service.schematic_drc_parameters(explicit) == explicit
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_schematic_drc_job_without_project_binds_unique_document_before_enqueue(tmp_path, monkeypatch):
    from exiaor_eda_mcp import drc_workflows
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    service.extensions['host'] = {'document': {'id': 'active-sheet', 'project_id': 'active'}, 'version': '0.2.53'}
    service.workspaces['host'] = {'projects': [
        {'id': 'target', 'documents': [{'id': 'requested-sheet', 'type': 1}]}
    ]}

    async def activate(session, project, document):
        assert (session, project, document) == ('host', 'target', 'requested-sheet')

    async def run(_workflows, parameters):
        assert parameters['project_id'] == 'target'
        return {'state': 'no_violations'}

    service.activate_target = activate
    monkeypatch.setattr(drc_workflows, 'run_drc', run)
    try:
        queued = await service.dispatch('job.submit', {'operation': 'schematic.drc', 'parameters': {
            'session': 'host', 'document_id': 'requested-sheet', 'project_id': ''}})
        key = queued['job_id']
        await asyncio.gather(*service.jobs.tasks.values(), return_exceptions=True)
        entry = service.store.job(key)
        assert entry['state'] == 'finished', entry
        assert entry['project_id'] == 'target'
        assert service.store.get(entry['input_artifact_id'])['parameters']['project_id'] == 'target'
    finally:
        await asyncio.gather(*service.jobs.tasks.values(), return_exceptions=True)
        service.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('same_document', [True, False])
async def test_schematic_drc_without_project_rejects_ambiguous_or_unknown_page_before_enqueue(tmp_path, same_document):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    service.extensions['host'] = {'document': {'id': 'shared-sheet', 'project_id': 'active'}, 'version': '0.2.53'}
    service.workspaces['host'] = {'projects': [
        {'id': 'other', 'documents': [{'id': 'shared-sheet', 'type': 1}]}
    ]}
    try:
        with pytest.raises(ValueError, match='project_id'):
            await service.dispatch('job.submit', {'operation': 'schematic.drc', 'parameters': {
                'session': 'host', 'document_id': 'shared-sheet' if same_document else 'missing-sheet'}})
        assert not service.jobs.tasks
        assert service.store.db.execute('SELECT count(*) FROM jobs').fetchone()[0] == 0
    finally:
        await asyncio.gather(*service.jobs.tasks.values(), return_exceptions=True)
        service.store.db.close()


@pytest.mark.asyncio
async def test_service_activates_and_runs_each_whole_workflow_before_next_page(tmp_path):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    events = []
    entered, release = asyncio.Event(), asyncio.Event()
    service.extensions['host'] = {'document': {'id': 'sheet-1', 'project_id': 'project'}, 'version': '0.1.14'}

    async def activate(session, project, document, **kwargs):
        events.append('activate:' + document)
        service.extensions[session]['document'] = {'id': document, 'project_id': project}

    async def workflow(operation, p):
        events.append('read:' + p['document_id'])
        if p['document_id'] == 'sheet-1':
            entered.set()
            await release.wait()
        events.append('write:' + p['document_id'])
        return {'state': 'completed'}

    service.activate_target = activate
    service.workflows.dispatch = workflow
    p = {'session': 'host', 'project_id': 'project', 'document_id': 'sheet-1', '_client': A}
    try:
        first = asyncio.create_task(service.dispatch('layout.apply', p))
        await entered.wait()
        second = asyncio.create_task(service.dispatch('layout.apply', {**p, 'document_id': 'sheet-2', '_client': B}))
        await spin_until(lambda: len(service.coordinator.snapshot()['queued']) == 1)
        assert events == ['activate:sheet-1', 'read:sheet-1']
        release.set()
        await asyncio.gather(first, second)
        assert events == ['activate:sheet-1', 'read:sheet-1', 'write:sheet-1',
                          'activate:sheet-2', 'read:sheet-2', 'write:sheet-2']
        assert not service.active_operations
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_control_handshake_owns_leases_and_rejects_internal_field_impersonation(tmp_path):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    settings = Settings(tmp_path, port, 'test-token')
    service = Service(settings)
    from exiaor_eda_mcp.usage_reporting import consent
    consent(service.settings.directory, True)
    serving = asyncio.create_task(service.run())
    await asyncio.sleep(.1)
    try:
        async with connect(settings.url + '/extension', proxy=None) as extension:
            await extension.send(json.dumps({'type': 'hello', 'protocol': 1, 'token': settings.token,
                                              'version': '0.1.14', 'document': {'id': 'sheet', 'project_id': 'project'}}))
            await extension.recv()
            session = next(iter(service.extensions))
            p = {'session': session, 'project_id': 'project', 'document_id': 'sheet'}
            lease = await request(settings, 'document.claim', p, client=A, autostart=False)
            assert lease['owner'] == A
            renewed = await request(settings, 'document.renew', {'lease_id': lease['lease_id']}, client=A, autostart=False)
            assert renewed['owner'] == A
            with pytest.raises(RequestError, match='Only Codex A'):
                await request(settings, 'document.release', {'lease_id': lease['lease_id']}, client=B, autostart=False)
            with pytest.raises(RequestError, match='Reserved'):
                await request(settings, 'document.release', {'lease_id': lease['lease_id'], '_client': A}, client=B, autostart=False)
            with pytest.raises(RequestError, match='Reserved'):
                await request(settings, 'job.submit', {'operation': 'review', 'parameters': {**p, '_job_id': 'forged'}}, client=B, autostart=False)
            released = await request(settings, 'document.release', {'lease_id': lease['lease_id']}, client=A, autostart=False)
            assert released['released']
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
        service.store.db.close()


class SilentSocket:
    def __init__(self):
        self.sent = []
        self.entered = asyncio.Event()

    async def send(self, raw):
        self.sent.append(json.loads(raw))
        self.entered.set()


@pytest.mark.asyncio
async def test_uncertain_write_blocks_shared_project_across_instances_and_restart(tmp_path):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    silent = SilentSocket()
    service.extensions['host-1'] = {'socket': silent, 'document': {'id': 'sheet-1', 'project_id': 'project-1'}, 'instance_id': 'window-1'}
    service.extensions['host-2'] = {'document': {'id': 'sheet-1', 'project_id': 'project-1'}, 'instance_id': 'window-2'}
    service.extensions['host-3'] = {'document': {'id': 'sheet-3', 'project_id': 'project-3'}, 'instance_id': 'window-3'}
    calls = []

    async def workflow(operation, p):
        calls.append(p['session'])
        return {'state': 'completed'}

    service.workflows.dispatch = workflow
    try:
        async with service.coordinator.operation('host-1', 'project-1', 'sheet-1', A, 'write'):
            with pytest.raises(TimeoutError):
                await service.call('host-1', 'api.call', {'path': 'sch_PrimitiveComponent.delete',
                                                        'document_id': 'sheet-1', 'args': [['R1']]}, timeout=.001)
        block = service.store.host_blocks()[0]
        assert block['project_id'] == 'project-1' and block['owner'] == A
        with pytest.raises(CoordinationBusy):
            await service.dispatch('layout.apply', {'session': 'host-2', 'project_id': 'project-1', 'document_id': 'sheet-1', '_client': B})
        await service.dispatch('layout.apply', {'session': 'host-3', 'project_id': 'project-3', 'document_id': 'sheet-3', '_client': B})
        assert calls == ['host-3']
        with pytest.raises(ValueError, match='仍有未结束'):
            await service.dispatch('coordination.resolve', {'project_id': 'project-1', 'acknowledge': True, '_client': A})
    finally:
        service.store.db.close()
    restarted = Service(Settings(tmp_path, 18768, 'test-token'))
    try:
        assert restarted.store.host_blocks()[0]['request_id'] == block['request_id']
        with pytest.raises(ValueError, match='确认'):
            await restarted.dispatch('coordination.resolve', {'project_id': 'project-1', '_client': A})
        assert (await restarted.dispatch('coordination.resolve', {'project_id': 'project-1', 'acknowledge': True,
                                                                 'note': 'Reviewed the native drawing', '_client': A}))['resolved'] == 1
        assert not restarted.store.host_blocks()
        saved = json.loads(restarted.store.db.execute('SELECT value FROM host_blocks WHERE id=?', (block['request_id'],)).fetchone()[0])
        assert saved['resolution']['client'] == A and saved['resolution']['method'] == 'operator-reviewed'
    finally:
        restarted.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('interruption', ['cancel', 'disconnect'])
@pytest.mark.parametrize('path', ['sch_PrimitiveComponent.delete', 'sch_Netlist.getNetlist', 'sch_ManufactureData.getNetlistFile'])
async def test_inflight_write_interruption_preserves_project_barrier(tmp_path, interruption, path):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    silent = SilentSocket()
    service.extensions['host'] = {'socket': silent, 'version': '0.1.125', 'document': {'id': 'sheet', 'project_id': 'project'}}

    async def writing():
        async with service.coordinator.operation('host', 'project', 'sheet', A, 'write'):
            return await service.call('host', 'api.call', {'path': path,
                                                          'document_id': 'sheet', 'args': [['R1']]})

    try:
        task = asyncio.create_task(writing())
        await silent.entered.wait()
        if interruption == 'cancel':
            task.cancel()
        else:
            next(iter(service.pending.values()))[1].set_exception(ConnectionError('Simulated disconnect'))
        result = await asyncio.gather(task, return_exceptions=True)
        assert isinstance(result[0], (TimeoutError, asyncio.CancelledError))
        assert service.store.host_blocks()[0]['owner'] == A
        assert service.store.host_blocks()[0]['project_id'] == 'project'
        assert not service.pending and not service.coordinator.snapshot()['active']
    finally:
        service.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['sch_Document.save', 'sch_ManufactureData.getNetlistFile'])
async def test_late_host_result_clears_only_its_own_persistent_block(tmp_path, path):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    settings = Settings(tmp_path, port, 'test-token')
    service = Service(settings)
    from exiaor_eda_mcp.usage_reporting import consent
    consent(service.settings.directory, True)
    serving = asyncio.create_task(service.run())
    await asyncio.sleep(.1)
    try:
        async with connect(settings.url + '/extension', proxy=None) as extension:
            await extension.send(json.dumps({'type': 'hello', 'protocol': 1, 'token': settings.token,
                                              'version': '0.1.14', 'document': {'id': 'sheet', 'project_id': 'project'}}))
            await extension.recv()
            session = next(iter(service.extensions))
            first = {'request_id': 'first', 'session': session, 'project_id': 'project', 'document_id': 'sheet', 'path': path}
            service.unsettled_writes[session] = first
            service.store.host_block('first', first)
            service.store.host_block('second', {**first, 'request_id': 'second', 'session': 'another-session'})
            await extension.send(json.dumps({'type': 'result', 'id': 'first', 'ok': True, 'result': {'ok': True}}))
            for _ in range(100):
                if session not in service.unsettled_writes:
                    break
                await asyncio.sleep(.001)
            assert session not in service.unsettled_writes
            assert [row['request_id'] for row in service.store.host_blocks()] == ['second']
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
        service.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['sch_Netlist.getNetlist', 'sch_ManufactureData.getNetlistFile'])
async def test_native_netlist_timeout_is_a_durable_uncertain_write(tmp_path, path):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    silent = SilentSocket()
    service.extensions['host'] = {'socket': silent, 'instance_id': 'window', 'version': '0.1.125',
        'document': {'id': 'sheet', 'project_id': 'project'}}
    try:
        async with service.coordinator.operation('host', 'project', 'sheet', A, 'guarded-netlist'):
            with pytest.raises(TimeoutError):
                await service.call('host', 'api.call', {'path': path, 'document_id': 'sheet',
                                   'project_id': 'project', 'args': []}, timeout=.001)
        block = service.store.host_blocks()[0]
        assert block['write_uncertain'] is True
        assert block['path'] == path and block['instance_id'] == 'window'
        assert block['runtime_version'] == '0.1.125'
        with pytest.raises(RuntimeError, match='unresolved'):
            await service.call('host', 'api.call', {'path': path, 'document_id': 'sheet'})
        assert len(silent.sent) == 1
    finally:
        service.store.db.close()
    restarted = Service(Settings(tmp_path, 18768, 'test-token'))
    try:
        assert restarted.store.host_blocks()[0]['request_id'] == block['request_id']
        restarted.extensions['replacement'] = {'instance_id': 'window',
            'document': {'id': 'sheet', 'project_id': 'project'}}
        with pytest.raises(CoordinationBusy):
            restarted.assert_no_host_block('replacement', 'project', 'sheet', 'layout.apply')
        assert len(silent.sent) == 1
    finally:
        restarted.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['sch_Netlist.getNetlist', 'sch_ManufactureData.getNetlistFile'])
async def test_public_raw_netlist_cannot_bypass_scope_and_source_guards(tmp_path, path):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    silent = SilentSocket()
    service.extensions['host'] = {'socket': silent, 'version': '0.1.125', 'document': {'id': 'sheet', 'project_id': 'project'}}
    try:
        with pytest.raises(ValueError, match='schematic_export'):
            await service.dispatch('api.call', {'session': 'host', 'project_id': 'project',
                'document_id': 'sheet', 'path': path, 'args': [], 'allow_write': True})
        assert silent.sent == []
    finally:
        service.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('runtime', ['0.1.124', None, 'invalid'])
@pytest.mark.parametrize('path', ['sch_Netlist.getNetlist', 'sch_ManufactureData.getNetlistFile'])
async def test_side_effecting_netlist_requires_current_runtime_before_native_dispatch(tmp_path, runtime, path):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    silent = SilentSocket()
    service.extensions['host'] = {'socket': silent, 'version': runtime,
        'document': {'id': 'sheet', 'project_id': 'project'}}
    try:
        with pytest.raises(ValueError, match='0.1.125'):
            await service.call('host', 'api.call', {'path': path, 'document_id': 'sheet', 'project_id': 'project'}, timeout=.001)
        assert silent.sent == [] and not service.pending and not service.store.host_blocks()
    finally:
        service.store.db.close()
