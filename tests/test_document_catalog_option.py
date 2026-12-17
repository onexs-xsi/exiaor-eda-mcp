import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server


@pytest.fixture
def routes(tmp_path):
    calls = []

    async def request(settings, operation, parameters=None, **kwargs):
        calls.append((operation, parameters))
        return {'documents': []}

    return create_server(Settings(tmp_path, 0, 'isolated-test'), request_handler=request), calls


async def test_documents_schema_exposes_optional_boolean_catalog_option(routes):
    server, _ = routes
    tool = next(tool for tool in await server.list_tools() if tool.name == 'eda_documents')
    schema = tool.input_schema
    assert schema['properties']['include_projects']['type'] == 'boolean'
    assert schema['properties']['include_projects']['default'] is False
    assert 'include_projects' not in schema.get('required', [])


@pytest.mark.parametrize('args', [{'session':'s','include_projects':True}, {'session':' '}])
async def test_documents_no_catalog_or_cross_window_discovery(routes, args):
    server, calls = routes
    with pytest.raises(Exception, match='用户窗口'):
        await server.call_tool('eda_documents', args)
    assert calls == []


@pytest.mark.parametrize('extra', [{}, {'include_projects':False}])
async def test_documents_false_omits_unrelated_project_catalog(routes, extra):
    server, calls = routes
    await server.call_tool('eda_documents', {'session': 's', 'project_id': 'p', **extra})
    assert calls == [('documents.list', {'session': 's', 'project_id': 'p', 'include_projects': False, 'refresh': True})]


@pytest.mark.parametrize('invalid', ['false', 'true', 0, 1, None, [], {}])
async def test_documents_rejects_non_boolean_before_backend(routes, invalid):
    server, calls = routes
    with pytest.raises(Exception):
        await server.call_tool('eda_documents', {'session': 's', 'include_projects': invalid})
    assert calls == []


@pytest.mark.asyncio
async def test_documents_list_warns_on_3d_preview_tab_and_dirty_library_tabs(tmp_path):
    from exiaor_eda_mcp.config import Settings
    from exiaor_eda_mcp.service import Service

    service = Service(Settings(tmp_path, 0, 'isolated-test'))
    try:
        service.extensions['s'] = {'version': '0.2.51'}
        payload = {
            'current': {'id': 'd3d', 'project_id': 'p', 'type': 15},
            'projects': [],
            'tabs': [
                {'tab_id': 't1', 'type': 1, 'unsaved': False},
                {'tab_id': 'lib1', 'type': 4, 'unsaved': True},
            ],
            'warnings': [],
        }

        async def fake_call(session, action, params):
            return payload

        service.call = fake_call
        result = await service.dispatch('documents.list', {'session': 's'})
        assert any('type 15' in w for w in result['warnings'])
        assert any('Unsaved library editor tab detected (1 tab(s))' in w for w in result['warnings'])

        payload_clean = {
            'current': {'id': 'd1', 'project_id': 'p', 'type': 1},
            'projects': [],
            'tabs': [{'tab_id': 't1', 'type': 1, 'unsaved': False}],
            'warnings': [],
        }
        payload = payload_clean
        clean = await service.dispatch('documents.list', {'session': 's', 'refresh': True})
        assert clean['warnings'] == []
    finally:
        service.store.db.close()
