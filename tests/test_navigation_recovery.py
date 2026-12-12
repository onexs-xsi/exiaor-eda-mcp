import json
import time

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.dashboard import state
from exiaor_eda_mcp.desktop import DesktopWindow
from exiaor_eda_mcp.document_source import content_fingerprint, parse_source
from exiaor_eda_mcp.navigation_recovery import read_allowed
from exiaor_eda_mcp.service import Service


@pytest.fixture
def setup(tmp_path):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    block = dict(request_id='old-activation', session='origin', instance_id='first',
                 project_id='project', document_id='pcb', path='', write_uncertain=True)
    service.host_receipts.dispatched(block['request_id'], {**block, 'action': 'documents.activate'})
    service.store.host_block(block['request_id'], block)
    service.unsettled_writes['origin'] = block
    current = dict(project_id='project', id='pcb', tab_id='pcb@project', type=3)
    service.extensions['origin'] = {'instance_id': 'first', 'last_seen': time.time(),
        'native_document_heartbeat': time.time(), 'document': current, 'delivery_protocol': 1, 'version': '0.2.47'}
    source = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb","updateTime":1}\n{"type":"LINE","id":"e1"}||{"x":0}'
    calls = []
    async def host(session, action, parameters, **kwargs):
        assert read_allowed(service, session, action, parameters, kwargs['recovery_request_id'])
        calls.append(action)
        if action == 'documents.ready':
            return {'current': dict(current), 'readiness': {'method': 'native_project_and_document_ready',
                'project_tree_ready': True, 'project_state': 'ready', 'document_state': 'ready'}}
        assert parameters['path'] == 'sys_FileManager.getDocumentSource' and parameters['args'] == []
        return source.replace('"updateTime":1', f'"updateTime":{len(calls)}')
    service._call_host = host
    try:
        yield service, block, source, calls
    finally:
        service.store.db.close()


@pytest.mark.parametrize('replace', [True, False])
async def test_legacy_block_resolves_only_after_two_reads(setup, replace):
    service, block, source, calls = setup
    visible = state(service)['blocks'][0]
    assert visible['navigation_recovery'] and DesktopWindow._block_action(visible) == '切换活动图纸'
    assert (await service.dispatch('coordination.status', {}))['blocks'][0]['action'] == 'documents.activate'
    expected = content_fingerprint(parse_source(source, {}, 'pcb'))
    session = 'origin'
    if replace:
        session = 'reopened'
        peer = service.extensions.pop('origin')
        service.extensions[session] = {**peer, 'instance_id': 'second'}
    result = await service.dispatch('coordination.reconcile_navigation', dict(request_id=block['request_id'],
        session=session, expected_fingerprint=expected, original_client_closed=replace))
    assert result['resolved'] == 1 and result['source_fingerprint'] == expected
    assert result['old_request_result'] == 'unknown' and result['request_replayed'] is False
    assert calls == ['documents.ready', 'api.call', 'documents.ready', 'api.call', 'documents.ready']
    assert not service.store.host_blocks() and not service.unsettled_writes
    assert not service.active_operations and not service.navigation_reads
    stored = json.loads(service.store.db.execute('select value from artifacts where id=?', (result['evidence_id'],)).fetchone()[0])
    a, b = stored['samples']
    assert a['source_sha256'] != b['source_sha256'] and a['ordered_records_sha256'] == b['ordered_records_sha256']
    again = await service.dispatch('coordination.reconcile_navigation', {'request_id': block['request_id']})
    assert again['resolved'] == 0 and len(calls) == 5


@pytest.mark.parametrize('case', ['mutation', 'no_journal', 'path', 'document', 'original_online',
    'other_instance_online', 'explicit_exit_missing', 'stale', 'busy', 'other_block', 'scope', 'tab',
    'not_ready', 'dochead', 'source_changed', 'wrong_fingerprint', 'additional_block_during_proof'])
async def test_navigation_cannot_clear_uncertain_mutations_or_unverified_target(setup, case):
    service, block, source, calls = setup
    p = {'request_id': block['request_id']}
    peer = service.extensions['origin']
    if case in ('mutation', 'no_journal', 'path', 'document'):
        if case == 'mutation':
            service.store.db.execute('update host_requests set value=?',
                (json.dumps({**block, 'action': 'documents.close'}),))
        if case == 'no_journal': service.store.db.execute('delete from host_requests')
        if case == 'path': block['path'] = 'sch_PrimitiveComponent.create'
        if case == 'document': block['document_id'] = 'foreign'
        service.store.host_block(block['request_id'], {**block, 'action': 'documents.activate'})
    elif case in ('original_online', 'other_instance_online', 'explicit_exit_missing'):
        service.extensions['reopened'] = {**peer, 'instance_id': 'second'}
        p.update(session='reopened', original_client_closed=case != 'explicit_exit_missing')
        if case != 'original_online':
            service.extensions.pop('origin')
        if case == 'other_instance_online':
            service.extensions['reconnected-original'] = peer
    elif case == 'stale': peer['native_document_heartbeat'] -= 600
    elif case == 'busy': service.pending['active'] = ('origin', None)
    elif case == 'wrong_fingerprint': p['expected_fingerprint'] = 'f' * 64
    elif case == 'scope': p['project_id'] = 'foreign'
    elif case == 'other_block': service.store.host_block('other', {**block, 'request_id': 'other'})
    else:
        original = service._call_host
        async def modified(session, action, parameters, **kwargs):
            value = await original(session, action, parameters, **kwargs)
            if case == 'tab' and action == 'documents.ready': value['current']['tab_id'] = 'different'
            if case == 'not_ready' and action == 'documents.ready': value['readiness']['project_state'] = 'loading'
            if case == 'dochead' and action == 'api.call': value = source.replace('"PCB"', '"SCH_PAGE"')
            if case == 'source_changed' and calls.count('api.call') == 2 and action == 'api.call':
                value = source.replace('"x":0', '"x":1')
            if case == 'additional_block_during_proof':
                service.store.host_block('other', {**block, 'request_id': 'other'})
            return value
        service._call_host = modified
    with pytest.raises(ValueError):
        await service.dispatch('coordination.reconcile_navigation', p)
    assert any(b['request_id'] == block['request_id'] for b in service.store.host_blocks())
    assert not service.navigation_reads and not service.active_operations
    assert set(calls) <= {'documents.ready', 'api.call'}


def test_private_read_scope(setup):
    service, block, _, _ = setup
    key = block['request_id']
    target = {'project_id': 'project', 'document_id': 'pcb'}
    assert not read_allowed(service, 'origin', 'documents.ready', target, key)
    service.navigation_reads[key] = ('origin', 'project', 'pcb')
    assert read_allowed(service, 'origin', 'documents.ready', target, key)
    for action, extra in [('documents.activate', {}), ('api.call', {'path': 'sys_FileManager.setDocumentSource', 'args': []}),
                          ('documents.ready', {'document_id': 'other'}), ('documents.ready', {'extra': 'x'})]:
        assert not read_allowed(service, 'origin', action, {**target, **extra}, key)
    assert not read_allowed(service, 'another', 'documents.ready', target, key)


@pytest.mark.parametrize('case', ['offline', 'already_active', 'different'])
async def test_navigation_probes_renderer_before_dispatch(setup, case):
    service, _, _, calls = setup
    service.store.resolve_host_block('old-activation', {})
    service.unsettled_writes.clear()
    peer = service.extensions['origin']
    async def host(session, action, parameters, **kwargs):
        calls.append(action)
        if action == 'api.call':
            assert parameters['path'] == 'dmt_SelectControl.getCurrentDocumentInfo' and not parameters['args']
            if case == 'offline': raise TimeoutError('native probe timeout')
            return {'uuid': 'pcb' if case == 'already_active' else 'sheet', 'parentProjectUuid': 'project'}
        return {'current': peer['document']}
    service.call = host
    if case == 'offline':
        with pytest.raises(TimeoutError, match='尚未发送'):
            await service.activate_target('origin', 'project', 'pcb', explicit=True)
        assert calls == ['api.call'] and not service.store.host_blocks()
    else:
        await service.activate_target('origin', 'project', 'pcb', explicit=True)
        assert calls == ['api.call', 'documents.ready' if case == 'already_active' else 'documents.activate']
