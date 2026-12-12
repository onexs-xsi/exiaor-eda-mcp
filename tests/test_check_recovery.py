import base64
import json
import time
from copy import deepcopy

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp.check_recovery import reconcile, recovery_call_allowed, schedule


def make_service(tmp_path):
    service = Service(Settings(tmp_path, 18768, 'test-token'))
    block = {'request_id': 'timed-out-check', 'path': 'sch_Drc.check', 'session': 'old',
             'instance_id': 'host', 'project_id': 'project', 'document_id': 'sheet'}
    service.store.host_block(block['request_id'], block)
    service.unsettled_writes['old'] = block
    service.extensions['old'] = {'instance_id': 'host', 'last_seen': time.time()-600,
                                'document': {'id': 'sheet', 'project_id': 'project'}, 'version': '0.1.125'}
    service.extensions['new'] = {'instance_id': 'host', 'last_seen': time.time(),
                                'document': {'id': 'sheet', 'project_id': 'project'}, 'version': '0.1.125'}
    calls = []
    async def host(session, action, parameters, **kwargs):
        assert recovery_call_allowed(service, session, action, parameters, kwargs['recovery_request_id'])
        calls.append((action, parameters))
        if action == 'documents.list':
            return {'tabs': [{'tab_id': 'sheet@project', 'split_screen_id': 'split', 'type': 1,
                             'project_id': 'project', 'document_id': 'sheet', 'unsaved': None}],
                    'warnings': [], 'current': {'tab_id': 'sheet@project', 'type': 1, 'id': 'sheet', 'project_id': 'project'}}
        if action == 'ui.recover_progress':
            return {'state': 'cleared', 'content_write': False}
        path = parameters['path']
        if path == 'dmt_SelectControl.getCurrentDocumentInfo':
            return {'uuid': 'sheet', 'parentProjectUuid': 'project'}
        if path == 'sys_FileManager.getDocumentSource':
            return '{"type":"DOCHEAD"}||{"uuid":"sheet","docType":"SCH_PAGE"}\n{"type":"COMPONENT","id":"c1"}||{"designator":"R1"}\n{"type":"TEXT","id":"t"}||{"text":"retained"}'
        schematic = {'uuid': 'sch', 'parentProjectUuid': 'project',
                     'page': [{'uuid': 'sheet', 'parentSchematicUuid': 'sch'}]}
        if path in ('dmt_Schematic.getCurrentSchematicInfo', 'dmt_Schematic.getSchematicInfo'):
            return deepcopy(schematic)
        if path == 'dmt_Board.getAllBoardsInfo': return [{'schematic': deepcopy(schematic)}]
        if path == 'dmt_Schematic.getAllSchematicsInfo': return [deepcopy(schematic)]
        if path == 'dmt_EditorControl.getTabsBySplitScreenId':
            assert parameters['result_projection'] == 'editor-tab-identity-v1'
            return {'projection':'editor-tab-identity-v1','tabs':[{'tabId': 'sheet@project', 'data': {'doctype': 1, 'pid': 'project',
                     'data-schematic-uuid': 'sch', 'data-model-sheet-uuid': 'sheet'}}]}
        if path == 'sch_PrimitiveComponent.getAllPrimitiveId':
            return ['c1']
        if path in ('sch_PrimitiveComponent.getAll', 'sch_PrimitiveComponent.get'):
            return [{'PrimitiveId': 'c1', 'UniqueId': 'uid1', 'Designator': 'R1', 'ComponentType': 'part'}]
        if path == 'sch_ManufactureData.getNetlistFile':
            content = json.dumps({'version': '2.0.0', 'projectId': 'project', 'components': {
                'uid1': {'props': {'Unique ID': 'uid1', 'Designator': 'R1'}, 'pinInfoMap': {
                    '1': {'number': '1', 'name': 'A', 'net': 'NET', 'pinClass': '', 'pinDifferentialPairClass': '', 'props': {}}}}}}).encode()
            return {'kind': 'file', 'name': 'recovery.enet', 'size': len(content), 'base64': base64.b64encode(content).decode()}
        raise AssertionError(path)
    service._call_host = host
    return service, block, calls


@pytest.mark.asyncio
async def test_recovery_of_connected_replaced_host_has_native_proof_and_no_replay(tmp_path):
    service, block, calls = make_service(tmp_path)
    try:
        result = await reconcile(service, {'request_id': block['request_id'], 'session': 'new'})
        assert result['state'] == 'reconciled' and result['old_check_result'] == 'unknown'
        assert not service.store.host_blocks() and not service.unsettled_writes
        assert [c[1].get('path') for c in calls].count('sch_ManufactureData.getNetlistFile') == 2
        assert all(c[1].get('path') != 'sch_Drc.check' for c in calls)
        saved = json.loads(service.store.db.execute('SELECT value FROM host_blocks').fetchone()[0])
        assert saved['resolution']['method'] == 'native-check-reconciled'
        assert saved['resolution']['request_replayed'] is False
        assert list(tmp_path.glob('backups/*.native')), 'Recovery must back up native Save All scope before generation'
        assert result['evidence_id']
        assert not service.active_operations
    finally:
        service.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['mutation', 'active', 'pending', 'wrong_document', 'different_host', 'stale',
                                 'native_busy', 'native_wrong_project', 'source_changed', 'netlist_changed', 'disconnected_other_host'])
async def test_unsafe_recovery_keeps_original_barrier(tmp_path, case):
    service, block, calls = make_service(tmp_path)
    p = {'request_id': block['request_id'], 'session': 'new'}
    if case == 'mutation':
        block['path'] = 'sch_PrimitiveComponent.modify'
        service.store.host_block(block['request_id'], block)
    elif case == 'active': service.active_operations['old'] = 1
    elif case == 'pending': service.pending['other'] = ('old', None)
    elif case == 'wrong_document': p['document_id'] = 'other'
    elif case == 'different_host': service.extensions['new']['instance_id'] = 'other'
    elif case == 'disconnected_other_host':
        service.extensions.pop('old')
        service.extensions['new']['instance_id'] = 'other'
    elif case == 'stale': service.extensions['new']['last_seen'] -= 600
    else:
        original = service._call_host
        count = 0
        async def changed(session, action, parameters, **kwargs):
            nonlocal count
            value = await original(session, action, parameters, **kwargs)
            if case == 'native_busy' and action == 'ui.recover_progress': value['state'] = 'busy'
            elif case == 'native_wrong_project' and parameters.get('path') == 'dmt_SelectControl.getCurrentDocumentInfo':
                value['parentProjectUuid'] = 'other'
            elif case == 'source_changed' and parameters.get('path') == 'sys_FileManager.getDocumentSource':
                count += 1
                if count > 1: value = value.replace('retained', 'user-edit')
            elif case == 'netlist_changed' and parameters.get('path') == 'sch_ManufactureData.getNetlistFile':
                count += 1
                if count > 1:
                    data = json.loads(base64.b64decode(value['base64']))
                    data['components']['uid1']['pinInfoMap']['1']['net'] = 'OTHER'
                    content = json.dumps(data).encode()
                    value.update(base64=base64.b64encode(content).decode(), size=len(content))
            return value
        service._call_host = changed
    try:
        with pytest.raises(ValueError):
            await reconcile(service, p)
        assert service.store.host_blocks()[0]['request_id'] == block['request_id']
        assert service.unsettled_writes['old']['request_id'] == block['request_id']
    finally:
        service.store.db.close()


def test_recovery_read_exception_cannot_be_used_for_writes_or_other_scope(tmp_path):
    service, block, _ = make_service(tmp_path)
    p = {'project_id': 'project', 'document_id': 'sheet', 'path': 'sys_FileManager.getDocumentSource', 'args': []}
    try:
        assert recovery_call_allowed(service, 'new', 'api.call', p, block['request_id'])
        for patch in ({'path': 'sys_FileManager.setDocumentSource'}, {'args': ['injection']}, {'project_id': 'other'}, {'document_id': 'other'}):
            assert not recovery_call_allowed(service, 'new', 'api.call', {**p, **patch}, block['request_id'])
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_automatic_heartbeat_recovery_is_single_and_preserves_other_mutations(tmp_path):
    service, block, _ = make_service(tmp_path)
    service.store.host_block('mutation', {**block, 'request_id': 'mutation', 'path': 'sch_PrimitiveWire.create'})
    try:
        schedule(service)
        schedule(service)
        assert len(service.recovery_tasks) == 1
        await next(iter(service.recovery_tasks.values()))
        assert [b['request_id'] for b in service.store.host_blocks()] == ['mutation']
        assert not service.recovery_tasks
    finally:
        service.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('defect', ['multiple_pages', 'foreign_dirty', 'missing_uid', 'hierarchy'])
async def test_recovery_refuses_unproved_netlist_before_generator_and_never_activates(tmp_path, defect):
    service, block, calls = make_service(tmp_path)
    original = service._call_host
    async def changed(session, action, parameters, **kwargs):
        value = await original(session, action, parameters, **kwargs)
        path = parameters.get('path')
        if defect == 'multiple_pages' and path == 'dmt_Schematic.getCurrentSchematicInfo':
            value['page'].append({'uuid': 'second', 'parentSchematicUuid': 'sch'})
        if defect == 'foreign_dirty' and action == 'documents.list':
            value['tabs'].append({'tab_id': 'other@project', 'split_screen_id': 'split', 'type': 1,
                'project_id': 'project', 'document_id': 'other', 'unsaved': True})
        if defect == 'foreign_dirty' and path == 'dmt_EditorControl.getTabsBySplitScreenId':
            value['tabs'].append({'tabId': 'other@project', 'isUnSaved': True, 'data': {'doctype': 1, 'pid': 'project',
                'data-schematic-uuid': 'other', 'data-model-sheet-uuid': 'other'}})
        if defect == 'missing_uid' and path in ('sch_PrimitiveComponent.getAll', 'sch_PrimitiveComponent.get'): value[0]['UniqueId'] = ''
        if defect == 'hierarchy' and path in ('sch_PrimitiveComponent.getAll', 'sch_PrimitiveComponent.get'): value[0]['ComponentType'] = 'block_symbol'
        return value
    service._call_host = changed
    async def no_activation(*args, **kwargs): raise AssertionError('Recovery must never activate or open a page')
    service.activate_target = no_activation
    try:
        with pytest.raises(ValueError):
            await reconcile(service, {'request_id': block['request_id'], 'session': 'new'})
        assert not any(p.get('path') == 'sch_ManufactureData.getNetlistFile' for _, p in calls)
        assert service.store.host_blocks()[0]['request_id'] == block['request_id']
    finally:
        service.store.db.close()


def test_recovery_netlist_exception_requires_active_proof_grant(tmp_path):
    service, block, _ = make_service(tmp_path)
    try:
        assert not recovery_call_allowed(service, 'new', 'api.call', {'project_id': 'project',
            'document_id': 'sheet', 'path': 'sch_ManufactureData.getNetlistFile', 'args': []}, block['request_id'])
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_unknown_netlist_effect_blocks_check_recovery_without_replaying_or_resolving(tmp_path):
    service, block, calls = make_service(tmp_path)
    service.store.host_block('unknown-netlist', {**block, 'request_id': 'unknown-netlist',
        'path': 'sch_ManufactureData.getNetlistFile', 'write_uncertain': True})
    try:
        with pytest.raises(ValueError, match='netlist side effect remains unknown'):
            await reconcile(service, {'request_id': block['request_id'], 'session': 'new'})
        assert not calls
        assert {b['request_id'] for b in service.store.host_blocks()} == {block['request_id'], 'unknown-netlist'}
    finally:
        service.store.db.close()
