"""Regression: host 4.1.99 create(270) reads as 90; the setter preserves 270."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from exiaor_eda_mcp.circuit_workflows import set_created_part_rotation


@pytest.mark.asyncio
@pytest.mark.parametrize('rotation', [0, 90, 180, 270, -90, 450])
async def test_measured_rotation_matches_requested_angle_with_one_setter(rotation):
    obj={'PrimitiveId':'new','X':10,'Y':20,'Rotation':0,'Component':{'uuid':'device'},
         'Symbol':{'uuid':'symbol'},'Footprint':{'uuid':'fp'},'SupplierId':'C1','UniqueId':'stable'}
    calls=[]
    async def api(target,path,args):
        calls.append((path,deepcopy(args)))
        if path.endswith('.modify'):obj['Rotation']=args[1]['rotation'];return deepcopy(obj)
        assert path.endswith('.get');return deepcopy(obj)
    result=await set_created_part_rotation(SimpleNamespace(api=api),{},deepcopy(obj),rotation)
    assert result['Rotation']==rotation%360
    assert sum(path.endswith('.modify') for path,_ in calls)==(rotation%360!=0)
    for path, args in calls:
        if path.endswith('.modify'):
            assert args == ['new', {'rotation': rotation % 360}]


@pytest.mark.parametrize('invalid', [True, False, None, '90', float('nan'), float('inf'), 10**400])
async def test_non_numeric_or_out_of_range_angle_rejected_before_api(invalid):
    async def api(*args):
        pytest.fail('No native call is permitted for invalid angles')
    with pytest.raises(ValueError, match='rotation must be a finite number'):
        await set_created_part_rotation(SimpleNamespace(api=api), {}, {'PrimitiveId': 'new'}, invalid)


@pytest.mark.asyncio
async def test_ignored_setter_stops_without_replay():
    original={'PrimitiveId':'new','X':10,'Y':20,'Rotation':0}
    calls=[]
    async def api(target,path,args):calls.append(path);return deepcopy(original)
    with pytest.raises(ValueError,match='no write retry'):
        await set_created_part_rotation(SimpleNamespace(api=api),{},original,270)
    assert calls==['sch_PrimitiveComponent.modify','sch_PrimitiveComponent.get']


@pytest.mark.asyncio
async def test_library_identity_drift_stops_after_independent_readback():
    original={'PrimitiveId':'new','X':10,'Y':20,'Rotation':0,'SupplierId':'C1'}
    async def api(target,path,args):return {**original,'Rotation':270,'SupplierId':'WRONG'}
    with pytest.raises(ValueError,match='native identity'):
        await set_created_part_rotation(SimpleNamespace(api=api),{},original,270)
