import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from exiaor_eda_mcp.lab_workflows import LabWorkflows, authorized_project
from exiaor_eda_mcp.store import Store


def test_only_exact_authorized_project_and_name_can_be_used(tmp_path):
    (tmp_path / 'test-scope.json').write_text(json.dumps({'projects': [{'id': 'test-id', 'name': 'exiaor-eda-mcp_PyTool_验证'}]}), encoding='utf-8')
    assert authorized_project(tmp_path, 'test-id', {'uuid': 'test-id', 'friendlyName': 'exiaor-eda-mcp_PyTool_验证'})
    for requested, actual in [('production', {'uuid': 'production', 'friendlyName': 'Production'}),
                              ('test-id', {'uuid': 'production', 'friendlyName': 'exiaor-eda-mcp_PyTool_验证'}),
                              ('test-id', {'uuid': 'test-id', 'friendlyName': 'Renamed'})]:
        with pytest.raises(ValueError):
            authorized_project(tmp_path, requested, actual)


@pytest.mark.asyncio
async def test_scope_failure_never_reaches_management_write(tmp_path):
    (tmp_path / 'test-scope.json').write_text(json.dumps({'projects': [{'id': 'test-id', 'name': 'Test'}]}), encoding='utf-8')
    workflow = LabWorkflows()
    workflow.service = SimpleNamespace(settings=SimpleNamespace(directory=tmp_path),
        call=AsyncMock(return_value={'uuid': 'other', 'friendlyName': 'Other'}))
    with pytest.raises(ValueError, match='identity'):
        await workflow.lab_fixture_create({'session': 's', 'project_id': 'test-id', 'name': 'exiaor-eda-mcp_Test_safe'})
    assert workflow.service.call.await_count == 1
    assert workflow.service.call.await_args.args[2]['path'] == 'dmt_Project.getCurrentProjectInfo'


def make_board(index, name=None):
    name = name or f'Board{index}'
    return {'itemType': 'Board', 'name': name, 'parentProjectUuid': 'test-id',
            'schematic': {'uuid': f'sch{index}', 'parentBoardName': name, 'page': [{'uuid': f'page{index}'}]},
            'pcb': {'uuid': f'pcb{index}', 'parentBoardName': name}}


def lab_harness(tmp_path, bug=None, *, with_panel=True, host_version='4.0.0'):
    (tmp_path / 'test-scope.json').write_text(json.dumps({'projects': [{'id': 'test-id', 'name': 'Test'}]}), encoding='utf-8')
    state = {'itemType': 'Project', 'uuid': 'test-id', 'friendlyName': 'Test', 'data': [make_board(1)]}
    if with_panel:
        state['data'].append({'itemType': 'Panel', 'uuid': 'panel1', 'name': 'Panel1'})
    writes = []
    panel_ready = False
    pending_panel_name = None

    async def call(session, action, p):
        nonlocal panel_ready, pending_panel_name
        if action == 'documents.activate':
            writes.append((action, p))
            assert p == {'project_id': 'test-id', 'document_id': 'panel1'}
            if bug == 'panel-open-failed':
                raise RuntimeError('Target Panel could not be opened')
            if bug == 'metadata-changed-on-open':
                state['data'][0]['name'] = 'Changed during panel activation'
            panel_ready = bug != 'panel-not-ready'
            return {
                'id': 'other-panel' if bug == 'wrong-panel' else 'panel1',
                'project_id': 'other-project' if bug == 'wrong-panel-project' else 'test-id',
                'type': 27 if bug == 'wrong-panel-type' else 26,
                'tab_id': 'panel-tab',
                'readiness': {'project_tree_ready': True, 'project_state': 'ready',
                              'document_state': 'ready' if panel_ready else 'loading'},
            }
        path, args = p['path'], p.get('args', [])
        if path == 'dmt_Project.getCurrentProjectInfo': return deepcopy(state)
        if path == 'sys_Environment.getEditorCurrentVersion':
            if bug == 'panel-added-before-board-rename':
                state['data'].append({'itemType': 'Panel', 'uuid': 'new-panel', 'name': 'Other Panel'})
            return host_version
        if path == 'dmt_Board.getAllBoardsInfo':
            return [dict(deepcopy(board), uuid='board' + board['schematic']['uuid'][3:])
                    for board in state['data'] if board['itemType'] == 'Board']
        writes.append((path, args))
        if path == 'dmt_Board.createBoard':
            state['data'].append(make_board(2))
            if bug == 'creation-collateral': state['data'][1]['name'] = 'Unexpected'
            return 'unknown' if bug == 'unknown-token' else 'Board2' if bug == 'name-contract' else 'board2'
        if path == 'dmt_Board.modifyBoardName':
            assert args[0] == 'Board2', 'A returned UUID must never reach the name-based rename API'
            if bug == 'rename-collateral':
                state['data'][1 if with_panel else 0]['name'] = args[1]
            else:
                target = next(board for board in state['data'] if board['itemType'] == 'Board' and board['name'] == args[0])
                target['name'] = args[1]
                target['schematic']['parentBoardName'] = args[1]
                target['pcb']['parentBoardName'] = args[1]
            return True
        if path == 'dmt_Panel.modifyPanelName':
            assert args[0] == 'panel1'
            if not panel_ready:
                return True  # The host can acknowledge the call with the editor still closed.
            assert p['document_id'] == 'panel1' and p['project_id'] == 'test-id'
            pending_panel_name = args[1]
            if bug == 'recovery-collateral': state['data'][0]['name'] = 'Oops'
            return True
        if path == 'dmt_Project.waitForReady':
            assert args == ['test-id', 12000]
            if bug == 'project-not-ready':
                return False
            if pending_panel_name is not None:
                state['data'][1]['name'] = pending_panel_name
            return True
        raise AssertionError(path)
    flow = LabWorkflows()
    flow.store = Store(tmp_path)
    flow.service = SimpleNamespace(settings=SimpleNamespace(directory=tmp_path), call=AsyncMock(side_effect=call))
    return flow, state, writes


P = {'session': 's', 'project_id': 'test-id', 'name': 'exiaor-eda-mcp_Test_safe'}
OPEN_PANEL = ('documents.activate', {'project_id': 'test-id', 'document_id': 'panel1'})
RESTORE_PANEL = ('dmt_Panel.modifyPanelName', ['panel1', 'Panel1'])
WAIT_FOR_TREE = ('dmt_Project.waitForReady', ['test-id', 12000])


@pytest.mark.parametrize('contract', [None, 'name-contract'])
async def test_create_resolves_uuid_or_name_against_inventory_before_rename(tmp_path, contract):
    flow, state, writes = lab_harness(tmp_path, contract, with_panel=False)
    try:
        old = deepcopy(state['data'])
        result = await flow.lab_fixture_create(P)
        assert result['state'] == 'created', result
        assert result['board_id'] == 'board2'
        assert result['schematic_page_id'] == 'page2' and result['pcb_id'] == 'pcb2'
        assert writes == [('dmt_Board.createBoard', []), ('dmt_Board.modifyBoardName', ['Board2', 'exiaor-eda-mcp_Test_safe'])]
        assert state['data'][:1] == old
    finally: flow.store.db.close()


@pytest.mark.parametrize('bug', ['unknown-token', 'creation-collateral', 'rename-collateral', 'panel-added-before-board-rename'])
async def test_ambiguous_creation_and_collateral_metadata_fail_without_further_writes(tmp_path, bug):
    flow, state, writes = lab_harness(tmp_path, bug, with_panel=(bug in {'unknown-token', 'creation-collateral'}))
    try:
        result = await flow.lab_fixture_create(P)
        assert result['state'] == 'partial' and result['after_metadata_id']
        assert len(writes) == (2 if bug == 'rename-collateral' else 1)
        assert not any('delete' in path or 'createSchematic' in path for path, args in writes)
    finally: flow.store.db.close()


def failed_fixture(flow, state):
    metadata_id = flow.store.save('lab-project-before', deepcopy(state))
    state['data'].append(make_board(2))
    state['data'][1]['name'] = P['name']
    return flow.store.save('lab-fixture', {'state': 'partial', 'project_id': 'test-id',
        'before_metadata_id': metadata_id, 'created': [{'type': 'board', 'name': P['name']}]})


async def test_recovery_restores_only_proven_panel_name_and_is_idempotent(tmp_path):
    flow, state, writes = lab_harness(tmp_path)
    try:
        artifact_id = failed_fixture(flow, state)
        expected = deepcopy(state)
        expected['data'][1]['name'] = 'Panel1'
        result = await flow.lab_fixture_recover({**P, 'artifact_id': artifact_id})
        assert result['state'] == 'recovered'
        assert writes == [OPEN_PANEL, RESTORE_PANEL, WAIT_FOR_TREE]
        assert state == expected == flow.store.get(result['after_metadata_id'])
        assert (await flow.lab_fixture_recover({**P, 'artifact_id': artifact_id}))['state'] == 'no_change'
        assert writes == [OPEN_PANEL, RESTORE_PANEL, WAIT_FOR_TREE]
    finally: flow.store.db.close()


@pytest.mark.parametrize('defect', ['wrong-project', 'unproven-name', 'original-deleted', 'second-change', 'panel-property'])
async def test_recovery_rejects_unproven_or_broad_differences_before_writing(tmp_path, defect):
    flow, state, writes = lab_harness(tmp_path)
    try:
        artifact_id = failed_fixture(flow, state)
        p = {**P, 'artifact_id': artifact_id}
        if defect == 'wrong-project': p['project_id'] = 'production'
        if defect == 'unproven-name': state['data'][1]['name'] = 'exiaor-eda-mcp_Test_someone_else'
        if defect == 'original-deleted': state['data'].pop(0)
        if defect == 'second-change': state['data'][0]['name'] = 'Changed'
        if defect == 'panel-property': state['data'][1]['extra'] = 1
        with pytest.raises(ValueError): await flow.lab_fixture_recover(p)
        assert not writes
    finally: flow.store.db.close()


async def test_recovery_checks_all_non_target_metadata_and_never_replays_failed_write(tmp_path):
    flow, state, writes = lab_harness(tmp_path, 'recovery-collateral')
    try:
        artifact_id = failed_fixture(flow, state)
        result = await flow.lab_fixture_recover({**P, 'artifact_id': artifact_id})
        assert result['state'] == 'verification_failed'
        assert writes == [OPEN_PANEL, RESTORE_PANEL, WAIT_FOR_TREE]
    finally: flow.store.db.close()


@pytest.mark.parametrize(('host_version', 'with_panel'), [
    ('3.2.149.88089769', False), ('4.1.126.e878aa07', False), ('4.1.126.e878aa07', True), ('4.0.0', True),
])
async def test_unsafe_fixture_rename_retains_native_name_and_logical_label(tmp_path, host_version, with_panel):
    flow, state, writes = lab_harness(tmp_path, 'rename-collateral', host_version=host_version, with_panel=with_panel)
    try:
        original = deepcopy(state['data'])
        result = await flow.lab_fixture_create(P)
        assert result['state'] == 'created', result
        assert result['board_name'] == 'Board2' and result['requested_name'] == P['name']
        assert result['native_rename_supported'] is False
        assert result['board_id'] == 'board2' and result['pcb_id'] == 'pcb2'
        assert state['data'] == [*original, make_board(2)]
        assert writes == [('dmt_Board.createBoard', [])]
        with pytest.raises(ValueError, match='already created'):
            await flow.lab_fixture_create(P)
        assert writes == [('dmt_Board.createBoard', [])]
    finally:
        flow.store.db.close()


@pytest.mark.parametrize('defect', [
    'panel-open-failed', 'panel-not-ready', 'wrong-panel', 'wrong-panel-project',
    'wrong-panel-type', 'metadata-changed-on-open',
])
async def test_recovery_stops_before_write_when_activation_or_metadata_is_unverified(tmp_path, defect):
    flow, state, writes = lab_harness(tmp_path, defect, host_version='4.1.126.e878aa07')
    try:
        artifact_id = failed_fixture(flow, state)
        result = await flow.lab_fixture_recover({**P, 'artifact_id': artifact_id})
        assert result['state'] == 'verification_failed'
        assert writes == [OPEN_PANEL]
        assert state['data'][1]['name'] == P['name']
        assert flow.store.get(result['before_metadata_id'])['data'][0] == make_board(1)
    finally:
        flow.store.db.close()


async def test_recovery_does_not_replay_rename_when_project_tree_does_not_settle(tmp_path):
    flow, state, writes = lab_harness(tmp_path, 'project-not-ready')
    try:
        artifact_id = failed_fixture(flow, state)
        result = await flow.lab_fixture_recover({**P, 'artifact_id': artifact_id})
        assert result['state'] == 'verification_failed'
        assert result['host_accepted'] is True
        assert state['data'][1]['name'] == P['name']
        assert writes == [OPEN_PANEL, RESTORE_PANEL, WAIT_FOR_TREE]
    finally:
        flow.store.db.close()


async def test_legacy_actual_failed_fixture_can_restore_only_reviewed_name(tmp_path):
    flow,state,writes=lab_harness(tmp_path)
    try:
        before=flow.store.save('lab-project-before',deepcopy(state));state['data'].append(make_board(2));state['data'][1]['name']=P['name']
        artifact=flow.store.save('lab-fixture',{'state':'partial','project_id':'test-id','before_metadata_id':before,'created':[{'type':'board','name':'Board2'}]})
        params={**P,'artifact_id':artifact,'expected_fixture_name':P['name']}
        with pytest.raises(ValueError,match='acknowledgement'):await flow.lab_fixture_recover(params)
        assert not writes
        result=await flow.lab_fixture_recover({**params,'acknowledge_name_recovery':True})
        assert result['state']=='recovered' and state['data'][1]['name']=='Panel1'
        assert writes == [OPEN_PANEL, RESTORE_PANEL, WAIT_FOR_TREE]
    finally:flow.store.db.close()
