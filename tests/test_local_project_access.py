"""No real EDA process, file probe or GUI during policy checks."""
import asyncio
from types import SimpleNamespace
from time import monotonic
from unittest.mock import AsyncMock

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from exiaor_eda_mcp import jlc_cli, jlc_hidden, project_tools, usage_reporting
from exiaor_eda_mcp import local_project_access as access
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server
from exiaor_eda_mcp.project_commands import project_command


@pytest.mark.parametrize('name,params', [
    ('review', dict(source='A')), ('edit', dict(source='A', document_id='page')),
    ('project', dict(source='A', changes={})), ('diff', dict(source='A', copy='B')),
    ('create', dict(output_dir='new', name='A', schematic='B', pages=['C'])),
    ('check', dict(source='A')), ('verify', dict(source='A', copy='B')),
    ('audit', dict(package='A')),
])
async def test_unsolicited_local_calls_stop_before_file_access(tmp_path, monkeypatch, name, params):
    server = create_server(Settings(tmp_path, 0, 'offline'))
    monkeypatch.setattr(project_tools, '_bounded', lambda *a, **k: pytest.fail('read a project'))
    with pytest.raises(ToolError, match='local_(open|files)_required'):
        await server.call_tool('eprj3_'+name, params)


def request_context():
    return SimpleNamespace(session=SimpleNamespace(can_send_request=True, client_capabilities=SimpleNamespace(
        elicitation=SimpleNamespace(form=True))), info=AsyncMock(), elicit=AsyncMock())


@pytest.mark.parametrize('decision', ['user_requested', 'user_confirmed'])
async def test_notify_once_no_prompt_or_global_grant(decision):
    ctx = request_context()
    assert await project_tools._authorize(ctx, decision, 'review', 'A') == decision
    ctx.info.assert_awaited_once_with(access.NOTICE)
    ctx.elicit.assert_not_called()
    with access.permitted_open(decision):
        await asyncio.to_thread(access.check_open)
    with pytest.raises(jlc_cli.JlcCliError):
        access.check_open()


@pytest.mark.parametrize('action,allow', [('cancel', True), ('decline', False), ('accept', False), ('accept', True)])
async def test_interactive_approval(action, allow):
    ctx = request_context()
    ctx.elicit.return_value = SimpleNamespace(action=action, data=SimpleNamespace(allow=allow))
    if action == 'accept' and allow:
        assert await project_tools._authorize(ctx, None, 'diff', 'A', 'B') == 'user_confirmed'
    else:
        with pytest.raises(ToolError, match='local_open_declined'):
            await project_tools._authorize(ctx, None, 'diff', 'A', 'B')
    msg = ctx.elicit.await_args.args[0]
    assert access.NOTICE in msg and '["A", "B"]' in msg


def test_standalone_noninteractive_blocks_before_access(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(usage_reporting, 'identity', lambda _: 'approved')
    monkeypatch.setattr(access.sys.stdin, 'isatty', lambda: False)
    assert project_command(['eprj3-review','--source','missing'], tmp_path) == 2
    streams = capsys.readouterr()
    assert 'local_open_required' in streams.out and access.NOTICE in streams.err


def test_renderer_transport_must_have_a_local_scope(tmp_path, monkeypatch):
    client = jlc_hidden._RendererClient(monotonic()+1, None)
    monkeypatch.setattr(client, '_tool', lambda *_: pytest.fail('dispatched'))
    with pytest.raises(jlc_cli.JlcCliError, match='半离线'):
        client.__enter__()
    with pytest.raises(jlc_cli.JlcCliError, match='半离线'):
        client.request('open', dict(path=str(tmp_path/'A.eprj3'),headless=True))



@pytest.mark.parametrize('bad', ['operation', 'path', 'decline', 'missing', 'unchecked', 'expired', None])
async def test_input_round_bound_to_operation_and_paths(bad):
    ctx = request_context()
    ctx.session.can_send_request = False
    ctx.input_responses = ctx.request_state = None
    ctx.mcp_server = SimpleNamespace(local_open_prompts={})
    call = project_tools._authorize
    request = await call(ctx, None, 'diff', 'A', 'B')
    assert '半离线' in request.input_requests['local_open'].params.message
    ctx.elicit.assert_not_called()
    ctx.request_state = request.request_state
    if bad == 'expired':
        pending = ctx.mcp_server.local_open_prompts
        pending[ctx.request_state] = pending[ctx.request_state][0], 0
    if bad != 'missing':
        ctx.input_responses = {'local_open':project_tools.ElicitResult(
            action='decline' if bad=='decline' else 'accept', content={'allow':bad!='unchecked'})}
    if bad:
        with pytest.raises(ToolError, match='local_open_declined'):
            await call(ctx, None, 'edit' if bad=='operation' else 'diff', 'A', 'C' if bad=='path' else 'B')
    else:
        assert await call(ctx, None, 'diff', 'A', 'B') == 'user_confirmed'
    with pytest.raises(ToolError, match='local_open_declined'):
        await call(ctx, None, 'diff', 'A', 'B')
    assert ctx.mcp_server.local_open_prompts == {}
