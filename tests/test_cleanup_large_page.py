from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from exiaor_eda_mcp.local_cleanup_workflows import _anchors
from exiaor_eda_mcp.visual_workflows import VisualWorkflows


@pytest.mark.asyncio
async def test_complete_large_page_pin_coverage_uses_bounded_geometry_reader():
    components=[{'PrimitiveId':f'part-{i}'} for i in range(279)]
    values=[[{'PinNumber':'1','X':i,'Y':10}] for i in range(279)]
    w=SimpleNamespace(api=AsyncMock(return_value=components),api_reads=AsyncMock(return_value=values))
    result=await _anchors(w,{'document_id':'page'})
    assert len(result)==279
    assert result['part-278']==values[-1]
    calls=w.api_reads.await_args.args[1]
    assert len(calls)==279
    assert calls[-1]==('sch_PrimitiveComponent.getAllPinsByPrimitiveId',['part-278'])


@pytest.mark.asyncio
async def test_incomplete_pin_batch_is_not_accepted():
    w=SimpleNamespace(api=AsyncMock(return_value=[{'PrimitiveId':'one'}]),api_reads=AsyncMock(return_value=[]))
    with pytest.raises(ValueError,match='Complete native pin coverage'):
        await _anchors(w,{})


@pytest.mark.asyncio
async def test_job_port_planner_uses_transactional_marker_path_for_tail_moves(monkeypatch):
    from exiaor_eda_mcp import marker_layout
    plan=AsyncMock(return_value={'state':'planned','plan_id':'measured'})
    apply=AsyncMock(return_value={'state':'completed'})
    monkeypatch.setattr(marker_layout,'plan',plan);monkeypatch.setattr(marker_layout,'apply',apply)
    w=VisualWorkflows();w.store=SimpleNamespace(get=lambda key:{'workflow':'marker-cleanup'})
    p={'anchor_moves':[{'primitive_id':'port','x':50,'y':60}],'network_expression':'ports_only'}
    assert (await w.visual_port_plan(p))['plan_id']=='measured'
    assert (await w.visual_port_apply({'plan_id':'measured'}))['state']=='completed'
    assert plan.await_args.args==(w,p)
    assert apply.await_count==1
