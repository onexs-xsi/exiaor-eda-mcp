"""V4's name-path categories must survive creation, copies and localization."""
import pytest
from copy import deepcopy
import base64
import io
import json
import zipfile

from exiaor_eda_mcp.library_classification import classification_matches
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


@pytest.fixture
def service(tmp_path):
    value = Service(Settings(tmp_path, 18799, 'isolated-v4-library'))
    yield value
    value.store.db.close()


@pytest.mark.parametrize('actual, expected, matched', [
    (['exiaor-eda-mcp'], ['exiaor-eda-mcp'], True),
    (['exiaor-eda-mcp', 'MCU'], ['exiaor-eda-mcp', 'MCU'], True),
    ([], ['exiaor-eda-mcp'], False),
    (['Exiaor-eda-mcp'], ['exiaor-eda-mcp'], False),
    (['exiaor-eda-mcp', 'Other'], ['exiaor-eda-mcp', 'MCU'], False),
    (['exiaor-eda-mcp'], ['exiaor-eda-mcp', 'MCU'], False),
    (['Other', 'exiaor-eda-mcp'], ['exiaor-eda-mcp', 'Other'], False),
    ({'primaryClassificationUuid': 'group'}, ['exiaor-eda-mcp'], False),
    (None, ['exiaor-eda-mcp'], False),
    ([], [], True),
    ({'primaryClassificationUuid': 'group'}, {'primaryClassificationUuid': 'group'}, True),
    ({'primaryClassificationUuid': 'other'}, {'primaryClassificationUuid': 'group'}, False),
])
def test_exact_native_category_readback(actual, expected, matched):
    assert classification_matches(actual, expected) is matched


@pytest.mark.asyncio
@pytest.mark.parametrize('saved_category, reaches_geometry', [([], False), (['exiaor-eda-mcp'], True)])
async def test_creation_checks_native_category_before_any_geometry(service, saved_category, reaches_geometry):
    workflow = service.workflows
    plan = workflow.library_plan({'library_uuid': 'personal', 'spec': {
        'kind': 'symbol', 'name': 'V4 classified symbol', 'source': 'Observed V4 category-name paths',
        'classification': ['exiaor-eda-mcp'], 'symbol': {'pins': [{'number': '1'}]},
    }})
    calls = []

    async def host(p, mode, **args):
        calls.append(mode)
        if mode == 'current': return {'tabId': 'original-tab'}
        if mode == 'libraries': return {'personal_library': 'personal', 'libraries': []}
        if mode == 'search': return []
        if mode == 'classification': return ['exiaor-eda-mcp']
        if mode == 'create': return {'uuid': 'owned', 'libraryUuid': 'personal', 'kind': 'symbol'}
        if mode == 'get': return {'uuid': 'owned', 'libraryUuid': 'personal', 'name': 'V4 classified symbol', 'classification': saved_category}
        if mode == 'open': raise RuntimeError('Isolated geometry boundary')
        if mode == 'restore': return {'accepted': True}
        raise AssertionError(mode)

    workflow.library_api = host
    result = await workflow.library_apply({'session': 's', 'plan_id': plan['plan_id']})
    assert result['state'] == 'partial'
    assert ('open' in calls) is reaches_geometry
    assert 'draw' not in calls and 'save' not in calls
    if not reaches_geometry:
        assert 'Library classification was not preserved' in result['error']


@pytest.fixture
def completed_symbol(service):
    from exiaor_eda_mcp.library_workflows import native_library_metadata
    w=service.workflows
    planned=w.library_plan({'library_uuid':'personal','spec':{'kind':'symbol','name':'Saved','source':'Saved category fixture',
        'classification':['exiaor-eda-mcp'],'symbol':{'pins':[{'number':'1'}]}}})
    key=planned['plan_id'];plan=w.store.get(key)
    meta={'uuid':'owned','libraryUuid':'personal','name':'saved','classification':[],
          'description':native_library_metadata(key,plan['spec'])['description']}
    def exported(label):
        rows=[['DOCTYPE','SYMBOL','1.1'],['HEAD',{'uuid':'owned','title':'saved','originX':0,'originY':0}],
              ['PART','saved.1',{'BBOX':[-40,-20,40,20]}],['PIN','pin',0,None,-40,0,20,0],
              ['ATTR','number','pin','NUMBER','1'],['ATTR','name','pin','NAME',label],
              ['ATTR','type','pin','Pin Type','Passive']]
        stream=io.BytesIO()
        with zipfile.ZipFile(stream,'w') as archive:
            archive.writestr('symbol.json',json.dumps({'symbols':{'owned':{'uuid':'owned','path':'personal','title':'saved'}}}))
            archive.writestr('SYMBOL/owned.esym','\n'.join(json.dumps(r) for r in rows))
        return {'kind':'file','base64':base64.b64encode(stream.getvalue()).decode()}
    state={'label':'SIGNAL','timeout':False};calls=[]
    baseline=w.store.save('saved-export',exported('SIGNAL'))
    w.store.library_run(key,{'state':'created','plan_id':key,'assets':{'symbol':{
        'kind':'symbol','uuid':'owned','libraryUuid':'personal','export_artifact_id':baseline}}})
    async def host(p,mode,**args):
        calls.append(mode)
        if mode=='libraries':return {'personal_library':'personal'}
        if mode=='get':return deepcopy(meta)
        if mode=='export':return exported(state['label'])
        if mode=='classification':return ['exiaor-eda-mcp']
        if mode=='adopt':return {'uuid':'owned','libraryUuid':'personal','kind':'symbol'}
        if mode=='classify':
            if state['timeout']:raise TimeoutError('Unknown metadata outcome')
            meta['classification']=args['classification'];return deepcopy(meta)
        raise AssertionError(mode)
    w.library_api=host
    return w,key,state,calls


@pytest.mark.asyncio
async def test_completed_symbol_category_repair_preserves_geometry_and_never_redraws(completed_symbol):
    w,key,state,calls=completed_symbol
    result=await w.library_apply({'session':'s','plan_id':key,'repair_classification':True})
    assert result['state']=='created' and result['classification_repair_state']=='verified'
    assert result['assets']['symbol']['classification']==['exiaor-eda-mcp']
    assert calls.count('classify')==1
    assert not set(calls)&{'create','draw','save','open'}


@pytest.mark.asyncio
async def test_category_repair_refuses_changed_saved_pin_before_metadata_write(completed_symbol):
    w,key,state,calls=completed_symbol;state['label']='Changed external edit'
    result=await w.library_apply({'session':'s','plan_id':key,'repair_classification':True})
    assert result['state']=='partial'
    assert 'classify' not in calls and 'adopt' not in calls


@pytest.mark.asyncio
async def test_unknown_category_repair_is_never_replayed(completed_symbol):
    w,key,state,calls=completed_symbol;state['timeout']=True
    first=await w.library_apply({'session':'s','plan_id':key,'repair_classification':True})
    assert first['state']=='partial'
    second=await w.library_apply({'session':'s','plan_id':key,'repair_classification':True})
    assert second['state']=='partial' and 'no write retry' in second['classification_repair_error']
    assert calls.count('classify')==1
