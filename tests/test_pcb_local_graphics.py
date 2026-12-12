from copy import deepcopy
import pytest
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service

@pytest.fixture
def service(tmp_path):
    value=Service(Settings(tmp_path,18799,'fixture-only'))
    value.extensions['session']={'version':'0.1.174','document':{'id':'board','project_id':'project','type':3}}
    yield value
    value.store.db.close()

def parameters():
    return {'session':'session','document_id':'board','path':'lib_Footprint.updateDocumentSource',
            'args':['board_component','project','complete native source'],'allow_write':True}

@pytest.mark.asyncio
async def test_scoped_local_graphics_reaches_guarded_runtime_through_real_dispatch(service):
    calls=[]
    async def host(session,action,p,timeout=40):
        calls.append((action,p));return {'result':True}
    service.call=host
    result=await service.dispatch('api.call',parameters())
    assert result=={'result':True} and len(calls)==1
    assert calls[0][1]['document_write_only'] is True
    assert calls[0][1]['args']==parameters()['args']
    assert not service.active_operations

@pytest.mark.asyncio
@pytest.mark.parametrize('edit',[
    {'allow_write':False},{'document_id':'other'},
    {'args':['shared','project','source']},{'args':['board_component','personal','source']},
    {'args':['board_','project','source']},{'args':['board_component','project','']},
    {'args':['board_component','project',None]},{'args':['board_component','project','source','extra']},
])
async def test_unscoped_or_invalid_inputs_never_reach_native_host(service,edit):
    calls=[]
    async def host(*args,**kwargs):calls.append(args);return {'unexpected':True}
    service.call=host;p=parameters();p.update(edit)
    with pytest.raises(ValueError,match='PCB-local artwork'):
        await service.dispatch('api.call',p)
    assert not calls and not service.active_operations

@pytest.mark.asyncio
@pytest.mark.parametrize('version,kind',[('0.1.172',3),('0.1.174',1),('0.1.174',4)])
async def test_runtime_or_document_without_local_artwork_contract_is_refused(service,version,kind):
    service.extensions['session']['version']=version
    service.extensions['session']['document']['type']=kind
    with pytest.raises(ValueError,match='PCB-local artwork'):
        await service.dispatch('api.call',parameters())

@pytest.mark.asyncio
async def test_unrelated_library_writes_remain_prohibited(service):
    p=parameters();p['path']='lib_Footprint.modify'
    with pytest.raises(ValueError,match='Raw API writes'):
        await service.dispatch('api.call',p)

@pytest.mark.asyncio
async def test_captured_baseline_is_forwarded_only_to_reconciliation_runtime(service):
    service.extensions['session']['version']='0.1.176'
    calls=[]
    async def host(session,action,p,timeout=40):calls.append(p);return {'result':True}
    service.call=host;p=parameters();p['local_artwork_baseline']='captured complete native source'
    await service.dispatch('api.call',p)
    assert len(calls)==1 and calls[0]['local_artwork_baseline']==p['local_artwork_baseline']

@pytest.mark.asyncio
@pytest.mark.parametrize('edit',[
    {'local_artwork_baseline':''},{'local_artwork_baseline':None},
    {'path':'pcb_Document.save'},{'allow_write':False},
])
async def test_invalid_reconciliation_is_refused_before_native_dispatch(service,edit):
    service.extensions['session']['version']='0.1.176';calls=[]
    async def host(*args,**kwargs):calls.append(args);return {}
    service.call=host;p=parameters();p['local_artwork_baseline']='captured native source';p.update(edit)
    with pytest.raises(ValueError,match='reconciliation'):await service.dispatch('api.call',p)
    assert not calls

@pytest.mark.asyncio
async def test_old_runtime_cannot_reconcile_dirty_artwork(service):
    p=parameters();p['local_artwork_baseline']='captured native source'
    with pytest.raises(ValueError,match='reconciliation'):await service.dispatch('api.call',p)
