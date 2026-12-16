from exiaor_eda_mcp import mcp_server
from exiaor_eda_mcp.config import Settings


async def test_network_marker_tool_returns_persisted_job_before_native_work(monkeypatch,tmp_path):
    monkeypatch.setattr(mcp_server,'settings',lambda:Settings(tmp_path,18799,'isolated-marker-mcp'))
    calls=[]
    async def request(settings,operation,params):
        calls.append((operation,params));return {'job_id':'marker-job','state':'queued'}
    monkeypatch.setattr(mcp_server,'request',request)
    server=mcp_server.create_server()
    placement={'net':'TEST','kind':'signal','scope':'boundary','x':100,'y':100,'rotation':270}
    await server.call_tool('netlabel_place',{'session':'s','project_id':'p','document_id':'d','placements':[placement]})
    assert calls==[('job.submit',{'operation':'workflow.run','parameters':{
        'session':'s','project_id':'p','document_id':'d','steps':[{
            'id':'network_markers','operation':'netlabel.place','parameters':{'placements':[placement]}}]}})]

    calls.clear()
    await server.call_tool('netlabel_place',dict(session='s',project_id='p',document_id='d',placements=[placement],
                                                 network_expression='preserve',expected_fingerprint='a'*64))
    assert calls[0][1]['parameters']['steps'][0]['parameters']==dict(
        placements=[placement],network_expression='preserve',expected_fingerprint='a'*64)
