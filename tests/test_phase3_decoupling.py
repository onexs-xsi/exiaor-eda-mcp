"""Architectural contract guardrails for Phase 3 decoupling (desktop shell + slim workflow kernel)."""
from __future__ import annotations

from pathlib import Path

from exiaor_eda_mcp import desktop, rpc_routes_workflows
from exiaor_eda_mcp.document_recovery_workflows import DocumentRecoveryWorkflows
from exiaor_eda_mcp.netlabel_workflows import NetlabelWorkflows
from exiaor_eda_mcp.placement_workflows import PlacementWorkflows
from exiaor_eda_mcp.workflows import (
    DISPATCHED_WORKFLOW_OPERATIONS, MUTATION_WORKFLOW_OPERATIONS, READ_WORKFLOW_OPERATIONS,
    Workflows, decode_netlist, finite, plain,
)

SRC_DIR = Path(__file__).resolve().parents[1] / 'src' / 'exiaor_eda_mcp'


def test_desktop_shell_stays_slim_and_delegates_pages_and_collab():
    text = (SRC_DIR / 'desktop.py').read_text(encoding='utf-8')
    assert len(text.splitlines()) <= 1300, f'desktop.py regrew to {len(text.splitlines())} lines'
    for forbidden in (
        'def native_icon(', 'class CircuitMark(', 'class ServiceRequest(', 'def populate_table(',
        'def _overview_page(', 'def _workspace_page(', 'def _collaboration_page(', 'def _connection_page(',
        "if action == 'capture':", "if action == 'notify_navigation':",
    ):
        assert forbidden not in text, f'desktop.py should not inline {forbidden} after Phase 3 decoupling'

    for module_name in (
        'desktop_widgets', 'desktop_page_overview', 'desktop_page_documents',
        'desktop_page_tasks', 'desktop_page_connection', 'desktop_collab_host',
    ):
        assert (SRC_DIR / f'{module_name}.py').is_file()
        assert f'from .{module_name} import' in text, f'desktop.py must statically import {module_name} for PyInstaller'

    # Re-exported public helpers remain available on desktop module
    for attr in ('native_icon', 'CircuitMark', 'ServiceRequest', 'populate_table',
                 'document_rows', 'document_parameters', 'STATUS', 'ACTION_NAMES'):
        assert hasattr(desktop, attr)


def test_workflows_kernel_stays_slim_with_extracted_mixins_and_route_symmetry():
    text = (SRC_DIR / 'workflows.py').read_text(encoding='utf-8')
    assert len(text.splitlines()) <= 280, f'workflows.py regrew to {len(text.splitlines())} lines'
    for forbidden in (
        'async def component_place(', 'async def netlabel_place(', 'async def netlabel_modify(',
        'async def backup(', 'async def restore(', 'def inverse_supported_edits(',
    ):
        assert forbidden not in text, f'workflows.py should not inline {forbidden} after Phase 3 decoupling'

    for mixin in (DocumentRecoveryWorkflows, PlacementWorkflows, NetlabelWorkflows):
        assert issubclass(Workflows, mixin)
    for method_name in ('component_place', 'netlabel_place', 'netlabel_modify',
                        'backup', 'restore', 'document_backup', 'document_restore', 'inverse_supported_edits'):
        assert hasattr(Workflows, method_name)
    assert callable(finite) and callable(plain) and callable(decode_netlist)

    # Read/mutation workflow sets stay disjoint and 1-to-1 with rpc_routes_workflows
    assert not (READ_WORKFLOW_OPERATIONS & MUTATION_WORKFLOW_OPERATIONS)
    expected_ops = DISPATCHED_WORKFLOW_OPERATIONS | {'component.inspect_instance', 'component.search_more'}
    route_ops = {route.operation for route in rpc_routes_workflows.ROUTES}
    assert route_ops == expected_ops
