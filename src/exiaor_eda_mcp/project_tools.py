"""Read-only alternatives to the paired extension, with no arbitrary CLI dispatch."""
import asyncio
from typing import Annotated, Any
from mcp.types import ToolAnnotations
from pydantic import Field

from . import jlc_cli, responses
from .project_check import analyze_project
from .store import Store


def _bounded(directory, function, *args, **kwargs):
    result = function(*args, **kwargs)
    if len(responses.serialized(result).encode('utf-8')) <= responses.DEFAULT_BUDGET:
        return result
    store = Store(directory)
    try:
        return responses.pack(store, result)
    finally:
        store.db.close()


def register(registrar, settings, request):
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=False)

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def jlceda_cli_sessions() -> dict[str, Any]:
        """List local JLCEDA Pro official CLI sessions. IDs are distinct from EXIAOR plugin sessions."""
        return await asyncio.to_thread(_bounded, settings.directory, jlc_cli.list_sessions)

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def jlceda_cli_inspect(session_id: str, project_id: str | None = None,
                                 document_id: str | None = None) -> dict[str, Any]:
        """List schematics for an explicit official CLI session. Specify both project and active page IDs for source evidence. Does not change focus or save."""
        return await asyncio.to_thread(_bounded, settings.directory, jlc_cli.inspect_session,
                                       session_id, project_id, document_id)

    @registrar.tool(domain='review', annotations=read, structured_output=True)
    async def eprj3_check(source: Annotated[str, Field(min_length=1, max_length=4096)],
                          validate: bool = False,
                          min_pages: Annotated[int, Field(ge=1, le=10000)] = 1,
                          required_refs: Annotated[list[str], Field(max_length=64)] | None = None,
                          required_nets: Annotated[list[str], Field(max_length=64)] | None = None) -> dict[str, Any]:
        """Inspect a user-specified local .eprj3 file or single-project folder. Check pages, designators and net labels; validate adds official CLI format checks. Never infer electrical connectivity. Large inventories use artifact_slice."""
        return await asyncio.to_thread(_bounded, settings.directory, analyze_project, source,
                                       validate=validate, min_pages=min_pages,
                                       required_refs=required_refs or (), required_nets=required_nets or ())
