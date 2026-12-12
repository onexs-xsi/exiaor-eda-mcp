"""3D model candidates stay small even when the native API uses 100-item pages."""
import json
from types import SimpleNamespace
import pytest
from exiaor_eda_mcp import library_models
from exiaor_eda_mcp.store import Store

def model(i,library='lib'):
    return {'uuid':f'model-{i}','libraryUuid':library,'name':f'SOT-23-{i}',
            'description':'package model','huge_mesh_metadata':'x'*20000}

@pytest.fixture
def host(tmp_path):
    store=Store(tmp_path)
    value=SimpleNamespace(store=store,calls=[],rows=[model(i) for i in range(125)],
                          service=SimpleNamespace(extensions={'s':{'version':'0.1.76'}}))
    async def library_api(p,mode,**args):
        value.calls.append((mode,args))
        assert mode=='search' and args['kind']=='model3d'
        page=args['page']; return value.rows[(page-1)*100:page*100]
    value.library_api=library_api
    yield value
    store.db.close()

async def test_default_ten_compact_then_buffered_next_ten(host):
    result=await library_models.search(host,{'session':'s','library_uuid':'lib','keyword':'SOT'})
    assert result['returned']==10
    assert [r['uuid'] for r in result['items']]==[f'model-{i}' for i in range(10)]
    assert len(json.dumps(result))<5000 and 'huge_mesh_metadata' not in json.dumps(result)
    record=host.store.get(result['search_id'])
    assert record['items'][0]['huge_mesh_metadata']=='x'*20000
    result2=await library_models.search_more(host,{'session':'s','cursor':result['next_cursor'],
        'reason':'All current models fail the checked mechanical outline'})
    assert [r['uuid'] for r in result2['items']]==[f'model-{i}' for i in range(10,20)]
    assert len(host.calls)==1

async def test_native_page_boundary_dedup_and_exhaustion(host):
    host.rows=[model(i) for i in range(100)]+[model(99)]+[model(i) for i in range(100,105)]
    result=await library_models.search(host,{'session':'s','library_uuid':'lib'})
    ids=[r['uuid'] for r in result['items']]
    while result['next_cursor']:
        result=await library_models.search_more(host,{'session':'s','cursor':result['next_cursor'],
            'reason':'Reviewed batch does not meet the required package geometry'})
        ids.extend(r['uuid'] for r in result['items'])
    assert ids==[f'model-{i}' for i in range(105)]
    assert len(host.calls)==2 and result['state']=='exhausted'

@pytest.mark.parametrize('extra',[{'page':2},{'page':True},{'limit':11},{'limit':False},{'keyword':'x'*129}])
async def test_invalid_queries_fail_without_native_call(host,extra):
    with pytest.raises(ValueError):
        await library_models.search(host,{'session':'s','library_uuid':'lib',**extra})
    assert not host.calls

async def test_cursor_requires_reason_and_original_session(host):
    result=await library_models.search(host,{'session':'s','library_uuid':'lib'})
    before=len(host.calls)
    for params in [{'session':'s','reason':''},{'session':'other','reason':'All candidates unsuitable'}]:
        with pytest.raises(ValueError):
            await library_models.search_more(host,{'cursor':result['next_cursor'],**params})
    assert len(host.calls)==before

async def test_wrong_library_missing_identity_and_duplicate_are_excluded(host):
    host.rows=[model(0,'other'),{'name':'unknown'},model(1),model(1),model(2)]
    result=await library_models.search(host,{'session':'s','library_uuid':'lib'})
    assert [r['uuid'] for r in result['items']]==['model-1','model-2']
    assert result['excluded']=={'invalid_identity':2,'duplicate':1}
    assert result['next_cursor'] is None

async def test_unsupported_huge_native_page_is_rejected(host):
    async def api(*args,**kwargs): return [model(i) for i in range(101)]
    host.library_api=api
    with pytest.raises(ValueError,match='page'):
        await library_models.search(host,{'session':'s','library_uuid':'lib'})

async def test_duplicate_native_page_stops_at_bounded_scan(host):
    async def api(*args,**kwargs): return [model(0)]*100
    host.library_api=api
    first=await library_models.search(host,{'session':'s','library_uuid':'lib'})
    assert first['returned']==1 and first['state']=='scan_limit'
    with pytest.raises(ValueError,match='repeated'):
        await library_models.search_more(host,{'session':'s','cursor':first['next_cursor'],
                                              'reason':'Only candidate failed our dimensions'})

async def test_model_cursor_cannot_be_substituted_with_other_artifact(host):
    other=host.store.save('component-selection-cursor',{'schema':'component-selection-cursor-v1','session':'s'})
    with pytest.raises(ValueError,match='cursor'):
        await library_models.search_more(host,{'session':'s','cursor':other,'reason':'All candidates unsuitable'})
