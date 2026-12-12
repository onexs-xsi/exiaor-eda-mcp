import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service

CLOSE_OWNER = {'id': 'close-owner', 'name': 'Close owner'}


async def confirmed_close(service):
    await service.coordinator.claim('s', 'project', 'sheet-a', CLOSE_OWNER)
    return {'session': 's', 'project_id': 'project', 'document_id': 'sheet-a',
            'exclusive_editor_control': True, '_client': CLOSE_OWNER}


@pytest.mark.asyncio
async def test_raw_cross_document_management_cannot_bypass_claim(tmp_path):
    service = Service(Settings(tmp_path, 0, 'test'))
    service.call = AsyncMock()
    service.extensions['s'] = {'document': {'id': 'sheet-a', 'project_id': 'project'}}
    try:
        await service.coordinator.claim('s', 'project', 'sheet-b', {'id': 'a', 'name': 'A'})
        for path, args in [('dmt_Schematic.modifySchematicPageName', ['sheet-b', 'renamed']),
                           ('dmt_Project.deleteProject', ['project-b']),
                           ('dmt_EditorControl.openDocument', ['sheet-b']),
                           ('dmt_EditorControl.closeDocument', ['sheet-b']),
                           ('sys_FileManager.importProjectByProjectFile', ['file'])]:
            with pytest.raises(ValueError, match='document-scoped'):
                await service.dispatch('api.call', {'session': 's', 'document_id': 'sheet-a',
                    '_client': {'id': 'b', 'name': 'B'}, 'path': path, 'args': args, 'allow_write': True})
        service.call.assert_not_awaited()
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_dedicated_close_checks_fresh_inventory_before_routing_exact_open_tab(tmp_path, monkeypatch):
    from exiaor_eda_mcp import pcb_document_persistence
    service = Service(Settings(tmp_path, 0, 'test'))
    calls=[]
    async def host_call(session,action,p):
        calls.append((session,action,p))
        if action=='documents.list':
            return {'tabs':[{'tab_id':'sheet-a@project','document_id':'sheet-a','project_id':'project','type':3,'split_screen_id':'main'}],
                    'warnings':[],'current':{'id':'sheet-a','project_id':'project','type':3,'tab_id':'sheet-a@project'}}
        if action=='api.call':
            assert p['path']=='dmt_SelectControl.getCurrentDocumentInfo'
            return {'uuid':'sheet-a','parentProjectUuid':'project','documentType':3,'tabId':'sheet-a@project'}
        raise AssertionError(action)
    async def backend_close(selected_service, p):
        assert selected_service is service
        calls.append(('s','backend.pcb_save_close',p))
        return {'state':'closed_reopen_unverified','saved':True,'closed':True}
    monkeypatch.setattr(pcb_document_persistence,'close_pcb',backend_close)
    service.call = AsyncMock(side_effect=host_call)
    service.extensions['s'] = {'version': '0.1.123', 'document': {'id': 'sheet-a', 'project_id': 'project','type':3,'tab_id':'sheet-a@project'}}
    service.workspaces['s'] = {'projects': []}
    try:
        result = await service.dispatch('documents.close', {**await confirmed_close(service), 'save_before_close': True})
        assert result['state'] == 'closed_reopen_unverified' and result['saved'] and result['closed']
        assert calls==[('s','documents.list',{'project_id':'project','include_projects':False}),
                      ('s','api.call',{'project_id':'project','document_id':'','path':'dmt_SelectControl.getCurrentDocumentInfo','args':[]}),
                      ('s', 'backend.pcb_save_close', {
            'session':'s','project_id': 'project', 'document_id': 'sheet-a', 'save_before_close': True,
            'exclusive_editor_control': True, '_client': CLOSE_OWNER,
            '_close_tab_id':'sheet-a@project'})]
        assert 's' not in service.workspaces
        assert service.extensions['s']['document'] is None
        assert service.extensions['s']['force_activation'] is True
        service.extensions['s']['version'] = '0.1.74'
        service.call.reset_mock()
        with pytest.raises(ValueError, match='0.1.75'):
            await service.dispatch('documents.close', {'session': 's', 'project_id': 'project', 'document_id': 'sheet-a', '_client': CLOSE_OWNER})
        service.call.assert_not_awaited()
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_project_disappearing_after_preflight_cannot_be_implicitly_reopened(tmp_path):
    service=Service(Settings(tmp_path,0,'test'))
    service.extensions['s']={'version':'0.1.123','document':{'id':'previous','project_id':'project','type':3}}
    events=[]
    async def host_call(session,action,p):
        events.append(action)
        if action=='documents.list':
            return {'tabs':[{'tab_id':'sheet-a@project','document_id':'sheet-a','project_id':'project','type':3,'split_screen_id':'main'}],
                    'warnings':[],'current':None}
        if action=='documents.activate':
            # The current extension's cold-start branch may openProject even
            # with tab_id. Closing must not enter that navigation path.
            events.append('native.openProject')
            return {'id':'sheet-a','project_id':'project','type':3,'tab_id':'sheet-a@project'}
        if action=='api.call':
            if p['path']=='dmt_SelectControl.getCurrentDocumentInfo':return None
            assert p['path']=='dmt_EditorControl.activateDocument' and p['args']==['sheet-a@project']
            return False
        if action=='documents.close':return {'state':'closed'}
        raise AssertionError(action)
    service.call=host_call
    try:
        with pytest.raises(ValueError,match='opened'):
            await service.dispatch('documents.close',await confirmed_close(service))
        assert events==['documents.list','api.call','api.call']
    finally:
        service.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('cached_id',['previous','sheet-a'])
async def test_exact_tab_activation_uses_native_identity_and_does_not_repeat_activation(tmp_path,cached_id):
    service=Service(Settings(tmp_path,0,'test'))
    service.extensions['s']={'version':'0.1.123','document':{'id':cached_id,'project_id':'project','type':3,'tab_id':cached_id+'@project'}}
    paths=[];reads=[]
    async def host_call(session,action,p):
        assert action=='api.call'
        paths.append(p['path'])
        if p['path']=='dmt_EditorControl.activateDocument':
            assert p['project_id']=='project' and p['document_id']=='' and p['args']==['sheet-a@project']
            return True
        assert p['path']=='dmt_SelectControl.getCurrentDocumentInfo'
        reads.append(True)
        doc='previous' if len(reads)<3 else 'sheet-a'
        return {'uuid':doc,'tabId':doc+'@project','documentType':3,'parentProjectUuid':'project'}
    service.call=host_call
    try:
        result=await service.activate_target('s','project','sheet-a',tab_id='sheet-a@project')
        assert result=={'id':'sheet-a','project_id':'project','type':3,'tab_id':'sheet-a@project'}
        assert paths==['dmt_SelectControl.getCurrentDocumentInfo','dmt_EditorControl.activateDocument',
                       'dmt_SelectControl.getCurrentDocumentInfo','dmt_SelectControl.getCurrentDocumentInfo']
        assert service.extensions['s']['document']==result
    finally:
        service.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('inventory',[
    {'tabs':[]},
    {'tabs':[{'tab_id':'sheet-a@project','document_id':'sheet-a','project_id':'project','type':1}]*2},
    {'tabs':[{'tab_id':None,'document_id':'sheet-a','project_id':'project','type':1}]},
    {'tabs':[{'tab_id':'sheet-a@other','document_id':'sheet-a','project_id':'other','type':1}]},
    {'tabs':[{'tab_id':'sheet-a@project','document_id':'sheet-a','project_id':'project','type':2}]},
    {'projects':[]},
])
async def test_close_rejects_missing_or_ambiguous_live_tab_before_any_activation(tmp_path,inventory):
    service=Service(Settings(tmp_path,0,'test'))
    service.extensions['s']={'version':'0.1.123','document':{'id':'previous','project_id':'project','type':3}}
    # A stale workspace cache advertises the target, but only a fresh native
    # inventory may authorize this close. Native activation would reopen it.
    service.workspaces['s']={'tabs':[{'tab_id':'sheet-a@project','document_id':'sheet-a','project_id':'project','type':3}]}
    events=[]
    async def host_call(session,action,p):
        events.append(action)
        if action=='documents.list':return inventory
        if action=='documents.activate':return {'id':'sheet-a','project_id':'project','type':3}
        if action=='documents.close':return {'state':'closed'}
        raise AssertionError(action)
    service.call=host_call
    try:
        with pytest.raises(ValueError,match='opened|inventory'):
            await service.dispatch('documents.close',await confirmed_close(service))
        assert events==['documents.list']
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_unknown_projects_must_resolve_one_exact_request_and_clear_stale_memory(tmp_path):
    service = Service(Settings(tmp_path, 0, 'test'))
    try:
        for i in range(2):
            block = {'request_id': f'r{i}', 'project_id': None, 'document_id': f'd{i}', 'session': f's{i}'}
            service.store.host_block(block['request_id'], block)
            service.unsettled_writes[block['session']] = block
        with pytest.raises(ValueError, match='request_id'):
            await service.dispatch('coordination.resolve', {'project_id': None, 'acknowledge': True})
        assert len(service.store.host_blocks()) == 2
        await service.dispatch('coordination.resolve', {'request_id': 'r0', 'acknowledge': True})
        assert [b['request_id'] for b in service.store.host_blocks()] == ['r1']
        assert 's0' not in service.unsettled_writes and 's1' in service.unsettled_writes
        await service.dispatch('coordination.resolve', {'request_id': 'r1', 'acknowledge': True})
        assert (await service.dispatch('stop', {}))['stopping']
    finally:
        service.store.db.close()


@pytest.mark.asyncio
async def test_disconnected_write_keeps_durable_block_without_orphan_memory(tmp_path):
    service = Service(Settings(tmp_path, 0, 'test'))
    started = asyncio.Event()
    async def send(raw):
        started.set()
    service.extensions['s'] = {'socket': SimpleNamespace(send=send), 'document': {'id': 'd', 'project_id': 'p'}}
    try:
        task = asyncio.create_task(service.call('s', 'api.call', {'path': 'sch_PrimitiveComponent.delete', 'document_id': 'd', 'args': [['a']]}))
        await started.wait()
        service.extensions.pop('s')
        next(iter(service.pending.values()))[1].set_exception(ConnectionError('disconnected'))
        with pytest.raises(TimeoutError):
            await task
        assert 's' not in service.unsettled_writes
        block = service.store.host_blocks()[0]
        await service.dispatch('coordination.resolve', {'request_id': block['request_id'], 'acknowledge': True})
        assert (await service.dispatch('stop', {}))['stopping']
    finally:
        service.store.db.close()
