"""Fixed official CLI queries, with no arbitrary CLI dispatch."""
import asyncio
import hashlib
import json
import secrets
from time import monotonic
from threading import Event
from typing import Annotated, Any, Literal
from mcp.types import ElicitRequest, ElicitRequestFormParams, ElicitResult, InputRequiredResult, ToolAnnotations
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field, StrictBool
from mcp.server.mcpserver import Context

from . import local_project_access as access

from . import jlc_cli, project_assets, project_delivery, project_edit, responses
from .mcp_models import payload
from .schematic_design import Circuit, compile_design
from .project_check import analyze_project
from .jlc_review import review_project
from .store import Store


OpenDecision = Annotated[Literal['user_requested', 'user_confirmed'] | None, Field(
    description="First warn that a local open can change all online EDA windows to half-offline. "
    "Use user_requested only for an explicit request to OPEN these exact targets, without asking again. "
    "Otherwise ask first and use user_confirmed only after consent. No implicit local fallback.")]
FileDecision = Annotated[Literal['user_selected', 'user_confirmed'] | None, Field(
    description="Disk only. The user must name or approve every input path. Never scan for projects.")]


class _Consent(BaseModel):
    allow: bool = Field(title="允许本次打开指定的本地工程副本", default=False)


def _selected(decision):
    if decision not in ('user_selected', 'user_confirmed'):
        raise ToolError('local_files_required · 请用户指定或确认每一个本地文件或工程目录。未读取磁盘工程。')


def _form_round(ctx, operation, paths, message):
    # A client without a reverse channel returns the answer in the next call.
    # Keep no filenames in the pending table. Consume the challenge even on a mismatch.
    pending = ctx.mcp_server.local_open_prompts
    digest = hashlib.sha256(json.dumps([operation, *paths]).encode()).digest()
    if ctx.request_state is not None or ctx.input_responses is not None:
        entry = pending.pop(ctx.request_state, None)
        response = (ctx.input_responses or {}).get('local_open')
        if (not entry or entry[0] != digest or entry[1] < monotonic()
                or not isinstance(response, ElicitResult) or response.action != 'accept'
                or (response.content or {}).get('allow') is not True):
            raise ToolError('local_open_declined · 许可缺失、已取消或目标发生变化。请勿自动重试。')
        return 'user_confirmed'
    while len(pending) >= 64:
        pending.pop(next(iter(pending)))
    state = secrets.token_urlsafe(32)
    pending[state] = (digest, monotonic() + 300)
    schema = _Consent.model_json_schema()
    schema.pop('title', None)
    prompt = ElicitRequest(params=ElicitRequestFormParams(message=message, requested_schema=schema))
    return InputRequiredResult(input_requests={'local_open': prompt}, request_state=state)


async def _authorize(ctx, decision, operation, *paths):
    try:
        capabilities = ctx.session.client_capabilities
    except ValueError:  # Direct/in-process callers have no MCP session.
        capabilities = None
    if decision in ('user_requested', 'user_confirmed'):
        if getattr(ctx, 'request_state', None) is not None or getattr(ctx, 'input_responses', None) is not None:
            raise ToolError('local_open_declined · 不能在回复表单时替换授权方式。')
        if capabilities is not None:
            await ctx.info(access.NOTICE)
        return decision
    elicitation = getattr(capabilities, 'elicitation', None)
    if elicitation is None or (elicitation.form is None and elicitation.url is not None):
        raise ToolError('local_open_required · ' + access.ASK)
    message = access.NOTICE + ' 允许本次 ' + operation + ' 打开以下目标的本地副本吗？ ' + json.dumps(paths, ensure_ascii=False)
    if not ctx.session.can_send_request:
        return _form_round(ctx, operation, paths, message)
    consent = await ctx.elicit(message, _Consent)
    if consent.action != 'accept' or not consent.data or consent.data.allow is not True:
        raise ToolError('local_open_declined · 未获同意，已停止。请勿自动重试。')
    return 'user_confirmed'


def _bounded(directory, function, *args, **kwargs):
    try:
        result = function(*args, **kwargs)
    except jlc_cli.JlcCliError as exc:
        raise ToolError(f"{exc.code} · {exc}") from None
    except project_edit.CopyError as exc:
        raise ToolError(str(exc)) from None
    if len(responses.serialized(result).encode('utf-8')) <= responses.DEFAULT_BUDGET:
        return result
    store = Store(directory)
    try:
        packed = responses.pack(store, result)
        for key in ('data_source', 'coverage', 'message', 'transport', 'alive', 'visible', 'excluded', 'active_document_id', 'review'):
            if key in result:
                packed[key] = result[key]
        if function in (project_edit.edit,project_delivery.deliver):
            # Keep retrieval and handoff possible even when the plan exceeds the response budget.
            for key in ('reason', 'document_id', 'review_token', 'output', 'output_fingerprint', 'verified_page_sha256',
                        'source_unchanged', 'private_window_closed', 'receipt_sha256', 'source_fingerprint',
                        'net_display_review', 'topology_review_required', 'layout_review_required', 'label_review_required', 'native_verified',
                        'source_manifest_sha256', 'output_manifest_sha256', 'private_windows_closed', 'receipt'):
                if key in result:
                    packed[key] = result[key]
        return packed
    finally:
        store.db.close()


def register(registrar, settings, request):
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False, openWorldHint=False)

    @registrar.tool(domain='review', annotations=read, structured_output=True)
    async def eprj3_design(circuit: Circuit) -> dict[str, Any]:
        """Draft changes for new blank sheets from exact component_inspect results keyed by supplier ID.
        Use schematic_id, pages[{document_id,parts:[{ref,supplier}]}], nets[{name,kind,ends}], optional
        NC pins and nominal rules. No writes. Review unassigned pins, calculations and estimated layout.
        Pass only changes to eprj3_project for native verification. Retrieve large drafts via artifact_slice."""
        return await asyncio.to_thread(_bounded, settings.directory, compile_design, payload(circuit))

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def jlceda_cli_sessions(include_inactive: StrictBool = False) -> dict[str, Any]:
        """Find only visible, user-opened JLCEDA windows. Hidden, CLI-created and closed windows are private."""
        if include_inactive:
            raise ToolError("只允许查询用户已打开的可见窗口。")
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
    async def eprj3_review(ctx: Context,
        source: Annotated[str, Field(min_length=1, max_length=4096)],
        report_dir: Annotated[str, Field(min_length=1, max_length=4096)] | None = None,
        formats: Annotated[list[Literal['pdf', 'svg', 'png', 'bom', 'netlist']],
                                 Field(max_length=5)] | None = None,
        local_open: OpenDecision = None,
    ) -> dict[str, Any] | InputRequiredResult:
        """Local open can change ALL windows to half-offline. Warn first. Ask unless explicitly requested.
        Review up to 16 saved pages in a temporary JLCEDA CLI renderer. No plugin needed. Use only an authorized local .eprj3. Optional native exports require a NEW report_dir outside the project. BOM and netlist cover a schematic copy, graphics cover one page. Does not prove connectivity."""
        decision = await _authorize(ctx, local_open, 'eprj3_review', source)
        if isinstance(decision, InputRequiredResult):
            return decision
        cancel = Event()
        try:
            return await asyncio.to_thread(access.run_native, decision, _bounded, settings.directory, review_project, source,
                                           report_dir=report_dir, formats=formats or (), cancel=cancel)
        finally:
            cancel.set()

    @registrar.tool(domain='review', annotations=read, structured_output=True)
    async def eprj3_check(
        source: Annotated[str, Field(min_length=1, max_length=4096)],
        validate: bool = False,
        min_pages: Annotated[int, Field(ge=1, le=10000)] = 1,
        required_refs: Annotated[list[str], Field(max_length=64)] | None = None,
        required_nets: Annotated[list[str], Field(max_length=64)] | None = None,
        local_files: FileDecision = None,
    ) -> dict[str, Any]:
        """Inspect saved .eprj3 on disk. validate adds official format checks (private stdio batch for multiple files). Check state and coverage; incomplete is not a pass. Labels do not prove connectivity. Use artifact_slice for large reports."""
        _selected(local_files)
        cancel = Event()
        try:
            return await asyncio.to_thread(_bounded, settings.directory, analyze_project, source,
                                           validate=validate, min_pages=min_pages, cancel=cancel,
                                           required_refs=required_refs or (), required_nets=required_nets or ())
        finally:
            cancel.set()

    @registrar.tool(domain='review', structured_output=True, annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    async def eprj3_edit(ctx: Context,
        source: Annotated[str, Field(min_length=1, max_length=4096)],
        document_id: Annotated[str, Field(min_length=1, max_length=128)],
        edit: project_edit.EditRequest | None = None,
        expected_source_fingerprint: Annotated[str, Field(pattern='^[0-9a-f]{64}$')] | None = None,
        review_token: Annotated[str, Field(pattern='^[0-9a-f]{64}$')] | None = None,
        output_dir: Annotated[str, Field(min_length=1, max_length=4096)] | None = None,
        allow_remove: StrictBool = False,
        allow_connectivity_change: StrictBool = False,
        local_open: OpenDecision = None,
    ) -> dict[str, Any] | InputRequiredResult:
        """Local open can change ALL windows to half-offline. Warn first. Ask unless explicitly requested.
        Inspect or edit a private schematic-only copy of a trusted local .eprj3, up to 16 saved pages.
        Use a page ID from eprj3_check. Omit edit to inspect. Supply edit to preview one operation (native
        10mil units, Y up). Review the entire plan via artifact_slice if needed. Only after approval resend
        the same edit with review_token and a NEW output_dir outside the source. Explicitly approve removal
        or connectivity changes with the corresponding flag. Check verified_persistence, output and receipt.json.
        Use module.steps for 1..12 ordered operations including graphics, transform, annotation, wire and remove.
        Preview runs native actions on a disposable copy. Inspect plan.electrical, plan.after and
        layout_review_required. Connect, markers and no_connect require allow_connectivity_change on apply.
        For subsequent edits pass the last output as source and output_fingerprint as expected_source_fingerprint.
        Inspect net_display_review counts against plan/readback net_visibility_differences if present.
        The original project stays untouched. No PCB, attachments, settings or unsaved changes are copied."""
        decision = await _authorize(ctx, local_open, 'eprj3_edit', source)
        if isinstance(decision, InputRequiredResult):
            return decision
        cancel = Event()
        try:
            return await asyncio.to_thread(access.run_native, decision,
                _bounded, settings.directory, project_edit.edit, settings.directory, source, document_id,
                data=payload(edit) if edit is not None else None, token=review_token, output=output_dir,
                allow_remove=allow_remove, allow_connectivity=allow_connectivity_change, cancel=cancel,
                expected_source_fingerprint=expected_source_fingerprint)
        finally:
            cancel.set()


    @registrar.tool(domain='review', structured_output=True, annotations=read)
    async def eprj3_verify(
        source: Annotated[str, Field(min_length=1, max_length=4096)],
        copy: Annotated[str, Field(min_length=1, max_length=4096)],
        expected_receipt_sha256: Annotated[str, Field(pattern='^[0-9a-f]{64}$')] | None = None,
        local_files: FileDecision = None,
    ) -> dict[str, Any]:
        """Compare the original saved source, exported schematic copy and its receipt.json without opening EDA.
        Pass the independent receipt_sha256 from eprj3_edit when available. A consistent result confirms
        file agreement only. It does not authenticate the author, rerun native checks or assess electrical rules."""
        _selected(local_files)
        return await asyncio.to_thread(_bounded, settings.directory, project_edit.verify, source, copy,
                                       expected_receipt_sha256)

    @registrar.tool(domain='review', structured_output=True, annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    async def eprj3_diff(ctx: Context,
        source: Annotated[str, Field(min_length=1, max_length=4096)],
        copy: Annotated[str, Field(min_length=1, max_length=4096)],
        local_open: OpenDecision = None,
    ) -> dict[str, Any] | InputRequiredResult:
        """Local open can change ALL windows to half-offline. Warn first. Ask unless explicitly requested.
        Compare native manufacturing pins of every schematic in two trusted saved folder projects.
        Each export uses a disposable private window. Compare by schematic UUID, reference and pin.
        Inspect excluded parts, component instance changes and unmatched groups. Does not check ERC."""
        from .project_net_diff import diff
        decision = await _authorize(ctx, local_open, 'eprj3_diff', source, copy)
        if isinstance(decision, InputRequiredResult):
            return decision
        cancel = Event()
        try:
            return await asyncio.to_thread(access.run_native, decision, _bounded, settings.directory, diff, source, copy, cancel=cancel)
        finally:
            cancel.set()

    @registrar.tool(domain='review', structured_output=True, annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    async def eprj3_create(ctx: Context,
        output_dir: Annotated[str, Field(min_length=1, max_length=4096)],
        name: str, schematic: str, pages: Annotated[list[str], Field(min_length=1, max_length=16)],
        local_open: OpenDecision = None,
    ) -> dict[str, Any] | InputRequiredResult:
        """Local open can change ALL windows to half-offline. Warn first. Ask unless explicitly requested.
        Create a new local project in an absent directory. Supply ordered, distinct blank page titles.
        Verify inventory and order in a private official CLI window. Use returned IDs for editing."""
        from .project_pages import create
        decision = await _authorize(ctx, local_open, 'eprj3_create', output_dir)
        if isinstance(decision, InputRequiredResult):
            return decision
        cancel = Event()
        try:
            return await asyncio.to_thread(access.run_native, decision, _bounded, settings.directory, create, settings.directory,
                                           output_dir, name, schematic, pages, cancel=cancel)
        finally:
            cancel.set()

    @registrar.tool(domain='review', structured_output=True, annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True))
    async def eprj3_project(ctx: Context,
        source: Annotated[str, Field(min_length=1, max_length=4096)], changes: project_delivery.Request,
        expected_source_manifest_sha256: Annotated[str, Field(pattern='^[0-9a-f]{64}$')] | None = None,
        review_token: Annotated[str, Field(pattern='^[0-9a-f]{64}$')] | None = None,
        output_dir: Annotated[str, Field(min_length=1, max_length=4096)] | None = None,
        allow_remove: StrictBool = False, allow_connectivity_change: StrictBool = False,
        local_open: OpenDecision = None,
    ) -> dict[str, Any] | InputRequiredResult:
        """Local open can change ALL windows to half-offline. Warn first. Ask unless explicitly requested.
        Review or deliver a complete trusted local folder. Includes ALL files. Use a dedicated project.
        Supply changes={} for an unedited delivery. Optional layout lists the final page order of one schematic.
        List existing document IDs, new titles, explicit remove_ids and optional default_page title.
        Ordered edits may revisit a document_id or new_page title (12 steps per page, 24 total). Preview executes on temporary
        copies. Inspect all files, steps, pins, PDF evidence and approvals via artifact_slice if needed. After
        approval resend the same changes with review_token, NEW output_dir and the exact plan.approvals flags.
        Use eprj3_audit on output_dir with the independent receipt_sha256. Optional checks: schematic_id, pins {ref.pin: net}, devices {ref:
        {supplier, footprint, pin_names}}, exact, native_drc (report or clean). Mismatches block delivery."""
        decision = await _authorize(ctx, local_open, 'eprj3_project', source)
        if isinstance(decision, InputRequiredResult):
            return decision
        cancel = Event()
        try:
            return await asyncio.to_thread(access.run_native, decision,
                _bounded, settings.directory, project_delivery.deliver, settings.directory, source, payload(changes),
                token=review_token, output=output_dir, allow_remove=allow_remove, allow_connectivity=allow_connectivity_change,
                expected_source_manifest_sha256=expected_source_manifest_sha256, cancel=cancel)
        finally:
            cancel.set()

    @registrar.tool(domain='review', annotations=read, structured_output=True)
    async def eprj3_audit(
        package: Annotated[str, Field(min_length=1, max_length=4096)],
        expected_receipt_sha256: Annotated[str, Field(pattern='^[0-9a-f]{64}$')] | None = None,
        source: Annotated[str, Field(min_length=1, max_length=4096)] | None = None,
        local_files: FileDecision = None,
    ) -> dict[str, Any]:
        """Compare a delivery directory against its manifest offline. Pin receipt_sha256 independently.
        Optionally supply the original project to check its assets and the exact change list too."""
        _selected(local_files)
        return await asyncio.to_thread(_bounded, settings.directory, project_assets.audit, package,
                                       expected_receipt_sha256, source=source)
