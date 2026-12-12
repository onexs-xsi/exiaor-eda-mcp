"""MCP entry points for standalone schematic DRC and saved native findings."""
from typing import Annotated, Any, Literal
from pydantic import Field
from mcp.types import ToolAnnotations
from .mcp_models import Offset


def register(registrar, settings, request):
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False)

    @registrar.tool(domain='review', annotations=read, structured_output=True)
    async def schematic_drc(session: str, document_id: str, project_id: str = '') -> dict[str, Any]:
        """Run native schematic DRC without manufacturing-netlist export. Returns a persistent job; inspect result state/detail_level, not just execution completion. V3 may supply counts only. Stores original evidence and document fingerprints; use drc_findings for available item details."""
        return await request(settings, 'job.submit', {'operation': 'schematic.drc', 'parameters': {
            'session': session, 'document_id': document_id, 'project_id': project_id}})

    @registrar.tool(domain='review', annotations=read, structured_output=True)
    async def drc_findings(artifact_id: str, severity: Literal['', 'fatal', 'error', 'warning', 'info', 'unknown'] = '',
                           error_type: str = '', object_id: str = '', net: str = '', offset: Offset = 0,
                           limit: Annotated[int, Field(strict=True, ge=1, le=50)] = 20) -> dict[str, Any]:
        """Page saved PCB/schematic native DRC findings with exact severity, rule/type, primitive ID and net filters. Retains native objects/primitives and sheet identities. Summary-only hosts have no itemized rows; zero returned rows do not imply zero violations. Stored evidence only."""
        return await request(settings, 'drc.findings', dict(artifact_id=artifact_id, severity=severity,
                             error_type=error_type, object_id=object_id, net=net, offset=offset, limit=limit))
