"""Private copy editing through the same discovery and transport paths as real clients."""
import asyncio
import json
from threading import Event

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from exiaor_eda_mcp import project_edit, responses, usage_reporting
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server
from exiaor_eda_mcp.store import Store
from test_jlc_review import demo
from test_project_edit import GRAPHIC, copy_host
from test_tool_commands import run


@pytest.fixture
def editor(copy_host, demo):
    profile, page, calls = copy_host
    settings = Settings(profile, 18767, 'offline')
    server = create_server(settings)
    server.bind_authorization()
    return settings, server, dict(local_open='user_confirmed', source=str(demo), document_id=page['id']), calls


async def test_registered_copy_editor(editor, tmp_path):
    _, server, target, calls = editor
    tool = next(t for t in await server.list_tools() if t.name == 'eprj3_edit')
    assert not tool.annotations.read_only_hint and not tool.annotations.destructive_hint
    assert set(tool.input_schema['required']) == {'source', 'document_id'}
    assert 'local_open' in tool.input_schema['properties']
    variants = tool.input_schema['properties']['edit']['anyOf'][0]['discriminator']['mapping']
    from exiaor_eda_mcp.copy_steps import OPERATIONS
    assert set(variants) == {'annotation', 'graphics', 'wire', 'transform', 'remove'} | OPERATIONS
    assert (await server.call_tool(tool.name, target)).structured_content['state'] == 'inspected'
    request = dict(**target, edit=GRAPHIC)
    preview = (await server.call_tool(tool.name, request)).structured_content
    assert preview['state'] == 'planned' and 'write' not in calls
    dest = tmp_path / '已核验'
    result = (await server.call_tool(tool.name, dict(
        **request, review_token=preview['review_token'], output_dir=str(dest)))).structured_content
    assert result['acceptance'] == 'verified_persistence' and result['source_unchanged']
    assert result['output_fingerprint'] == project_edit._inspect(result['output'])['fingerprint']
    assert calls.count('write') == 1 and calls[-1] == 'closed'


@pytest.mark.parametrize('options', [
    dict(edit={**GRAPHIC, 'script':'run'}), dict(edit=GRAPHIC, allow_remove='false'),
    dict(edit=GRAPHIC, allow_connectivity_change=1), dict(edit=GRAPHIC, review_token='a'*64),
    dict(edit=GRAPHIC, output_dir='alone'), dict(edit=GRAPHIC, allow_remove=True),
    dict(edit=dict(operation='annotation', changes=[dict(
        key='NET', primitive_id='x', parent_id='w', value='renamed')]))])
async def test_reject_before_open(editor, options):
    _, server, target, calls = editor
    with pytest.raises(ToolError):
        await server.call_tool('eprj3_edit', dict(**target, **options))
    assert not calls


async def test_revoked_grant_stops_copy_editor(editor):
    config, server, target, calls = editor
    usage_reporting.consent(config.directory, False)
    with pytest.raises((ToolError, PermissionError)):
        await server.call_tool('eprj3_edit', target)
    assert not calls


async def test_large_preview_preserves_token_and_can_be_read(editor, monkeypatch):
    config, server, target, _ = editor
    plan = {'state': 'planned', 'review_token': 'b'*64, 'plan': {'items': ['x'*60000], 'count': 1}}
    monkeypatch.setattr(project_edit, 'edit', lambda *a, **kw: plan)
    packed = (await server.call_tool('eprj3_edit', dict(**target, edit=GRAPHIC))).structured_content
    assert packed['response_mode'] == 'artifact' and packed['review_token'] == plan['review_token']
    store = Store(config.directory)
    try:
        assert store.get(packed['artifact_id']) == plan
        assert responses.slice_artifact(store, packed['artifact_id'], ['plan', 'items', 0], limit=5)['text'] == 'xxxxx'
    finally:
        store.db.close()


async def test_copy_cancellation_signals_worker(editor, monkeypatch):
    _, server, target, _ = editor
    started, stopped = Event(), Event()
    def inspect(*args, cancel, **kwargs):
        started.set()
        if cancel.wait(5):
            stopped.set()
        return {'state':'cancelled'}
    monkeypatch.setattr(project_edit, 'edit', inspect)
    task = asyncio.create_task(server.call_tool('eprj3_edit', target))
    assert await asyncio.to_thread(started.wait, 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(stopped.wait, 2)


def test_call_and_pipe_share_copy_editor(editor, capsys, tmp_path):
    config, _, target, calls = editor
    args = dict(**target, edit=GRAPHIC)
    code, plan = run(config, capsys, 'call', 'eprj3_edit', '--json', json.dumps(args))
    assert code == 0 and plan['state'] == 'planned'
    args.update(review_token=plan['review_token'], output_dir=str(tmp_path/'out'))
    batch = tmp_path/'requests.jsonl'
    batch.write_text(json.dumps(dict(id='edit', tool='eprj3_edit', arguments=args))+'\n', encoding='utf-8')
    code, response = run(config, capsys, 'pipe', '--input', str(batch))
    assert code == response['exit_code'] == 0 and response['id'] == 'edit'
    assert response['result']['acceptance'] == 'verified_persistence' and calls.count('write') == 1
