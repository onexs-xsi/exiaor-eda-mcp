"""Architectural contract guardrails for Phase 2 decoupling (domain MCP modules + declarative core RpcRouter)."""
from __future__ import annotations

import ast
from pathlib import Path
import re

from exiaor_eda_mcp import desktop_interaction, mcp_server
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.features import save_flags
from exiaor_eda_mcp.jobs import Jobs
from exiaor_eda_mcp.rpc_routes import CORE_ROUTES, core_job_operations
from exiaor_eda_mcp.schematic_dispatch import HANDLERS as SCHEMATIC_HANDLERS
from exiaor_eda_mcp.service import Service
from exiaor_eda_mcp.tool_directory import DOMAINS

SRC_DIR = Path(__file__).resolve().parents[1] / 'src' / 'exiaor_eda_mcp'

EXPECTED_CORE_DOMAIN_COUNTS = {
    'connection': 23,
    'api': 5,
    'selection': 14,
    'schematic': 24,
    'layout': 24,
    'review': 18,
    'pcb': 18,
    'library': 25,
    'jobs': 6,
    'data': 15,
    'recovery': 6,
}


def test_mcp_server_stays_slim_with_only_meta_tools():
    text = (SRC_DIR / 'mcp_server.py').read_text(encoding='utf-8')
    assert '@server.tool' not in text, 'mcp_server.py must register tools via ToolRegistrar, not @server.tool'
    registered = re.findall(r'@registrar\.tool\(', text)
    assert len(registered) == 2, f'mcp_server.py should define only exiaor_eda_mcp_tool_catalog & exiaor_eda_mcp_guidance, found {len(registered)}'
    assert len(text.splitlines()) <= 260


async def test_tool_directory_has_zero_hardcoded_tools_and_catalog_covers_all_domains(tmp_path):
    directory_text = (SRC_DIR / 'tool_directory.py').read_text(encoding='utf-8')
    for forbidden in ('GROUPS', 'pcb_snapshot', 'schematic_snapshot', 'library_plan',
                      'component_search', 'eda_sessions', 'python_execute', 'board_lab'):
        assert forbidden not in directory_text, f'tool_directory.py must not hardcode {forbidden}'

    config = Settings(tmp_path, 18767, 'offline')
    server = mcp_server.create_server(config)

    # Default OFF: 178 core tools, exact per-domain counts, zero 'other'
    tools_off = await server.list_tools()
    assert len(tools_off) == 178
    assert server._tool_domains['eprj3_review'] == 'review'
    assert server._tool_domains['eprj3_edit'] == 'review'
    assert server._tool_domains['eprj3_verify'] == 'review'
    assert server._tool_domains['eprj3_project'] == 'review'
    assert server._tool_domains['eprj3_audit'] == 'review'
    assert server._tool_domains['eprj3_create'] == 'review'
    assert server._tool_domains['eprj3_diff'] == 'review'
    assert all(tool.name in server._tool_domains for tool in tools_off)
    assert all(server._tool_domains[tool.name] in DOMAINS for tool in tools_off)

    catalog_off = (await server.call_tool('exiaor_eda_mcp_tool_catalog', {'domain': 'all', 'limit': 1})).structured_content
    counts_off = {row['id']: row['tools'] for row in catalog_off['domains']}
    assert counts_off == EXPECTED_CORE_DOMAIN_COUNTS
    assert sum(counts_off.values()) == 178

    # Experimental board_lab ON: 202 tools, pcb domain grows 18 -> 42, zero 'other'
    save_flags(tmp_path, {'board_lab': True})
    tools_on = await server.list_tools()
    assert len(tools_on) == 202
    assert all(tool.name in server._tool_domains for tool in tools_on)
    catalog_on = (await server.call_tool('exiaor_eda_mcp_tool_catalog', {'domain': 'all', 'limit': 1})).structured_content
    counts_on = {row['id']: row['tools'] for row in catalog_on['domains']}
    assert counts_on == {**EXPECTED_CORE_DOMAIN_COUNTS, 'pcb': 42}
    assert sum(counts_on.values()) == 202


def test_service_and_jobs_eliminate_inline_dispatch_and_hardcoded_whitelists(tmp_path):
    service_text = (SRC_DIR / 'service.py').read_text(encoding='utf-8')
    assert 'if operation ==' not in service_text, 'service.py must dispatch through RpcRouter, not inline operation chains'
    tree = ast.parse(service_text)
    dispatch_fn = next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == '_dispatch'
    )
    assert (dispatch_fn.end_lineno - dispatch_fn.lineno + 1) <= 10

    jobs_text = (SRC_DIR / 'jobs.py').read_text(encoding='utf-8')
    for forbidden in ('library.apply', 'library.device_update_apply', 'pcb.routing_plan',
                      'schematic.auto.plan', 'schematic.cleanup.plan', 'schematic.component_replace.plan'):
        assert forbidden not in jobs_text, f'jobs.py must not hardcode domain operation {forbidden}'

    assert Jobs.ALLOWED == core_job_operations()
    assert len(Jobs.ALLOWED) == 69

    service = Service(Settings(tmp_path, 18767, 'offline'))
    try:
        routes = service.rpc_router.routes()
        # Core routes + 45 board_lab routes
        assert not any(key.startswith(('update.shell.', 'pairing.')) or key == 'update.sync' for key in routes)
        assert len(CORE_ROUTES) >= 138
        assert len(routes) == len(CORE_ROUTES) + 45
        review_page = routes['board_lab.review_page']
        assert review_page.feature == 'board_lab' and review_page.scope == 'local'
        assert review_page.is_read and not review_page.job_capable
        assert 'board_lab.review_page' not in service.jobs.allowed
        assert len(service.jobs.allowed) == 72  # 69 core + 3 board_lab

        # Every schematic_dispatch handler is declaratively registered
        assert set(SCHEMATIC_HANDLERS) <= set(routes)

        # Scope, host block, activation, schematic requirement and bounded-plan contracts
        r = service.rpc_router
        for op in ('status', 'job.submit', 'features.set', 'lcsc.product', 'python.submit', 'drc.findings',
                   'schematic.auto.compare', 'board_lab.summaries', 'update.status', 'document.claim'):
            assert r.is_local(op), op
        for op in ('documents.list', 'design.review', 'recovery.plan', 'schematic.drc', 'library.apply', 'board_lab.mirror'):
            assert not r.is_local(op), op

        assert r.blocked_during_shell_maintenance('job.submit')
        assert r.blocked_during_shell_maintenance('python.submit')
        assert r.blocked_during_shell_maintenance('board_lab.submit')
        assert not r.blocked_during_shell_maintenance('status')

        assert r.allows_host_block('documents.list')
        assert r.allows_host_block('api.capabilities')
        assert not r.allows_host_block('documents.activate')

        for op in ('documents.list', 'documents.activate', 'documents.close', 'api.capabilities',
                   'component.inspect_instance', 'ui.recover_progress', 'recovery.plan',
                   'schematic.native_check', 'board_lab.mirror'):
            assert r.skip_auto_activate(op), op

        assert r.is_project_scope('documents.close', {})
        assert r.is_project_scope('pcb.local_npth.apply', {})
        assert r.is_project_scope('schematic.export', {'scope': 'schematic'})
        assert not r.is_project_scope('schematic.export', {'scope': 'page'})
        assert r.is_project_scope('schematic.cleanup.plan', {'mode': 'markers', 'anchor_moves': [{'primitive_id': 'x'}]})
        assert not r.is_project_scope('schematic.cleanup.plan', {'mode': 'markers'})
        assert r.is_project_scope('snapshot', {'kind': 'sch', 'semantic': True})
        assert not r.is_project_scope('snapshot', {'kind': 'sch', 'semantic': False})

        assert r.requires_schematic('schematic.auto.plan', {})
        assert r.requires_schematic('cbb.plan', {})
        assert r.requires_schematic('design.focus', {})
        assert r.requires_schematic('snapshot', {'kind': 'sch', 'semantic': True})
        assert not r.requires_schematic('snapshot', {'kind': 'pcb', 'semantic': True})
        assert not r.requires_schematic('schematic.drc', {})

        assert r.bounded_plan_operation('schematic.cleanup.plan', {}) == 'schematic.cleanup.plan'
        assert r.bounded_plan_operation('schematic.component_replace.plan', {}) == 'schematic.component_replace.plan'
        assert r.bounded_plan_operation('snapshot', {'kind': 'sch', 'semantic': True}) == 'schematic.semantic_snapshot'
        assert r.bounded_plan_operation('snapshot', {'kind': 'sch', 'semantic': False}) is None

        # Desktop interaction read classification derives from core + module routes
        for op in ('dashboard.state', 'backend.status', 'desktop.check_update', 'features.list',
                   'documents.list', 'schematic.native_check', 'job.status', 'artifact.slice',
                   'artifact.export', 'observability.query', 'board_lab.header'):
            assert desktop_interaction.is_read(op), op
    finally:
        service.store.db.close()
