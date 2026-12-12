"""Continuation must obey the same library coordination/block scope as its first page."""
import pytest
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp import library_models
from exiaor_eda_mcp.coordination import CoordinationBusy

@pytest.mark.parametrize('kind',['library.model','component'])
async def test_continuation_restores_library_scope_before_cross_host_block_check(tmp_path,kind):
    service=Service(Settings(tmp_path,12345,'offline'))
    service.extensions={'s':{'version':'0.1.76','instance_id':'host2','document':{'id':'d','project_id':'project'}}}
    rows=[{'uuid':f'part-{i}','libraryUuid':'lib','name':f'Part-{i}','symbolUuid':f'symbol-{i}'} for i in range(100)]
    async def library_api(p,mode,**args): return rows
    async def component_api(p,path,args): return rows[:20]
    service.workflows.library_api=library_api
    service.workflows.api=component_api
    p={'session':'s','library_uuid':'lib','keyword':'Part'}
    try:
        first=await (library_models.search(service.workflows,p) if kind=='library.model' else service.workflows.component_search(p))
        service.store.host_block('unconfirmed',{'project_id':'library:lib','instance_id':'host1','document_id':None})
        initial='library.model_search' if kind=='library.model' else 'component.search'
        continuation='library.model_search_more' if kind=='library.model' else 'component.search_more'
        with pytest.raises(CoordinationBusy): await service.dispatch(initial,p)
        with pytest.raises(CoordinationBusy):
            await service.dispatch(continuation,{'session':'s','cursor':first['next_cursor'],'reason':'All current candidates fail the required mechanical fit'})
    finally:
        service.store.db.close()
