"""Typed MCP contracts for the guarded footprint association workflow."""
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from exiaor_eda_mcp import mcp_server
from exiaor_eda_mcp.config import Settings


@pytest.fixture
def app(tmp_path, monkeypatch):
    calls = []
    async def request(*args, **kwargs):
        calls.append((args[1], args[2]))
        return {'state': 'received'}
    monkeypatch.setattr(mcp_server, 'transport_request', request)
    return mcp_server.create_server(Settings(tmp_path, 12345, 'offline')), calls


async def test_footprint_plan_and_apply_have_explicit_reference_and_job(app):
    server, calls = app
    args = dict(session='s', library_uuid='lib', uuid='device', source='User current footprint',
                footprint_ref={'uuid': 'fp', 'libraryUuid': 'lib'}, description='', footprint_description='Kept pads')
    await server.call_tool('library_device_footprint_plan', args)
    assert calls[-1] == ('library.device_footprint_plan', args)
    await server.call_tool('library_device_footprint_apply', {'session': 's', 'plan_id': 'p'})
    assert calls[-1] == ('job.submit', {'operation': 'library.device_footprint_apply', 'parameters': {'session': 's', 'plan_id': 'p'}})
    tools = {t.name: t for t in await server.list_tools()}
    assert tools['library_device_footprint_plan'].annotations.read_only_hint is True
    assert tools['library_device_footprint_apply'].annotations.read_only_hint is False


@pytest.mark.parametrize('reference', [{'uuid': 'fp'}, {'uuid': 'fp', 'libraryUuid': 'lib', 'geometry': []}, None])
async def test_malformed_references_rejected_before_transport(app, reference):
    server, calls = app
    with pytest.raises(ToolError):
        await server.call_tool('library_device_footprint_plan', dict(session='s', library_uuid='lib', uuid='device',
                               source='User current footprint', footprint_ref=reference))
    assert not calls
