"""End-to-end tests for opt-in experimental features (board_lab default OFF across UI, RPC and MCP)."""
import asyncio
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from exiaor_eda_mcp import mcp_server
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.features import FEATURES, load_flags, save_flags
from exiaor_eda_mcp.service import Service
from test_desktop import app, ui, settle


def test_feature_flags_default_off_and_atomic_persistence(tmp_path):
    assert load_flags(tmp_path) == {'board_lab': False}
    assert save_flags(tmp_path, {'board_lab': True}) == {'board_lab': True}
    assert load_flags(tmp_path) == {'board_lab': True}
    assert save_flags(tmp_path, {'board_lab': False}) == {'board_lab': False}

    with pytest.raises(ValueError, match='未知'):
        save_flags(tmp_path, {'nonexistent_feature': True})
    with pytest.raises(ValueError, match='布尔'):
        save_flags(tmp_path, {'board_lab': 'yes'})  # type: ignore[dict-item]


async def test_service_blocks_board_lab_rpcs_jobs_and_workbench_hooks_when_disabled(tmp_path):
    config = Settings(tmp_path, 18767, 'offline-token')
    service = Service(config)
    try:
        # Lazy initialization: BoardLabService is not constructed when disabled
        assert 'board_lab' not in service.module_state
        assert 'routing_experiments' not in service.module_state
        # Lazy schema: zero board_lab_* SQLite tables created when disabled
        tables = {row[0] for row in service.store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not any(name.startswith('board_lab_') for name in tables)

        status = await service.dispatch('status', {})
        assert status['experimental_features'] == {'board_lab': False}
        assert not any(op.startswith('board_lab.') for op in status['capabilities']['jobs'])

        # All affiliated RPCs, jobs, and workbench hooks are blocked
        with pytest.raises(ValueError, match='绘板实验室'):
            await service.dispatch('board_lab.summaries', {})
        with pytest.raises(ValueError, match='绘板实验室'):
            await service.dispatch('job.submit', {'operation': 'board_lab.mirror', 'parameters': {}})
        with pytest.raises(ValueError, match='绘板实验室'):
            await service.dispatch('workbench.navigate', {'page': 'board_lab'})
        with pytest.raises(ValueError, match='绘板实验室'):
            await service.dispatch('workbench.navigate', {'board_net': 'GND'})
        with pytest.raises(ValueError, match='绘板实验室'):
            await service.dispatch('workbench.capture', {'target': 'board_canvas'})
        with pytest.raises(ValueError, match='绘板实验室'):
            await service.dispatch('workbench.propose', {'kind': 'board_lab_apply', 'title': 't', 'summary': 's'})

        # Enabling via features.set immediately unlocks board_lab RPCs and job capability
        toggled = await service.dispatch('features.set', {'feature': 'board_lab', 'enabled': True})
        assert toggled['enabled'] is True
        assert toggled['flags'] == {'board_lab': True}
        listed = await service.dispatch('board_lab.summaries', {})
        assert listed['total'] == 0
        assert 'board_lab' in service.module_state
        tables_on = {row[0] for row in service.store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert len([name for name in tables_on if name.startswith('board_lab_')]) == 8

        status_on = await service.dispatch('status', {})
        assert status_on['experimental_features'] == {'board_lab': True}
        assert 'board_lab.mirror' in status_on['capabilities']['jobs']

        # Disabling via features.set tears down lazy service instances and blocks again
        off = await service.dispatch('features.set', {'feature': 'board_lab', 'enabled': False})
        assert off['enabled'] is False
        assert 'board_lab' not in service.module_state
        assert 'routing_experiments' not in service.module_state
        with pytest.raises(ValueError, match='绘板实验室'):
            await service.dispatch('board_lab.summaries', {})
    finally:
        service.store.db.close()


async def test_mcp_server_dynamically_hides_and_blocks_disabled_feature_tools_and_schemas(tmp_path, monkeypatch):
    calls = []

    async def fake_request(*args, **kwargs):
        calls.append((args[1], args[2] if len(args) > 2 else {}))
        return {'state': 'ok'}

    monkeypatch.setattr(mcp_server, 'transport_request', fake_request)
    config = Settings(tmp_path, 18767, 'offline-token')
    server = mcp_server.create_server(config)

    # Default OFF: zero board_lab_* tools in list_tools and exiaor_eda_mcp_tool_catalog
    tools_off = {t.name: t for t in await server.list_tools()}
    assert not any(name.startswith('board_lab_') for name in tools_off)
    assert 'features_set' not in tools_off

    nav_props_off = tools_off['workbench_navigate'].input_schema['properties']
    page_enum_off = next(b['enum'] for b in nav_props_off['page']['anyOf'] if 'enum' in b)
    assert 'board_lab' not in page_enum_off
    assert page_enum_off == ['overview', 'documents', 'tasks', 'connection', 'logs', 'mcp']
    assert not ({'board_net', 'board_ref', 'board_viewport_mm'} & set(nav_props_off))

    cap_enum_off = tools_off['workbench_capture'].input_schema['properties']['target']['enum']
    assert cap_enum_off == ['window', 'current_page']
    prop_enum_off = tools_off['workbench_propose'].input_schema['properties']['kind']['enum']
    assert 'board_lab_apply' not in prop_enum_off

    catalog_off = (await server.call_tool('exiaor_eda_mcp_tool_catalog', {'domain': 'pcb', 'limit': 10})).structured_content
    assert catalog_off['total'] == 18
    assert not any(item['name'].startswith('board_lab_') for item in catalog_off['items'])

    # Direct calls to disabled tools or disabled parameters fail immediately before transport
    with pytest.raises(ToolError, match='绘板实验室'):
        await server.call_tool('board_lab_library', {})
    with pytest.raises(ToolError, match='绘板实验室'):
        await server.call_tool('workbench_navigate', {'page': 'board_lab'})
    with pytest.raises(ToolError, match='绘板实验室'):
        await server.call_tool('workbench_capture', {'target': 'board_canvas'})
    with pytest.raises(ToolError, match='绘板实验室'):
        await server.call_tool('workbench_propose', {'title': 'x', 'summary': 'y', 'kind': 'board_lab_apply'})
    assert not calls

    # Python execution preflight also rejects disabled tools in allowed_tools
    service = Service(config)
    try:
        preflight = await service.dispatch('python.preflight', {
            'code': 'print(1)', 'allowed_tools': ['board_lab_library'], '_client': {'id': 'c1', 'name': 'test'},
        })
        assert preflight['state'] == 'rejected'
        assert 'board_lab_library' in preflight['reason']
    finally:
        service.store.db.close()

    # Toggling board_lab ON dynamically restores all 24 tools & full schemas without restarting server
    save_flags(tmp_path, {'board_lab': True})
    tools_on = {t.name: t for t in await server.list_tools()}
    board_tools = [name for name in tools_on if name.startswith('board_lab_')]
    assert len(board_tools) == 24
    assert len(tools_on) == len(tools_off) + 24

    nav_props_on = tools_on['workbench_navigate'].input_schema['properties']
    page_enum_on = next(b['enum'] for b in nav_props_on['page']['anyOf'] if 'enum' in b)
    assert 'board_lab' in page_enum_on
    assert {'board_net', 'board_ref', 'board_viewport_mm'} <= set(nav_props_on)
    assert 'board_canvas' in tools_on['workbench_capture'].input_schema['properties']['target']['enum']
    assert 'board_lab_apply' in tools_on['workbench_propose'].input_schema['properties']['kind']['enum']

    catalog_on = (await server.call_tool('exiaor_eda_mcp_tool_catalog', {'domain': 'pcb', 'limit': 10})).structured_content
    assert catalog_on['total'] == 42

    res = await server.call_tool('board_lab_library', {})
    assert not res.is_error
    assert calls[-1][0] == 'board_lab.summaries'


def test_desktop_experimental_switch_hides_and_lazily_mounts_board_lab(ui, app):
    window, service = ui
    assert window.experimental_button.isVisible()
    assert window.experimental_button.text() == '实验性功能'
    assert window.experimental_button.property('experimentalActive') is False
    assert not window.navigation[6].isVisible()
    assert window.board_lab_page is None
    assert window.snapshot_ui_state()['visible_pages'] == ['overview', 'documents', 'tasks', 'connection', 'logs', 'mcp']
    assert window.snapshot_ui_state()['board_lab'] is None

    # Attempting to navigate to disabled board_lab is blocked cleanly
    window.navigate(6)
    assert window.pages.currentIndex() == 0
    assert window.board_lab_page is None

    # Open experimental dialog from sidebar button & enable board_lab (offline path when not loaded or mocked RPC)
    async def request_with_features(settings, operation, parameters, *, client):
        if operation == 'features.set':
            flags = save_flags(settings.directory, {parameters['feature']: parameters['enabled']})
            service.state['feature_flags'] = flags
            return {'feature': parameters['feature'], 'enabled': parameters['enabled'], 'flags': flags, 'mcp_note': '已同步'}
        return await service.handle(settings, operation, parameters, client=client)

    window.request_fn = request_with_features
    window.refresh()
    settle(window)

    window.experimental_button.click()
    app.processEvents()
    dialog = window._experimental_dialog
    assert dialog is not None and dialog.isVisible()
    toggle = dialog._toggles['board_lab']
    assert not toggle.isChecked()

    toggle.click()
    settle(window)
    assert window.is_feature_enabled('board_lab') is True
    assert window.navigation[6].isVisible()
    assert window.board_lab_page is not None
    assert window.experimental_button.text() == '实验性功能 (1)'
    assert window.experimental_button.property('experimentalActive') is True

    # Navigate to board_lab, then turn it OFF -> smoothly returns to overview and hides nav
    window.navigate(6)
    assert window.pages.currentIndex() == 6
    toggle.click()
    settle(window)
    assert window.is_feature_enabled('board_lab') is False
    assert not window.navigation[6].isVisible()
    assert window.pages.currentIndex() == 0
    assert window.experimental_button.text() == '实验性功能'

    # Collapsed sidebar displays flask icon + tooltip for experimental button
    window.toggle_sidebar(True)
    assert window.experimental_button.text() == ''
    assert not window.experimental_button.icon().isNull()
    assert '实验性功能' in window.experimental_button.toolTip()
    window.toggle_sidebar(False)
    assert window.experimental_button.text() == '实验性功能'
    dialog.close()


def test_phase1_capability_slice_decoupling_guardrails(tmp_path):
    """Verify board_lab is registered through kernel registries with zero hardcoded leakage in core hubs."""
    from pathlib import Path
    from exiaor_eda_mcp.jobs import Jobs
    from exiaor_eda_mcp.tool_directory import DOMAINS

    src = Path(__file__).resolve().parents[1] / 'src' / 'exiaor_eda_mcp'
    for filename in ('store.py', 'jobs.py', 'tool_directory.py', 'workbench_registry.py', 'desktop_interaction.py'):
        text = (src / filename).read_text(encoding='utf-8')
        assert 'board_lab' not in text, f'{filename} must not hardcode board_lab after Phase 1 decoupling'

    assert not any('board_lab' in op for op in Jobs.ALLOWED)
    assert 'pcb' in DOMAINS

    service = Service(Settings(tmp_path, 18767, 'offline'))
    try:
        assert len(service.rpc_router.routes()) >= 44
        assert {'board_lab.mirror', 'board_lab.writeback.apply', 'board_lab.writeback.restore'} <= service.jobs.allowed
        assert service.rpc_router.is_local('board_lab.summaries')
        assert not service.rpc_router.is_local('board_lab.mirror')
        assert service.rpc_router.skip_auto_activate('board_lab.mirror')
        assert service.rpc_router.blocked_during_shell_maintenance('board_lab.submit')
    finally:
        service.store.db.close()
