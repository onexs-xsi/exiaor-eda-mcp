from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import backend_activity as activity, rpc_routes_core
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.tool_commands import tool_error
from exiaor_eda_mcp.transport import IncompatibleBackendError, ServiceStoppedError


def idle():
    return dict.fromkeys(('operations', 'queued', 'jobs', 'executions', 'requests', 'leases',
                          'writes', 'blocks', 'recovery'), 0)


@pytest.mark.parametrize('key', [*idle(), 'wrong', 'negative', 'missing', 'idle'])
async def test_switch_requires_same_idle_service(key,tmp_path):
    cfg = Settings(tmp_path, 1, 'secret')
    values = idle()
    if key in values:
        values[key]=1
    if key == 'negative':
        values['jobs']=-1
    if key == 'missing':
        del values['leases']
    call = AsyncMock(return_value=dict(activity=values,service_id='current',pid=123))
    if key == 'idle':
        bound = await activity.bind_idle(cfg, 'current', call)
        assert bound.service_id=='current' and bound.directory==cfg.directory
    else:
        with pytest.raises(activity.SwitchError) as caught:
            await activity.bind_idle(cfg, 'wrong' if key == 'wrong' else 'current', call)
        assert caught.value.code==('backend_busy' if key in idle() else
                                   'backend_changed' if key=='wrong' else 'unknown_activity')
    call.assert_awaited_once_with(cfg, 'status', autostart=False)


@pytest.mark.parametrize('case',['busy','wrong_pid','blocked','lease','uncertain','clear'])
async def test_workbench_fallback_only_requests_pinned_read_only_state(case,tmp_path):
    cfg = Settings(tmp_path, 1, 'secret')
    status = dict(pid=30,service_id='selected',pending_requests=0,sessions=[dict(unsettled_write=case=='uncertain')])
    state = dict(service={'pid':40 if case=='wrong_pid' else 30}, operations=[],
                 jobs=[{'state':'running' if case=='busy' else 'finished'}],
                 blocks=[{}] if case=='blocked' else [], leases=[{}] if case=='lease' else [])
    request = AsyncMock(side_effect=[status,state])
    if case=='clear':
        assert (await activity.bind_idle(cfg,None,request)).service_id=='selected'
    else:
        with pytest.raises(activity.SwitchError):
            await activity.bind_idle(cfg,None,request)
    assert request.await_count==2 and request.await_args.args[1]=='dashboard.state'
    assert request.await_args.args[0].service_id=='selected' and request.await_args.kwargs['autostart'] is False


async def test_expected_identity_must_still_exist(tmp_path):
    request = AsyncMock(side_effect=ConnectionRefusedError())
    cfg = Settings(tmp_path, 1, 'secret')
    with pytest.raises(activity.SwitchError, match='已退出'):
        await activity.bind_idle(cfg,'gone',request)
    assert await activity.bind_idle(cfg,None,request) is cfg


async def test_stop_rechecks_lease_before_scheduling_shutdown(monkeypatch):
    service=SimpleNamespace(python_executions=SimpleNamespace(tasks={}),pending={},active_operations={},
                            jobs=SimpleNamespace(tasks={}),extensions={},unsettled_writes={},stopping=False,
                            coordinator=SimpleNamespace(snapshot=lambda:dict(queued=[],leases=[{}])),
                            store=SimpleNamespace(host_blocks=lambda:[]),recovery_tasks={})
    with pytest.raises(ValueError, match='租约'):
        rpc_routes_core._stop(service, {'require_idle':True})
    assert not service.stopping


@pytest.mark.parametrize('error', [IncompatibleBackendError('wrong'),ServiceStoppedError('paused')])
def test_capability_rejection_remains_distinct_from_unknown_delivery(tmp_path,error):
    from mcp.server.mcpserver.exceptions import ToolError
    outer = ToolError('outer')
    outer.__cause__ = ToolError('handler')
    outer.__cause__.__cause__ = error
    result = tool_error(outer,Settings(tmp_path,1,'hidden'),{})
    assert result['reason']==error.code and result['request_sent'] is False
    assert result['next']=='doctor --no-start --editor'
    outer.__cause__=TimeoutError('ambiguous')
    assert 'request_sent' not in tool_error(outer,Settings(tmp_path,1,'hidden'),{})
