import pytest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from mcp.server.mcpserver.exceptions import ToolError
from exiaor_eda_mcp import mcp_server
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.jobs import Jobs
from exiaor_eda_mcp.schematic_dispatch import HANDLERS
from exiaor_eda_mcp.tool_directory import DOMAINS


@pytest.fixture
def server(tmp_path, monkeypatch):
    calls = []
    async def request(*args, **kwargs):
        calls.append((args[1], args[2])); return {'state': 'received'}
    monkeypatch.setattr(mcp_server, 'transport_request', request)
    return mcp_server.create_server(Settings(tmp_path, 12345, 'offline')), calls


async def test_new_tools_are_discoverable_and_writes_use_jobs(server):
    app, calls = server
    catalog = {t.name: t for t in await app.list_tools()}
    assert {'library_file_plan', 'library_model_fit_plan'} <= set(catalog)
    assert set(catalog) <= set(app._tool_domains)
    assert all(app._tool_domains[name] in DOMAINS for name in catalog)
    for tool, operation in [('schematic_connected_apply', 'schematic.connected.apply'),
                            ('schematic_cleanup_apply', 'schematic.cleanup.apply'),
                            ('schematic_cbb_apply', 'cbb.apply')]:
        await app.call_tool(tool, {'session': 's', 'project_id': 'p', 'document_id': 'd', 'plan_id': 'plan'})
        assert calls[-1][0] == 'job.submit' and calls[-1][1]['operation'] == operation
        assert operation in Jobs.ALLOWED and operation in HANDLERS
        assert catalog[tool].annotations.read_only_hint is False
    await app.call_tool('library_symbol_edit_apply', {'session': 's', 'plan_id': 'plan'})
    assert calls[-1][1]['operation'] == 'library.symbol_edit_apply'


async def test_library_file_and_fit_arguments_reach_their_backend_routes(server):
    app, calls = server
    await app.call_tool('library_file_plan', {'library_uuid':'lib','path':'C:/source.elibz',
        'sha256':'a'*64,'name':'Battery','source':'verified source'})
    assert calls[-1][0] == 'library.file_plan'
    assert calls[-1][1]['path'] == 'C:/source.elibz'
    await app.call_tool('library_model_fit_plan', {'session':'s','library_uuid':'lib','uuid':'dev',
        'model_ref':{'uuid':'model','libraryUuid':'lib'},'path':'C:/source.step',
        'sha256':'b'*64,'source':'verified source','model_bounds_mm':{'min':[0,0,0],'max':[1,1,1]},
        'anchors':[{'pad_number':'1','model_mm':[0,0,0]},{'pad_number':'2','model_mm':[1,0,0]}]})
    assert calls[-1][0] == 'library.model_fit_plan'
    assert calls[-1][1]['model_ref'] == {'uuid':'model','libraryUuid':'lib'}


@pytest.mark.parametrize('extra', [{'scale':True}, {'mount_z_mm':True}, {'tolerance_mm':True}, {'rotation_zxy_deg':[True,0,0]}])
async def test_fit_boolean_dimensions_never_reach_backend(server, extra):
    app, calls = server
    with pytest.raises(ToolError):
        await app.call_tool('library_model_fit_plan', {'session':'s','library_uuid':'lib','uuid':'dev',
            'model_ref':{'uuid':'model','libraryUuid':'lib'},'path':'C:/source.step',
            'sha256':'b'*64,'source':'verified source','model_bounds_mm':{},'anchors':[],**extra})
    assert not calls


@pytest.mark.parametrize('tool,extra', [
    ('schematic_connected_plan', {'changes': [{'primitive_id': 'u', 'x': True, 'y': 0}]}),
    ('schematic_connected_plan', {'changes': [{'primitive_id': 'u', 'x': 0, 'y': 0, 'rotation': 90}]}),
    ('schematic_cleanup_plan', {'primitive_ids': [], 'font_size': 10}),
    ('schematic_cleanup_plan', {'primitive_ids': ['u'], 'font_size': float('nan')}),
])
async def test_invalid_new_geometries_never_reach_backend(server, tool, extra):
    app, calls = server
    with pytest.raises(ToolError):
        await app.call_tool(tool, {'session': 's', 'project_id': 'p', 'document_id': 'd', **extra})
    assert not calls


async def test_export_and_page_scope_are_preserved_in_job_envelopes(server):
    app, calls = server
    await app.call_tool('schematic_export', {'session': 's', 'project_id': 'p', 'document_id': 'd',
        'schematic_id': 'sch', 'artifact_type': 'pdf', 'format': 'pdf', 'scope': 'page'})
    assert calls[-1][1]['parameters']['scope'] == 'page'
    await app.call_tool('eda_schematic_page_manage', {'session': 's', 'project_id': 'p', 'document_id': 'd',
        'schematic_id': 'sch', 'action': 'title_block', 'show_title_block': False})
    p = calls[-1][1]['parameters']
    assert p['show_title_block'] is False and 'title_block_data' not in p


async def test_cleanup_plan_can_request_an_immediate_persistent_job(server):
    app, calls = server
    await app.call_tool('schematic_cleanup_plan', {'session': 's', 'project_id': 'p', 'document_id': 'd',
        'primitive_ids': ['marker'], 'mode': 'markers', 'as_job': True})
    operation, parameters = calls[-1]
    assert operation == 'schematic.cleanup.plan' and operation in Jobs.ALLOWED
    assert parameters['as_job'] is True and parameters['document_id'] == 'd'


async def test_schematic_replacement_uses_scoped_plan_and_apply_routes(server):
    app, calls = server
    scope = {'session': 's', 'project_id': 'p', 'document_id': 'd'}
    await app.call_tool('schematic_component_replace_plan', {**scope, 'primitive_id': 'r',
                        'library_uuid': 'l', 'device_uuid': 'target'})
    assert calls[-1][0] == 'schematic.component_replace.plan' and calls[-1][1]['device_uuid'] == 'target'
    await app.call_tool('schematic_component_replace_apply', {**scope, 'plan_id': 'plan'})
    assert calls[-1] == ('job.submit', {'operation': 'schematic.component_replace.apply',
                                       'parameters': {**scope, 'plan_id': 'plan'}})
    assert 'schematic.component_replace.apply' in Jobs.ALLOWED


async def test_symbol_inspect_and_crosspage_default_context_is_small(server):
    app, calls = server
    await app.call_tool('library_symbol_inspect', {'session': 's', 'library_uuid': 'lib', 'uuid': 'symbol'})
    assert calls[-1][1]['limit'] == 10
    await app.call_tool('schematic_project_query', {'index_id': 'index'})
    assert calls[-1][1]['limit'] == 10 and not calls[-1][1]['include_pins']


@pytest.mark.parametrize('operation,scope,expected_doc', [
    ('schematic.project_index', '', None), ('schematic.export', 'schematic', None),
    ('schematic.export', 'page', 'd'), ('cbb.plan', '', 'd'),
])
async def test_project_wide_scans_lock_all_pages_and_cbb_uses_target_project(tmp_path, operation, scope, expected_doc):
    from exiaor_eda_mcp.service import Service
    service = Service(Settings(tmp_path, 12345, 'offline'))
    service.extensions['s'] = {'version': '0.1.76', 'document': {'project_id': 'p', 'id': 'd'}}
    observed = []
    @asynccontextmanager
    async def coordinated(session, project, document, *args, **kwargs):
        observed.append((session, project, document)); yield
    service.coordinator.operation = coordinated
    service.activate_target = AsyncMock()
    service.workflows.check_target = AsyncMock(return_value={'documentType': 1})
    service._dispatch = AsyncMock(return_value={'state': 'test'})
    await service.dispatch(operation, {'session': 's', 'project_id': 'p', 'document_id': 'd', 'scope': scope, 'library_uuid': 'external-lib'})
    assert observed == [('s', 'p', expected_doc)]
    service.store.db.close()


@pytest.mark.parametrize('path', ['sch_ManufactureData.getExportDocumentFile', 'sch_ManufactureData.getBomFile', 'sch_ManufactureData.getNetlistFile'])
async def test_raw_schematic_export_rejects_pcb_before_host_export(tmp_path, path):
    from exiaor_eda_mcp.service import Service
    service = Service(Settings(tmp_path, 12345, 'offline'))
    service.workflows.check_target = AsyncMock(return_value={'documentType': 3})
    service.call = AsyncMock()
    with pytest.raises(ValueError, match='schematic page'):
        await service._dispatch('api.call', {'session': 's', 'project_id': 'p', 'document_id': 'pcb', 'path': path, 'args': []})
    service.call.assert_not_awaited()
    service.store.db.close()
