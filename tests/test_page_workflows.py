from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from exiaor_eda_mcp.page_workflows import selected_schematic, verify_added_page, create_page


def inventory():
    return [{'name': 'target', 'schematic': {'uuid': 's', 'parentProjectUuid': 'p', 'page': [{'uuid': 'a', 'name': 'P1'}]}, 'pcb': {'uuid': 'pcb'}},
            {'name': 'other', 'schematic': {'uuid': 'other-s', 'parentProjectUuid': 'p', 'page': [{'uuid': 'b', 'name': 'Keep'}]}}]


def test_page_scope_and_collateral_metadata():
    before = inventory()
    assert selected_schematic(before, 'p', 's', 'a')['uuid'] == 's'
    for project, schematic, reference in [('wrong', 's', 'a'), ('p', 's', 'b'), ('p', 'missing', 'a')]:
        with pytest.raises(ValueError): selected_schematic(before, project, schematic, reference)
    after = deepcopy(before); after[0]['schematic']['page'].append({'uuid': 'new', 'name': 'P2'})
    assert verify_added_page(before, after, 's', 'new')['name'] == 'P2'
    after[1]['schematic']['page'][0]['name'] = 'Unwanted'
    with pytest.raises(ValueError): verify_added_page(before, after, 's', 'new')


@pytest.mark.asyncio
async def test_duplicate_page_refuses_before_backup_or_write():
    w = SimpleNamespace(check_target=AsyncMock(), api=AsyncMock(return_value=inventory()), backup=AsyncMock())
    with pytest.raises(ValueError, match='already exists'):
        await create_page(w, {'name': 'P1', 'project_id': 'p', 'schematic_id': 's', 'document_id': 'a'})
    w.backup.assert_not_awaited()
    assert w.api.await_args.args[1] == 'dmt_Board.getAllBoardsInfo'


@pytest.mark.asyncio
async def test_uncertain_create_is_never_retried():
    calls=[]
    async def api(p,path,args=None):
        calls.append(path)
        if path.endswith('createSchematicPage'): raise TimeoutError('uncertain')
        return inventory()
    w = SimpleNamespace(check_target=AsyncMock(), api=api, backup=AsyncMock(return_value={'backup_id':'backup'}),store=SimpleNamespace(save=lambda *args:'stored'))
    async def management(session,action,parameters):
        if parameters['path']=='dmt_Project.getCurrentProjectInfo':return {'uuid':'p'}
        if parameters['path']=='dmt_Schematic.getSchematicInfo':return inventory()[0]['schematic']
        return await api(None,parameters['path'],parameters['args'])
    w.service=SimpleNamespace(call=management)
    r=await create_page(w,{'session':'host','name':'P2','project_id':'p','schematic_id':'s','document_id':'a'})
    assert r['state']=='partial' and 'uncertain' in r['error']
    assert calls.count('dmt_Schematic.createSchematicPage')==1


@pytest.mark.asyncio
async def test_page_creation_may_change_active_page_but_not_project():
    before=inventory();after=deepcopy(before);after[0]['schematic']['page'].append({'uuid':'new','name':'P2'})
    created=False
    async def api(p,path,args=None):return before
    async def management(session,action,parameters):
        nonlocal created
        assert parameters['document_id']==''
        if parameters['path']=='dmt_Project.getCurrentProjectInfo':return {'uuid':'p'}
        if parameters['path']=='dmt_Schematic.getSchematicInfo':return after[0]['schematic'] if created else before[0]['schematic']
        if parameters['path']=='dmt_Schematic.createSchematicPage':created=True;return 'new'
        if parameters['path']=='dmt_Board.getAllBoardsInfo':return after if created else before
        raise AssertionError(parameters)
    w=SimpleNamespace(check_target=AsyncMock(),api=api,backup=AsyncMock(return_value={'backup_id':'backup'}),store=SimpleNamespace(save=lambda *args:'stored'),service=SimpleNamespace(call=management))
    r=await create_page(w,{'session':'host','name':'P2','project_id':'p','schematic_id':'s','document_id':'a'})
    assert r['state']=='created' and r['created_document_id']=='new'


@pytest.mark.asyncio
async def test_page_display_name_can_differ_from_lowercase_internal_name():
    before=inventory();after=deepcopy(before)
    after[0]['schematic']['page'].append({'uuid':'new','name':'p2'})
    created=False;writes=[]
    async def management(session,action,parameters):
        nonlocal created
        path=parameters['path']
        if path=='dmt_Project.getCurrentProjectInfo':return {'uuid':'p'}
        if path=='dmt_Board.getAllBoardsInfo':return after if created else before
        if path=='dmt_Schematic.getSchematicInfo':
            info=deepcopy((after if created else before)[0]['schematic'])
            if created:info['page'][-1]['titleBlockData']={'@Page Name':{'value':'P2'}}
            return info
        if path=='dmt_Schematic.createSchematicPage':created=True;writes.append(path);return 'new'
        raise AssertionError('Unexpected rename or write: '+path)
    w=SimpleNamespace(check_target=AsyncMock(),api=AsyncMock(return_value=before),backup=AsyncMock(return_value={'backup_id':'backup'}),store=SimpleNamespace(save=lambda *args:'stored'),service=SimpleNamespace(call=management))
    result=await create_page(w,{'session':'s','name':'P2','project_id':'p','schematic_id':'s','document_id':'a'})
    assert result['state']=='created' and result['internal_name']=='p2' and result['display_name']=='P2'
    assert writes==['dmt_Schematic.createSchematicPage']


@pytest.mark.asyncio
async def test_page_creation_invalidates_the_previous_active_document_cache():
    before=inventory();after=deepcopy(before);after[0]['schematic']['page'].append({'uuid':'new','name':'P2'})
    created=False
    async def management(session,action,parameters):
        nonlocal created
        path=parameters['path']
        if path=='dmt_Project.getCurrentProjectInfo':return {'uuid':'p'}
        if path=='dmt_Schematic.createSchematicPage':created=True;return 'new'
        if path=='dmt_Board.getAllBoardsInfo':return after if created else before
        if path=='dmt_Schematic.getSchematicInfo':return (after if created else before)[0]['schematic']
        if path=='dmt_SelectControl.getCurrentDocumentInfo':return {'uuid':'new','tabId':'new@p','documentType':1,'parentProjectUuid':'p'}
        raise AssertionError(path)
    peer={'document':{'id':'a','project_id':'p'}}
    w=SimpleNamespace(check_target=AsyncMock(),api=AsyncMock(return_value=before),backup=AsyncMock(return_value={'backup_id':'backup'}),store=SimpleNamespace(save=lambda *args:'stored'),service=SimpleNamespace(call=management,extensions={'s':peer}))
    result=await create_page(w,{'session':'s','name':'P2','project_id':'p','schematic_id':'s','document_id':'a'})
    assert result['state']=='created' and peer['document']['id']=='new' and peer['force_activation']


@pytest.mark.asyncio
async def test_cached_reference_page_is_explicitly_activated_after_page_creation(tmp_path):
    from exiaor_eda_mcp.service import Service
    from exiaor_eda_mcp.config import Settings
    service=Service(Settings(tmp_path,0,'test'))
    service.extensions['s']={'document':{'id':'a','project_id':'p'},'version':'0.1.19','force_activation':True}
    service.call=AsyncMock(return_value={'current':{'id':'a','project_id':'p','tab_id':'a@p'}})
    try:
        await service.activate_target('s','p','a')
        service.call.assert_awaited_once()
        assert not service.extensions['s'].get('force_activation')
    finally:service.store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('incident,exclusive,expected', [
    ('sheet', True, 'created'), ('sheet', False, 'partial'), ('timeout', True, 'partial'),
    ('drift', True, 'partial'), ('two', True, 'partial'), ('wrong_parent', True, 'partial'),
    ('stale', True, 'partial'), ('old_id', True, 'partial'), ('lost', True, 'partial'), ('nonempty', True, 'partial'),
])
async def test_standalone_page_created_before_native_exception(incident, exclusive, expected):
    entry = dict(uuid='s', parentProjectUuid='p', parentBoardName=None, page=[
        dict(uuid='a', name='Signal', parentSchematicUuid='s')])
    writes = []
    reads = 0

    async def api(_, path, args=None):
        nonlocal reads
        if path == 'dmt_Board.getAllBoardsInfo':
            return []
        if path == 'dmt_Project.getCurrentProjectInfo':
            return {'uuid': 'p'}
        if path == 'dmt_Schematic.getAllSchematicsInfo':
            if writes:
                reads += 1
                if incident == 'stale' and reads > 1:
                    entry['page'][0]['name'] = 'Concurrent'
            return [deepcopy(entry)]
        if path == 'dmt_Schematic.getSchematicInfo':
            info = deepcopy(entry)
            if writes and incident == 'drift':
                info['page'][0]['name'] = 'Other'
            return info
        if path == 'dmt_Schematic.createSchematicPage':
            writes.append('create')
            if incident == 'old_id':
                return 'a'
            new = dict(uuid='n', name='P1', parentSchematicUuid='x' if incident == 'wrong_parent' else 's')
            entry['page'].append(new)
            if incident == 'two':
                entry['page'].append(dict(new, uuid='n2'))
            if incident == 'timeout':
                raise TimeoutError('uncertain')
            if incident == 'lost':
                return None
            raise RuntimeError("Error: TypeError: Cannot read properties of undefined (reading 'sheet')")
        assert path == 'dmt_Schematic.modifySchematicPageName' and args == ['n', 'New']
        writes.append('rename')
        entry['page'][1]['name'] = 'New'
        return True

    async def management(session, action, params):
        return await api(None, params['path'], params['args'])

    w = SimpleNamespace(check_target=AsyncMock(), api=api, backup=AsyncMock(return_value={'backup_id': 'b'}),
                        store=SimpleNamespace(save=lambda *args: 'm'), service=SimpleNamespace(call=management))
    w.service.activate_target = AsyncMock()
    blank = dict(fingerprint='empty', records=[dict(type='DOCHEAD', properties=dict(docType='SCH_PAGE', uuid='n')),
                                               dict(type='CANVAS')])
    if incident == 'nonempty':
        blank['records'].append(dict(type='WIRE'))
    w.capture = AsyncMock(return_value=blank)
    result = await create_page(w, dict(session='s', project_id='p', document_id='a', schematic_id='s',
                                       name='New', exclusive_editor_control=exclusive))
    assert result['state'] == expected and result['backup_id'] == 'b'
    if expected == 'created':
        assert result['identity_recovered'] and result['current_state_verified']
        assert result['created_document_id'] == result['observed_document_id'] == 'n'
        assert writes == ['create', 'rename']
    else:
        assert writes == ['create']
        if incident != 'nonempty':
            assert 'created_document_id' not in result
        if incident in ('sheet', 'timeout', 'lost', 'stale'):
            assert result['observed_document_id'] == 'n'
