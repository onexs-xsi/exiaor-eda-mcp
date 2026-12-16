"""Fixed official CLI queries, with no arbitrary CLI dispatch."""
import asyncio
from threading import Event
from typing import Annotated, Any, Literal
from mcp.types import ToolAnnotations
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field, StrictBool

from . import jlc_cli, responses
from .project_check import analyze_project
from .jlc_review import review_project
from .store import Store


def _bounded(directory, function, *args, **kwargs):
    try:
        result = function(*args, **kwargs)
    except jlc_cli.JlcCliError as exc:
        raise ToolError(f"{exc.code} · {exc}") from None
    if len(responses.serialized(result).encode('utf-8')) <= responses.DEFAULT_BUDGET:
        return result
    store = Store(directory)
    try:
        packed = responses.pack(store, result)
        for key in ('data_source', 'coverage', 'message', 'transport', 'alive', 'visible', 'excluded', 'active_document_id', 'review'):
            if key in result:
                packed[key] = result[key]
        return packed
    finally:
        store.db.close()


def register(registrar, settings, request):
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=False)

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def jlceda_cli_sessions(include_inactive: StrictBool = False) -> dict[str, Any]:
        """Diagnose JLCEDA Pro installation, bridge and live windows. Check state and message. By default only live visible windows are shown. Include inactive and hidden windows only for diagnosis."""
        return await asyncio.to_thread(_bounded, settings.directory, jlc_cli.session_report,
                                       include_inactive=include_inactive)

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def jlceda_cli_inspect(session_id: str, project_id: str | None = None,
                                 document_id: str | None = None) -> dict[str, Any]:
        """List schematics for an official CLI session. Specify both project and active page IDs for evidence. Keeps focus and never saves."""
        return await asyncio.to_thread(_bounded, settings.directory, jlc_cli.inspect_session,
                                       session_id, project_id, document_id)

    @registrar.tool(domain='review', structured_output=True, annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    async def eprj3_review(source: Annotated[str, Field(min_length=1, max_length=4096)],
                           report_dir: Annotated[str, Field(min_length=1, max_length=4096)] | None = None,
                           formats: Annotated[list[Literal['pdf', 'svg', 'png', 'bom', 'netlist']],
                                              Field(max_length=5)] | None = None) -> dict[str, Any]:
        """Review up to 16 saved pages in a temporary JLCEDA CLI renderer. No plugin needed. Use only an authorized local .eprj3. Optional native exports require a NEW report_dir outside the project. BOM and netlist cover a schematic copy, graphics cover one page. Does not prove connectivity."""
        cancel = Event()
        try:
            return await asyncio.to_thread(_bounded, settings.directory, review_project, source,
                                           report_dir=report_dir, formats=formats or (), cancel=cancel)
        finally:
            cancel.set()

    @registrar.tool(domain='review', annotations=read, structured_output=True)
    async def eprj3_check(source: Annotated[str, Field(min_length=1, max_length=4096)],
                          validate: bool = False,
                          min_pages: Annotated[int, Field(ge=1, le=10000)] = 1,
                          required_refs: Annotated[list[str], Field(max_length=64)] | None = None,
                          required_nets: Annotated[list[str], Field(max_length=64)] | None = None) -> dict[str, Any]:
        """Inspect saved .eprj3 on disk. validate adds official format checks (private stdio batch for multiple files). Check state and coverage; incomplete is not a pass. Labels do not prove connectivity. Use artifact_slice for large reports."""
        cancel = Event()
        try:
            return await asyncio.to_thread(_bounded, settings.directory, analyze_project, source,
                                           validate=validate, min_pages=min_pages, cancel=cancel,
                                           required_refs=required_refs or (), required_nets=required_nets or ())
        finally:
            cancel.set()
