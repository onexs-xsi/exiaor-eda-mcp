import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server


@pytest.fixture
def routes(tmp_path):
    calls = []

    async def request(settings, operation, parameters=None, **kwargs):
        calls.append((operation, parameters))
        return {'state': 'test-boundary'}

    return create_server(Settings(tmp_path, 0, 'isolated-test'), request_handler=request), calls


async def test_close_exposes_explicit_strict_control_confirmation(routes):
    server, _ = routes
    tool = next(tool for tool in await server.list_tools() if tool.name == 'eda_document_close')
    option = tool.input_schema['properties']['exclusive_editor_control']
    assert option['type'] == 'boolean' and option['default'] is False
    assert 'exclusive_editor_control' not in tool.input_schema.get('required', [])
    assert 'manual' in tool.description and 'lease' in tool.description
    assert 'All public close calls require exclusive_editor_control=True' in tool.description


async def test_close_forwards_true_control_confirmation(routes):
    server, calls = routes
    await server.call_tool('eda_document_close', {'session': 's', 'project_id': 'p',
        'document_id': 'd', 'exclusive_editor_control': True})
    assert calls == [('documents.close', {'session': 's', 'project_id': 'p', 'document_id': 'd',
        'save_before_close': True, 'exclusive_editor_control': True})]


@pytest.mark.parametrize('invalid', ['true', 'false', 1, 0, None, [], {}])
async def test_close_rejects_non_boolean_confirmation_before_dispatch(routes, invalid):
    server, calls = routes
    with pytest.raises(Exception):
        await server.call_tool('eda_document_close', {'session': 's', 'project_id': 'p',
            'document_id': 'd', 'exclusive_editor_control': invalid})
    assert calls == []
