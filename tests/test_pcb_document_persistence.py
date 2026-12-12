"""Current-PCB save/close exercises real Service, Store, Workflows and RPC barriers."""
import asyncio
from copy import deepcopy
import json

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service

P = {'session': 'host', 'project_id': 'project', 'document_id': 'pcb', 'save_before_close': True,
     'exclusive_editor_control': True, '_client': {'id': 'test-owner', 'name': 'Test owner'}}


def native_source(doc, kind, value=0):
    return (json.dumps({'type': 'DOCHEAD', 'id': 'head'}) + '||' +
            json.dumps({'uuid': doc, 'docType': kind}) + '|\n' +
            json.dumps({'type': 'RECT', 'id': 'r'}) + '||' + json.dumps({'x': value, 'width': 10}) + '|')


def tab(doc='pcb', kind=3):
    return {'tabId': doc + '@project', 'documentType': kind, 'data': {
        'doctype': kind, 'pid': 'project', 'data-model-sheet-uuid': doc, 'containerId': 'main',
        **({'data-schematic-uuid': 'schematic'} if kind == 1 else {})}}


class NativeSocket:
    """Only the official native boundary is substituted; the backend is real."""
    def __init__(self, service):
        self.service = service; self.tabs = [tab(), tab('sheet', 1)]; self.active = 'pcb'
        self.sources = {'pcb': native_source('pcb', 'PCB'), 'sheet': native_source('sheet', 'SCH', 7)}
        self.calls = []; self.failure = None; self.closed_requested = False; self.close_polls = 0
        self.delay_close = 0; self.source_reads = 0
        self.empty_failure = None; self.empty_reads = 0
        self.deep_tab_metadata = False
        self.tab_projection_failure = None

    def current(self):
        row = next((row for row in self.tabs if row['tabId'] == self.active + '@project'), None)
        return ({'uuid': self.active, 'parentProjectUuid': 'project', 'tabId': row['tabId'],
                 'documentType': row['documentType']} if row else None)

    def inventory(self):
        if self.closed_requested:
            self.close_polls += 1
            if self.close_polls > self.delay_close:
                self.tabs = [row for row in self.tabs if row['tabId'] != 'pcb@project']; self.active = 'sheet'
        rows = [{'tab_id': row['tabId'], 'type': row['documentType'],
                 'document_id': row['data']['data-model-sheet-uuid'], 'project_id': row['data']['pid'],
                 'split_screen_id': 'main', 'unsaved': None} for row in self.tabs]
        current = self.current()
        result = {'tabs': rows, 'warnings': [], 'projects': [], 'current': {
            'id': current['uuid'], 'project_id': current['parentProjectUuid'],
            'tab_id': current['tabId'], 'type': current['documentType']} if current else None}
        if self.closed_requested and self.empty_failure:
            self.empty_reads += 1
            if self.empty_failure == 'projection_only': return {'tabs': [], 'warnings': [], 'current': None}
            if self.empty_failure == 'missing_current': result.pop('current', None)
            if self.empty_failure == 'warnings': result['warnings'] = ['incomplete']
            if self.empty_failure == 'unstable' and self.empty_reads > 1: result['tabs'] = [{'tab_id': 'unexpected'}]
        return result

    async def send(self, encoded):
        request = json.loads(encoded); parameters = request['parameters']; action = request['action']
        path = parameters.get('path', action); self.calls.append((path, deepcopy(parameters), self.active))
        future = self.service.pending[request['id']][1]
        try:
            if action == 'documents.list':
                if self.closed_requested and self.failure == 'observe_timeout':
                    await asyncio.sleep(1)
                value = self.inventory()
            elif path == 'dmt_SelectControl.getCurrentDocumentInfo':
                if self.closed_requested: assert parameters['document_id'] == ''
                value = {'uuid': 'unexpected'} if self.closed_requested and self.empty_failure == 'native_current_present' else self.current()
            elif path == 'dmt_EditorControl.getTabsBySplitScreenId':
                if self.closed_requested: assert parameters['document_id'] == ''
                value = None if self.closed_requested and self.empty_failure == 'split_none' else deepcopy(self.tabs)
                if parameters.get('result_projection') == 'editor-tab-identity-v1':
                    if self.tab_projection_failure != 'ignored':
                        value = {'projection': 'unknown' if self.tab_projection_failure == 'unknown' else 'editor-tab-identity-v1',
                                 'tabs': None if self.tab_projection_failure == 'missing_tabs' else value}
                elif self.deep_tab_metadata:
                    raise RuntimeError('Result nesting exceeds supported depth')
            elif path == 'sys_FileManager.getDocumentSource':
                self.source_reads += 1
                if self.failure == 'before_save_drift' and self.source_reads == 2:
                    self.sources['pcb'] = native_source('pcb', 'PCB', 1)
                value = self.sources[self.active]
            elif path == 'pcb_Document.save':
                assert self.active == 'pcb'
                if self.failure == 'save_timeout': raise TimeoutError('Native save timed out')
                if self.failure == 'save_source_drift': self.sources['pcb'] = native_source('pcb', 'PCB', 2)
                if self.failure == 'save_target_drift': self.active = 'sheet'
                if self.failure == 'save_tab_drift': self.tabs[0]['data']['pid'] = 'foreign'
                value = False if self.failure == 'save_false' else True
            elif path == 'dmt_EditorControl.closeDocument':
                assert parameters['args'] == ['pcb@project'] and parameters['document_id'] == ''
                if self.failure == 'close_timeout': raise TimeoutError('Native close timed out')
                value = self.failure != 'close_false'
                self.closed_requested = value
            elif path == 'dmt_EditorControl.activateDocument':
                self.active = parameters['args'][0].split('@')[0]; value = True
            else: raise AssertionError((action, parameters))
            future.set_result(value)
        except Exception as error:
            future.set_exception(error)


@pytest.fixture
def live(tmp_path):
    service = Service(Settings(tmp_path, 18767, 'test-only'))
    host = NativeSocket(service)
    service.extensions['host'] = {'socket': host, 'version': '0.1.126', 'last_seen': 0,
        'document': {'id': 'pcb', 'project_id': 'project', 'tab_id': 'pcb@project', 'type': 3}}
    yield service, host
    service.store.db.close()


async def close(service, parameters=None):
    from exiaor_eda_mcp.pcb_document_persistence import close_pcb
    return await close_pcb(service, P if parameters is None else parameters)


async def test_pcb_close_preserves_identity_checks_with_deep_native_tab_ui_metadata(live):
    service, host = live
    host.deep_tab_metadata = True
    result = await close(service)
    assert result['saved'] is True and result['closed'] is True
    paths = [path for path, _, _ in host.calls]
    assert paths.count('pcb_Document.save') == paths.count('dmt_EditorControl.closeDocument') == 1


@pytest.mark.parametrize('failure', ['ignored', 'unknown', 'missing_tabs'])
async def test_missing_or_unreadable_native_projection_never_proves_a_save_scope(live, failure):
    service, host = live
    host.tab_projection_failure = failure
    with pytest.raises(ValueError, match='projection|tabs'):
        await close(service)
    assert not any(path in ('pcb_Document.save','dmt_EditorControl.closeDocument','sys_FileManager.getDocumentSource')
                   for path, _, _ in host.calls)
    assert service.store.db.execute("SELECT count(*) FROM artifacts WHERE kind='document-backup'").fetchone()[0] == 0


@pytest.fixture(autouse=True)
async def claimed(live):
    service, _ = live
    await service.coordinator.claim('host', 'project', 'pcb', P['_client'])


@pytest.mark.parametrize('value', ['missing', False, None, 1, 'true'])
async def test_exclusive_editor_control_requires_explicit_true_before_reads_backup_or_writes(live, value):
    service, host = live; parameters = dict(P)
    if value == 'missing': parameters.pop('exclusive_editor_control')
    else: parameters['exclusive_editor_control'] = value
    with pytest.raises(ValueError, match='exclusive_editor_control'):
        await close(service, parameters)
    assert host.calls == []
    assert service.store.db.execute("SELECT count(*) FROM artifacts WHERE kind='document-backup'").fetchone()[0] == 0


@pytest.mark.parametrize('failure', ['missing', 'missing_client', 'foreign_owner', 'foreign_document', 'foreign_project', 'foreign_session', 'expired'])
async def test_exclusive_close_requires_callers_exact_valid_lease_before_backup_or_writes(live, failure):
    service, host = live; parameters = dict(P)
    lease = service.coordinator.snapshot()['leases'][0]
    await service.coordinator.release(lease['lease_id'], P['_client'])
    if failure not in ('missing', 'missing_client'):
        args = ['host', 'project', 'pcb', P['_client']]
        if failure == 'foreign_owner': args[3] = {'id': 'other'}
        if failure == 'foreign_document': args[2] = 'other'
        if failure == 'foreign_project': args[1] = 'other'
        if failure == 'foreign_session': args[0] = 'other'
        await service.coordinator.claim(*args)
        if failure == 'expired': service.coordinator._clock = lambda: 10**15
    if failure == 'missing_client':
        await service.coordinator.claim('host', 'project', 'pcb', P['_client'])
        parameters.pop('_client')
    with pytest.raises(ValueError, match='lease'):
        await close(service, parameters)
    assert host.calls == []
    assert service.store.db.execute("SELECT count(*) FROM artifacts WHERE kind='document-backup'").fetchone()[0] == 0


async def test_expired_but_busy_retained_lease_is_not_permission_to_start_pcb_close(live):
    service, host = live
    async with service.coordinator.operation('host', 'project', 'pcb', P['_client'], 'documents.close'):
        service.coordinator._clock = lambda: 10**15
        retained = service.coordinator.snapshot()['leases'][0]
        assert retained['busy'] is True and retained['expires_in_seconds'] == 0
        with pytest.raises(ValueError, match='lease'):
            await close(service)
    assert host.calls == []


def writes(host):
    return [path for path, _, _ in host.calls if path in {'pcb_Document.save', 'dmt_EditorControl.closeDocument'}]


async def test_dirty_none_saves_one_backed_up_pcb_and_closes_without_touching_schematic(live):
    service, host = live; original = deepcopy(host.sources)
    result = await close(service)
    assert result['closed'] is True and result['saved'] is True and result['reopen_verified'] is False
    assert result['source_fingerprint'] and result['backup_id']
    backup = service.store.get(result['backup_id'])
    assert backup['source'] == original['pcb'] and backup['kind'] == 'pcb'
    assert service.store.operation_receipt(result['receipt_id'])['state'] == 'closed_reopen_unverified'
    assert writes(host) == ['pcb_Document.save', 'dmt_EditorControl.closeDocument']
    assert host.sources == original and host.tabs == [tab('sheet', 1)]
    assert all(active == 'pcb' for path, _, active in host.calls if path == 'sys_FileManager.getDocumentSource')
    assert not any(path in {'sch_Document.save', 'dmt_EditorControl.openDocument', 'dmt_EditorControl.getSplitScreenTree'} for path, _, _ in host.calls)


@pytest.mark.parametrize('failure,expected', [
    ('save_false', ['pcb_Document.save']), ('save_source_drift', ['pcb_Document.save']),
    ('save_target_drift', ['pcb_Document.save']), ('save_tab_drift', ['pcb_Document.save']),
    ('before_save_drift', []), ('close_false', ['pcb_Document.save', 'dmt_EditorControl.closeDocument'])])
async def test_failed_ack_source_or_target_proof_never_closes_unverified_pcb(live, failure, expected):
    service, host = live; host.failure = failure; original_sheet = host.sources['sheet']
    with pytest.raises((ValueError, RuntimeError)):
        await close(service)
    assert writes(host) == expected and host.sources['sheet'] == original_sheet
    receipts = [json.loads(row[0]) for row in service.store.db.execute('SELECT value FROM operation_receipts')]
    assert receipts and receipts[-1]['state'] == 'partial' and receipts[-1]['closed'] is False
    assert receipts[-1]['backup_id']


@pytest.mark.parametrize('failure', ['save_timeout', 'close_timeout'])
async def test_real_rpc_timeout_retains_unknown_write_barrier_and_never_retries(live, failure):
    service, host = live; host.failure = failure
    with pytest.raises(TimeoutError): await close(service)
    assert writes(host).count('pcb_Document.save') == 1
    assert writes(host).count('dmt_EditorControl.closeDocument') == (failure == 'close_timeout')
    assert service.unsettled_writes['host']['write_uncertain'] is True
    assert service.store.host_blocks()
    receipts = [json.loads(row[0]) for row in service.store.db.execute('SELECT value FROM operation_receipts')]
    assert receipts[-1]['state'] == 'partial' and receipts[-1]['write_outcome_unknown'] is True
    assert receipts[-1]['backup_id'] and receipts[-1]['source_fingerprint']
    assert receipts[-1]['save_attempted'] and receipts[-1]['close_attempted'] == (failure == 'close_timeout')
    with pytest.raises(RuntimeError, match='unresolved'):
        await service.call('host', 'api.call', {'path': 'dmt_SelectControl.getCurrentDocumentInfo', 'args': []})


@pytest.mark.parametrize('value', [False, None, 0, 'true'])
async def test_only_default_or_explicit_true_allows_save_close(live, value):
    service, host = live
    with pytest.raises(ValueError, match='save'):
        await close(service, {**P, 'save_before_close': value})
    assert writes(host) == []


async def test_duplicate_tab_identity_refuses_save_and_close(live):
    service, host = live; host.tabs.append(deepcopy(host.tabs[0]))
    with pytest.raises(ValueError, match='duplicate|unique'):
        await close(service)
    assert writes(host) == []


async def test_default_true_still_saves_before_close(live):
    service, host = live
    parameters = dict(P); parameters.pop('save_before_close')
    result = await close(service, parameters)
    assert result['saved'] and result['closed']
    assert writes(host) == ['pcb_Document.save', 'dmt_EditorControl.closeDocument']


@pytest.mark.parametrize('failure', ['wrong_active', 'wrong_type', 'wrong_project', 'wrong_tab'])
async def test_initial_native_identity_mismatch_never_backs_up_saves_or_closes(live, failure):
    service, host = live
    if failure == 'wrong_active': host.active = 'sheet'
    if failure == 'wrong_type': host.tabs[0]['documentType'] = 1; host.tabs[0]['data']['doctype'] = 1
    if failure == 'wrong_project': host.tabs[0]['data']['pid'] = 'foreign'
    if failure == 'wrong_tab': host.tabs[0]['tabId'] = 'other@project'
    with pytest.raises(ValueError): await close(service)
    assert writes(host) == []
    assert not service.store.db.execute("SELECT id FROM artifacts WHERE kind='document-backup'").fetchall()


async def test_second_open_pcb_is_not_activated_read_backed_up_or_saved(live):
    service, host = live; host.tabs.append(tab('second', 3))
    host.sources['second'] = native_source('second', 'PCB', 99); original = deepcopy(host.sources)
    result = await close(service)
    assert result['closed'] and host.sources == original
    assert writes(host) == ['pcb_Document.save', 'dmt_EditorControl.closeDocument']
    backups = [json.loads(row[0]) for row in service.store.db.execute("SELECT value FROM artifacts WHERE kind='document-backup'")]
    assert len(backups) == 1 and backups[0]['document']['id'] == 'pcb'
    assert all(active == 'pcb' for path, _, active in host.calls if path == 'sys_FileManager.getDocumentSource')


async def test_service_activates_only_the_already_open_exact_pcb_then_uses_guarded_close(live):
    service, host = live; host.active = 'sheet'
    service.extensions['host']['document'] = {'id': 'sheet', 'project_id': 'project', 'tab_id': 'sheet@project', 'type': 1}
    result = await service.dispatch('documents.close', P)
    assert result['closed'] and result['saved']
    activations = [parameters['args'] for path, parameters, _ in host.calls if path == 'dmt_EditorControl.activateDocument']
    assert activations == [['pcb@project']]
    assert not any(path in {'dmt_EditorControl.openDocument', 'documents.activate', 'documents.close'} for path, _, _ in host.calls)
    assert service.extensions['host']['document'] is None
    assert service.extensions['host']['force_activation'] is True


async def test_service_type3_route_uses_backend_save_close_instead_of_legacy_runtime_close(live):
    service, host = live
    result = await service._dispatch('documents.close', {**P, 'save_before_close': True})
    assert result['closed'] and result['saved']
    assert not any(path == 'documents.close' for path, _, _ in host.calls)
    assert writes(host) == ['pcb_Document.save', 'dmt_EditorControl.closeDocument']


async def test_close_ack_observes_disappearance_without_replay(live, monkeypatch):
    from exiaor_eda_mcp import pcb_document_persistence as module
    monkeypatch.setattr(module, 'CLOSE_POLL_INTERVAL', 0)
    service, host = live; host.delay_close = 2
    result = await close(service)
    assert result['closed'] and host.close_polls == 3
    assert writes(host).count('dmt_EditorControl.closeDocument') == 1


@pytest.mark.parametrize('failure', ['stays_open', 'observe_timeout'])
async def test_close_observation_is_bounded_and_never_claims_closed(live, monkeypatch, failure):
    from exiaor_eda_mcp import pcb_document_persistence as module
    monkeypatch.setattr(module, 'CLOSE_POLL_INTERVAL', 0)
    monkeypatch.setattr(module, 'CLOSE_MAX_POLLS', 3)
    monkeypatch.setattr(module, 'CLOSE_WAIT_SECONDS', .02)
    service, host = live; host.delay_close = 100; host.failure = failure
    result = await close(service)
    assert result['state'] == 'close_acknowledged_observation_unverified' and result['closed'] is None
    assert result['requires_attention'] is True
    assert writes(host).count('dmt_EditorControl.closeDocument') == 1
    receipts = [json.loads(row[0]) for row in service.store.db.execute('SELECT value FROM operation_receipts')]
    assert receipts[-1]['state'] == 'close_acknowledged_observation_unverified' and receipts[-1]['closed'] is None


async def test_only_pcb_can_be_proven_closed_by_independent_empty_split_and_current_reads(live):
    service, host = live; host.tabs = [tab()]
    result = await close(service)
    assert result['saved'] is True and result['closed'] is True and result['reopen_verified'] is False
    assert result['close_observation']['method'] == 'independent_empty_editor_proof'
    assert result['close_observation']['known_split_ids'] == ['main']
    assert writes(host) == ['pcb_Document.save', 'dmt_EditorControl.closeDocument']
    after_close = host.calls[next(i for i, row in enumerate(host.calls) if row[0] == 'dmt_EditorControl.closeDocument') + 1:]
    assert any(path == 'dmt_EditorControl.getTabsBySplitScreenId' and p['args'] == ['main'] and p['document_id'] == '' for path, p, _ in after_close)
    assert any(path == 'dmt_SelectControl.getCurrentDocumentInfo' and p['document_id'] == '' for path, p, _ in after_close)


@pytest.mark.parametrize('failure', ['projection_only', 'native_current_present', 'split_none', 'missing_current', 'warnings', 'unstable'])
async def test_empty_projection_without_independent_stable_proof_reports_unknown_not_closed(live, failure):
    service, host = live; host.tabs = [tab()]; host.empty_failure = failure
    if failure == 'projection_only': host.delay_close = 100
    result = await close(service)
    assert result['saved'] is True and result['closed'] is None
    assert result['state'] == 'close_acknowledged_observation_unverified'
    assert result['requires_attention'] is True and result['reopen_verified'] is False
    assert writes(host) == ['pcb_Document.save', 'dmt_EditorControl.closeDocument']
    receipt = service.store.operation_receipt(result['receipt_id'])
    assert receipt['close_ack'] is True and receipt['closed'] is None
