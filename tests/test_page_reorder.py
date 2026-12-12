from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from exiaor_eda_mcp.page_workflows import ordered_page_items,reorder_pages

def inventory():
    return [{'name':'board','schematic':{'uuid':'s','parentProjectUuid':'p','page':[
        {'uuid':'a','name':'P1','titleBlockData':{'x':'keep'}},{'uuid':'c','name':'P3'},{'uuid':'b','name':'P2'}]}}]

@pytest.mark.parametrize('ids',[[],['a'],['a','b','b'],['a','b','foreign'],'abc',None,[True,'b','c']])
def test_order_requires_complete_unique_existing_identity_set(ids):
    with pytest.raises(ValueError):ordered_page_items(inventory()[0]['schematic'],ids)

def test_order_moves_whole_objects_without_mutating_the_source():
    before=inventory()[0]['schematic'];result=ordered_page_items(before,['a','b','c'])
    assert [r['name'] for r in result]==['P1','P2','P3']
    assert result[0]['titleBlockData']=={'x':'keep'}
    result[0]['name']='changed'
    assert before['page'][0]['name']=='P1'

@pytest.mark.asyncio
@pytest.mark.parametrize('outcome',['success','uncertain','collateral'])
async def test_order_one_write_and_exact_metadata_verification(outcome):
    boards=inventory();writes=[]
    async def api(p,path,args=None):
        if path=='dmt_Board.getAllBoardsInfo':return deepcopy(boards)
        if path=='dmt_Schematic.getSchematicInfo':return deepcopy(boards[0]['schematic'])
        if path=='dmt_Schematic.reorderSchematicPages':
            writes.append(deepcopy(args));boards[0]['schematic']['page']=deepcopy(args[1])
            if outcome=='uncertain':raise RuntimeError('uncertain reply')
            if outcome=='collateral':boards[0]['name']='bad'
            return True
        raise AssertionError(path)
    w=SimpleNamespace(api=api,check_target=AsyncMock(),backup=AsyncMock(return_value={'backup_id':'b'}),store=SimpleNamespace(save=lambda *a:'artifact'))
    result=await reorder_pages(w,{'session':'host','project_id':'p','schematic_id':'s','document_id':'a','page_ids':['a','b','c']})
    assert len(writes)==1
    assert result['state']==('reordered' if outcome=='success' else 'partial')
    if outcome=='success':assert writes[0][1][0]['titleBlockData']=={'x':'keep'}

@pytest.mark.asyncio
async def test_order_noop_and_wrong_project_never_write():
    boards=inventory();calls=[]
    async def api(p,path,args=None):
        calls.append(path)
        return deepcopy(boards if path=='dmt_Board.getAllBoardsInfo' else boards[0]['schematic'])
    w=SimpleNamespace(api=api,check_target=AsyncMock(),backup=AsyncMock())
    p={'session':'host','project_id':'p','schematic_id':'s','document_id':'a','page_ids':['a','c','b']}
    assert (await reorder_pages(w,p))['state']=='no_change'
    with pytest.raises(ValueError):await reorder_pages(w,{**p,'project_id':'foreign'})
    assert not any('reorderSchematicPages' in c for c in calls)
    w.backup.assert_not_awaited()
