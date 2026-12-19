"""Desktop UI page & collaboration plugin for the Board Lab vertical slice."""
from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

from ..desktop_plugins import DesktopPagePlugin
from .rpc import READ_OPERATIONS

NAVIGATE_FIELDS = ('board_net', 'board_ref', 'board_viewport_mm')


def _create_widget(window: Any):
    from ..desktop_board_lab import BoardLabPage
    reports = Path(__file__).resolve().parents[3] / 'reports'
    if getattr(sys, 'frozen', False):
        application = Path(sys.executable).resolve().parent
        distribution = application.parent.parent
        workspace_reports = distribution.parent / 'reports'
        reports = workspace_reports if distribution.name == 'dist' and workspace_reports.is_dir() else application / 'reports'
    window.board_lab_design_path = reports / 'board-lab-architecture-design.html'
    window.routing_report_path = reports / 'autorouting-frontier-report.html'
    page = BoardLabPage(
        lambda: window._open_doc_file(window.board_lab_design_path, '架构与界面设计稿'),
        lambda: window._open_doc_file(window.routing_report_path, '前沿技术评估报告'),
        lambda: {'workbench_id': window.workbench_id} if window._bridge_connected else {},
    )
    page.design_button.setVisible(window.board_lab_design_path.is_file())
    page.report_button.setVisible(window.routing_report_path.is_file())
    page.session_state = lambda: window.state
    page.request.connect(lambda op, params: window.perform(op, page.tag_request(op, params)))
    page.state_changed.connect(window._bump_ui_state)
    window.open_board_design_button = page.design_button
    window.open_routing_report_button = page.report_button
    return page


def _on_context_update(page: Any, available: bool, documents: list[dict]) -> None:
    page.update_context(available, documents)


def _handle_result(page: Any, operation: str, result: Any, parameters: dict) -> None:
    page.accept(operation, result, parameters)


def _handle_error(page: Any, operation: str, message: str, parameters: dict | None) -> None:
    if parameters:
        page.fail(message, operation, parameters)
    else:
        page.fail(message, operation)


def _handle_capture(page: Any, target: str, max_width: int):
    if target == 'board_canvas':
        return page.canvas.thumbnail(max_width)
    return None


def _handle_navigate(window: Any, page: Any, params: dict) -> str | None:
    board_view = {k: v for k, v in params.items() if k in NAVIGATE_FIELDS and v is not None}
    if not board_view:
        return None
    if window._collab_mode != 'follow' or params.get('expected_revision') != window._ui_revision:
        return '__revision_conflict__'
    page.navigate(board_view)
    return 'board_lab'


def _filter_proposal(window: Any, item: dict) -> bool:
    kind = item.get('kind')
    if kind in ('board_lab_native_write', 'board_lab_native_restore'):
        return item.get('workbench_id') == window.workbench_id
    if kind == 'board_lab_apply' and (item.get('payload') or {}).get('scope') == 'local_simulation':
        return item.get('workbench_id') == window.workbench_id
    return True


def _proposal_approve_label(item: dict) -> str | None:
    kind = item.get('kind')
    if kind == 'board_lab_native_restore':
        return '批准恢复整板'
    if kind == 'board_lab_native_write':
        return '批准并写回 PCB'
    if kind == 'board_lab_apply' and (item.get('payload') or {}).get('scope') == 'local_simulation':
        return '批准离线审阅'
    return None


def _coalesce_busy(window: Any, operation: str, parameters: dict) -> bool:
    from ..desktop_interaction import is_read
    if operation.startswith('board_lab.') and is_read(operation):
        pending = window._queued_plugin_reads.setdefault(operation, {})
        pending[parameters.get('studio_action') or 'page'] = dict(parameters)
        return True
    if (operation == 'board_lab.geometry'
            and window._workers[operation].parameters.get('preview')
            and not parameters.get('preview')):
        window._queued_plugin_reads.setdefault(operation, {})['approved_edit'] = dict(parameters)
        return True
    return False


def build_desktop_plugin() -> DesktopPagePlugin:
    return DesktopPagePlugin(
        page_key='board_lab',
        title='绘板实验室',
        subtitle='按规则摆放器件、布线，预览并比较本地方案，审阅后再决定是否写回。',
        icon='route',
        feature_key='board_lab',
        rpc_prefixes=('board_lab.',),
        read_operations=READ_OPERATIONS,
        use_scroll_area=False,
        create_widget=_create_widget,
        on_enter=lambda page: page.enter(),
        on_context_update=_on_context_update,
        ui_state=lambda page: page.ui_state(),
        handle_result=_handle_result,
        handle_error=_handle_error,
        handle_capture=_handle_capture,
        handle_navigate=_handle_navigate,
        filter_proposal=_filter_proposal,
        proposal_approve_label=_proposal_approve_label,
        coalesce_busy=_coalesce_busy,
        capture_targets=('board_canvas',),
        navigate_fields=NAVIGATE_FIELDS,
    )
