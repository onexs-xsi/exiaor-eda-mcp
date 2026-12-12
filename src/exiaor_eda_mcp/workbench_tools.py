"""Desktop workbench observability, navigation, screenshot capture and proposal MCP tools."""
import json
from typing import Annotated, Any, Literal
from pydantic import Field
from mcp.types import ToolAnnotations, TextContent, ImageContent


def register(registrar, settings, request):
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False)
    control = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def workbench_instances() -> dict[str, Any]:
        """List connected EXIAOR EDA desktop workbench windows, versions, sizes and collaboration modes."""
        return await request(settings, 'workbench.instances')

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def workbench_state(workbench_id: str | None = None, include_proposals: bool = True) -> dict[str, Any]:
        """Read the full observable UI state, active page, selections and pending proposals of a workbench window."""
        return await request(settings, 'workbench.state', {'workbench_id': workbench_id, 'include_proposals': include_proposals})

    @registrar.tool(domain='connection', annotations=read)
    async def workbench_capture(
        workbench_id: str | None = None,
        target: Literal['window', 'current_page', 'board_canvas'] = 'window',
        max_width: Annotated[int, Field(ge=320, le=2560)] = 1440,
    ) -> list[TextContent | ImageContent]:
        """Capture a live PNG screenshot of the EXIAOR EDA desktop workbench window or active page without stealing focus."""
        result = await request(settings, 'workbench.capture', {'workbench_id': workbench_id, 'target': target, 'max_width': max_width})
        return [
            TextContent(type='text', text=json.dumps({k: v for k, v in result.items() if k != 'base64'}, ensure_ascii=False)),
            ImageContent(type='image', data=result['base64'], mime_type=result['mime']),
        ]

    @registrar.tool(domain='connection', annotations=control, structured_output=True)
    async def workbench_navigate(
        page: Literal['overview', 'documents', 'tasks', 'connection', 'logs', 'mcp', 'board_lab'] | None = None,
        sidebar_collapsed: bool | None = None,
        note: Annotated[str, Field(max_length=240)] = '',
        workbench_id: str | None = None,
        expected_revision: int | None = None,
        board_net: str | None = None,
        board_ref: str | None = None,
        board_viewport_mm: tuple[float, float, float, float] | None = None,
    ) -> dict[str, Any]:
        """Collaboratively navigate or toggle the sidebar on the workbench, respecting silent/follow/manual_lock modes."""
        return await request(settings, 'workbench.navigate', {
            'page': page,
            'sidebar_collapsed': sidebar_collapsed,
            'note': note,
            'workbench_id': workbench_id,
            'expected_revision': expected_revision,
            'board_net': board_net, 'board_ref': board_ref, 'board_viewport_mm': board_viewport_mm,
        })

    @registrar.tool(domain='connection', annotations=control, structured_output=True)
    async def workbench_propose(
        title: Annotated[str, Field(min_length=1, max_length=120)],
        summary: Annotated[str, Field(min_length=1, max_length=600)],
        kind: Literal['eda_write', 'backend_action', 'board_lab_apply', 'review'] = 'review',
        plan_id: str | None = None,
        payload: dict[str, Any] | None = None,
        workbench_id: str | None = None,
    ) -> dict[str, Any]:
        """Submit a non-modal L2 collaboration proposal card to the workbench for explicit human approval."""
        return await request(settings, 'workbench.propose', {
            'title': title,
            'summary': summary,
            'kind': kind,
            'plan_id': plan_id,
            'payload': payload,
            'workbench_id': workbench_id,
        })
