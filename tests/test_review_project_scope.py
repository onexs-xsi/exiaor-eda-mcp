import pytest


@pytest.mark.asyncio
async def test_live_design_review_passes_explicit_project_to_guarded_semantic_capture(tmp_path,monkeypatch):
    from exiaor_eda_mcp import mcp_server
    from exiaor_eda_mcp.config import Settings
    monkeypatch.setattr(mcp_server,'settings',lambda:Settings(tmp_path,18799,'review-scope-test'))
    calls=[]
    async def request(settings,operation,p):calls.append((operation,p));return {'state':'queued','job_id':'test'}
    monkeypatch.setattr(mcp_server,'request',request);server=mcp_server.create_server()
    tool=next(t for t in await server.list_tools() if t.name=='schematic_design_review')
    schema=tool.model_dump(by_alias=True)
    assert 'project_id' in schema['inputSchema']['required']
    assert schema['annotations']['readOnlyHint'] is False
    await server.call_tool('schematic_design_review',{'session':'s','project_id':'p','document_id':'d','constraints':{},'include_native_drc':True})
    assert calls[0][1]['parameters']['project_id']=='p'
