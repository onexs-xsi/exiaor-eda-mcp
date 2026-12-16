"""Slim MCP server kernel delegating tool registration to domain modules and capability slices."""
from typing import Annotated, Any, Literal
from pydantic import Field

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import __version__
from .config import settings
from .connection import connected_request as transport_request
from .mcp_models import SmallLimit, Offset
from .tool_directory import Domain
from .symbol_design import GUIDANCE as SYMBOL_DESIGN_GUIDANCE


async def request(*args, **kwargs):
    try:
        operation = args[1] if len(args) > 1 else kwargs.get('operation')
        # These tools consume the image internally and return native ImageContent.
        if operation not in {'visual.image', 'pcb.image', 'library.preview', 'workbench.capture'}:
            from .responses import DEFAULT_BUDGET
            kwargs.setdefault('response_budget_bytes', DEFAULT_BUDGET)
        return await transport_request(*args, **kwargs)
    except (RuntimeError, OSError, TimeoutError) as error:
        raise ToolError(str(error) or type(error).__name__) from error


CLI_GUIDANCE = """Use the official JLCEDA Pro CLI for live editor actions.
1. Saved local .eprj3 inventory or rules: eprj3_check. Set validate=true for official format checks.
   Check state and coverage. An incomplete check cannot pass. Disk data excludes unsaved changes.
2. Native comparison or exports of a trusted saved schematic: eprj3_review on a temporary copy.
   Only request formats for explicit exports with a new report_dir outside the project.
   Graphics are per page. BOM and netlist are per schematic. The netlist identifies the copy.
3. Live schematic tree or active page evidence: jlceda_cli_sessions then jlceda_cli_inspect.
   Use an explicit alive CLI session_id. For page evidence also pass project_id and document_id.
4. For live actions and selection use eda_sessions then eda_documents. Choose an explicit visible
   session, project and document. Never choose a target by title.
   If a target is missing or ambiguous, stop. Never silently substitute disk for live state, switch
   windows or retry an uncertain operation through another channel.
5. To check persistence of an edited local schematic, keep only that editable tab open.
   Hold eda_document_claim through completion and prevent manual edits. Use the post-edit
   schematic_snapshot(include_semantics=False) fingerprint with schematic_save_reopen_verify.
   After a patched schematic_text_patch step, also pass its job_id as text_patch_job_id.
   Inspect engineering_job_status for result.persistence_verified and, for linked edits,
   result.edit_receipt_verified. Embedded device checks require saved local definitions."""

INSTRUCTIONS = '''EXIAOR controls JLCEDA Pro from Codex. Read otool_guidance(topic="cli") for source selection.
Use eprj3_check or eprj3_review for a saved local folder project. For the active schematic, use jlceda_cli_sessions then jlceda_cli_inspect.
Use eda_sessions to select a visible CLI window and an explicit project and document.
Read an engineering snapshot and rules before planning changes. Snapshots and artifacts persist outside the conversation.
Schematic readability is required in addition to electrical correctness. Use schematic_visual_review to measure
symbol/text/wire/pin conflicts, and schematic_view_image to inspect the actual viewport with vision.
Use schematic_text_plan/apply for bounded text avoidance. Never report layout complete with collisions,
unmeasured objects or missing visual review. A geometry SVG is a diagnostic view, not a native EDA rendering.
Use schematic_port_layout_plan/apply for measured net-port orientation and attached Names; it preserves
electrical anchors and direction. Review wire_through_port/detached_port_name findings and ambiguous approaches.
For a key device and its simple peripherals, use the circuit workflow with
`wiring_policy={mode:"local_first",blocks:[{id,anchor,members}],boundary_nets:[...]}`.
Block-level physical wiring checks apply only when mode="local_first" AND blocks are declared. The existing mode="explicit" skips those block checks; all modes still validate pin/net intent, body crossings and shorts between different nets.
Before local wiring, inspect `layout_hints` from parts/refine: two-pin peripherals should align with
the connected anchor pin, resistors should follow its escape axis, and routes should avoid detours.
`circuit.apply` wiring returns `needs_layout_review` only for local_first with declared blocks and unresolved hints, unless accept_layout_warnings=true. Accepting layout hints never bypasses short-circuit or pin/net validation.
Refine placement first; use `accept_layout_warnings: true` only for a reviewed intentional exception.
Signal markers in netlabel_place require an explicitly declared boundary net (`scope:"boundary"`); power/ground markers may use local scope.
Do not replace a local resistor/capacitor/diode/MOS network with one-pin signal ports merely to reduce calls.
Moving connected devices requires planning wires together; use schematic_connected_plan/apply with routing="chains" to reuse measured escape lanes and simplify complete terminal-to-junction paths, or the default "tails" to preserve old bends. For rotation, mirror or verified save/reopen use schematic_component_transform_plan/apply with a live lease and exclusive editor control. Text-only layout never moves electrical anchors.
Use schematic_block_layout_plan for explicit {id,anchor,members} groups of up to 20 existing parts, including already wired anchors. Review its cost/geometry preview; apply with schematic_connected_apply. A bounded search can return no_improvement.
Use schematic_cleanup_plan/apply for explicit targets: mode="markers" supports both netflags and netports, outward body_sides and strictly centered horizontal Names. Optional explicit anchor_moves extend/shorten one straight leaf wire while verifying unchanged contacts; junctions are rejected. Without anchor_moves every electrical anchor stays fixed. mode="labels" centers Names without rotating bodies and aligns wire NET text (0/90 degrees); it rejects body_sides instead of ignoring it. mode="text" handles collision avoidance, mode="ports" orients netports only. All retain the 0.1 inch font floor. Resolve off-axis/wrong-side Name findings and blocked geometry before acceptance.
Use schematic_export for scoped BOM/netlist/PDF/SVG/PNG files, eda_schematic_page_manage for copy/rename/title-block changes.
Circuit plans default to network_expression="ports_only": no wire.label or flag style is accepted. New network markers, including power/GND, default to real net ports; direction is IN/OUT/BI. Only an explicit user request may use network_expression="explicit_labels" and style="flag". The standalone netlabel_place name is historical: it now creates ports by default for every kind; kind does not choose the graphic. For marker cleanup under a ports-only project, pass network_expression="ports_only"; the saved plan audits native NET display and actual marker types after source handoff and saving. It never clears names, silently adds ports or accepts visibility drift. An independent Attribute getter and complete editor-source readback do not prove close/reopen persistence; inspect persistence_verified and verify reopened source and native images.
Use schematic_project_index/query for all pages in one schematic, preserving multi-unit ownership. Bus member names do not prove bus-tap connectivity. Use schematic_cbb_search/inspect/plan/apply for explicit reusable module identity and guarded placement.
schematic_layout_plan/apply pack measured envelopes of unconnected ordinary devices in an explicit region.
Connected or locked devices remain fixed; partial layout plans cannot be applied. Inspect the preview first.
Long calculations return a job ID; query or wait for that job, and apply its plan only to the unchanged document.
Report partial work, missing rules, unsupported APIs and failed validation honestly. Never equate a returned plan with a verified PCB.
Use api_catalog/api_search for official signatures and eda_api_capabilities to check function presence in the connected host.
Presence does not prove behavior or permissions. API calls may have side effects; pass document_id and allow_write explicitly for changes.
On the current V4 host, Attribute.modify fontSize is in inches; Attribute getters return 10mil drawing units. Style/refinement tools convert at these boundaries.
Schematic component attributes, network names and free text default to and have a minimum of 0.1 inch (10 drawing units); positive smaller requests are clamped, larger sizes retained. New instances normalize inherited labels. Position/content-only edits preserve existing fonts; no automatic whole-page migration. This policy excludes symbol pin text and PCB silk. Raw API callers must supply correct units and verify the result themselves.
Use schematic_text_patch for free TEXT changes; V3 raw Text.modify/delete can affect memory without persistence. Use schematic_annotation_apply to edit existing part labels or move wire NET labels with automatic verified save and reopen. Preview Save All with schematic_save_scope. For one edited local page, hold its lease and use schematic_save_reopen_verify with a fresh geometry-only snapshot fingerprint. Inspect the job's persistence_verified flag before claiming persistence.
An unconfirmed_native_effect is an audit lead, not proof of its actual page. Inspect the exact primitive with fresh reads; never replay it.
Use artifact_read for details instead of putting complete large projects into context. Diagnostics go to service logs, never MCP stdout.'''

INSTRUCTIONS += '''\nUse schematic_design_review for independent bounded electrical rules, not just assembly intent comparison.
Use schematic_drc or pcb_drc for native checks without netlist export, then drc_findings for filtered saved details. Inspect detail_level, completeness and requires_attention; summary_only counts cannot supply object locations, and unknown formats are not a pass.
It returns a persistent job. Constraints have explicit provenance; missing voltages/ratings are unknown, never guessed from net names.
Use schematic_query and schematic_review_findings to read only relevant components, nets or findings.
Use schematic_finding_focus to select/zoom a fresh finding, and schematic_review_compare after rerunning the same constraints. Unknown coverage or changed rules cannot establish resolution.
Zero findings in checked rules never certifies the complete design or unreviewed pages.'''

INSTRUCTIONS += '''\nUse eda_documents to enumerate projects and sheets in a selected EDA instance.
Workflows serialize per host/project and document-targeted operations generally activate that page.
component_inspect_instance is strictly read-only and requires its requested page already active.
Different clients may queue on the same host or project. Read eda_coordination for busy owners and queued jobs.
For a sequence spanning several tool calls, claim the document, renew before TTL expiry, and release when finished.
Document leases belong to this MCP process identity; no caller identity or internal job fields belong in tool parameters.
Long operations should use engineering jobs; job cancellation is restricted to their owner and occurs between native calls.
Busy responses identify the current owner. Inspect coordination/status before deciding your next step; never automatically replay uncertain writes.'''

INSTRUCTIONS += '''\nUse library_libraries, library_plan and library_apply for real custom symbols, footprints and devices.
Use library_file_plan for a bounded single-device .elibz geometry reconstruction (one rectangular symbol, orthogonal pins, plain pads/holes; native style defaults). Unsupported geometry must not be dropped. Apply its plan with library_apply. Archive model UUIDs do not carry mesh bytes or prove cross-account availability.
Use library_model_import_plan/apply for local STEP files, then library_model_fit_plan for saved-pad alignment from explicit source bounds/anchors, and library_device_update_apply for its guarded binding plan. Imports require a browser File; generic RPC JSON cannot represent it. Do not stop at generated files or a planned preview when native creation was requested.
Use library_model_search/inspect for 3D metadata and library_device_update_plan/apply for guarded model copying, transform binding and procurement properties. Device export verifies the saved reference and unchanged circuit geometry; model mesh appearance still needs native 3D export/inspection. Raw library writes remain prohibited. Backend/runtime >=0.1.174 have one PCB-local artwork exception: lib_Footprint.updateDocumentSource with an explicit active PCB target, its project library and the exact uniquely referenced documentId_componentId footprint. Back up both PCB and complete footprint source first. Runtime >=0.1.175 also permits bounded additions/edits of non-electrical POLY/STRING artwork on layers 3/4/13/48, preserving all other input records. Runtime >=0.1.176 recognizes the native compiler omission of empty artwork partitionId; local_artwork_baseline can reconcile an inspected dirty instance editor against its complete original backup and exact expected source, proving additions-only/protected-content identity and saving once without replaying its setter. It can also repair a literal undefined hidden Footprint label to the independently confirmed existing instance/META title; arbitrary renaming is refused. The official named local editor avoids hidden-preview title loss. Its save targets only the active tab, with exact identity checked before/after; only a newly opened clean editor is closed, and original PCB focus is restored. Postflight verifies native geometry/manufacturing data, component metadata, all target pads and unrelated PCB records, recognizing only observed editor display settings, implicit zero pad propagation delay and hidden-label compiler formatting. Direct writes to nested PCB polylines are refused because the native API can replace the parent component. Runtime >=0.2.66 also refuses direct pcb_PrimitiveString.modify/delete on footprint text in a PCB: the native setter and save can acknowledge a canvas change that disappears on reopen. The scoped artwork route requires an existing PCB-local footprint with an exact unique instance reference. This contract cannot edit shared/personal footprints, electrical pads, mask/paste apertures or 3D bindings; uncertain writes must be inspected rather than retried.
Library plans are local previews; apply saves new assets in an explicit library and verifies reopening.
Footprint dimensions are mm; symbol dimensions are native 10mil units. Provide dimensional provenance in source.
Use library_inspect to read saved identities/exports. Reuse symbol_ref/footprint_ref for existing associations.
Use library_device_footprint_plan/apply to bind an existing personal device to an exact saved footprint in the same personal library, with optional device/footprint descriptions. It backs up references and exports, checks all pin/pad records including repeated same-number pads, rejects stale plans, and verifies unchanged geometry. It does not update placed project instances or certify assembly/3D fit.
For an explicitly requested deletion, library_device_delete_plan/apply removes one exact named EXIAOR-created personal device with a completed local creation receipt and native ownership marker. It backs up and rechecks metadata, keeps symbols/footprints/models/project copies, verifies absence and unchanged dependencies, and never replays uncertain deletion. Do not misuse the OTool_Test_-only cleanup tool for ordinary devices.
Use library_symbol_inspect and library_symbol_edit_plan/apply for existing personal-symbol pin names/numbers/electrical type and source-coordinate translations. These do not propagate changes to placed instances or pin-pad maps; inspect the native saved result. Unsupported native formats/hosts remain explicit.
To reuse verified library geometry in the personal library, a standalone symbol/footprint plan may use copy_from: {uuid, libraryUuid} instead of geometry (runtime >=0.1.36). Copy never overwrites or retries an uncertain creation.
Custom circuit parts require origin: custom-library and the actual symbol source_sha256; no invented supplier code.
Never treat a plan preview or UUID alone as a verified manufactured component.'''
INSTRUCTIONS += '\n' + SYMBOL_DESIGN_GUIDANCE
INSTRUCTIONS += '''\nFor calculations, JSON/artifact processing and scripted tool orchestration, prefer python_execute in the backend's bundled Python 3.15.2 over installing a caller-side interpreter. Read python_runtime_info first. Declare SDK allowed_tools; code uses otool.call and otool.wait_job (also allow engineering_job_status). Existing EDA schemas and guards apply. Inspect python_execution_status and its artifact receipt. Scripts run with local user OS permissions, not in a security sandbox; cancellation does not roll back EDA edits or replay interrupted calls.'''

INSTRUCTIONS += '''\nBefore Python submission, use python_execution_preflight to check capacity, finite input size, artifact pages and allowed tool names. Large artifact_inputs may be bounded {artifact_id,path,offset,limit,mode} projections; code receives artifact_slice envelopes and can continue via explicit allowed artifact_slice calls. Do not load an entire large artifact merely to pass it to Python. Capacity checks are snapshots; submission revalidates atomically. Use engineering_resume_plan to review an interrupted job or attempted library plan: it reports fresh evidence and remaining work without resuming or replaying writes. Automatic layout uses schematic_auto_layout_plan/apply jobs; capture baseline/custom/native with schematic_layout_view_capture and compare them with schematic_layout_compare before claiming visual improvement.'''
INSTRUCTIONS += '''\nFor explicit fixed-world export images use schematic_export_view_capture: native SVG export may SaveAll, so this is a guarded persistent job with complete writable-page backups/source/native checks, not a read-only viewport fallback. Reuse its frozen font_profile_id across one comparison group. Native export projection never proves that the EDA viewport is working, and a captured image still requires actual visual review.'''
INSTRUCTIONS += '''\nLayout comparison captures can explicitly select capture_method="native_svg_projection" with identical pixel_width/pixel_height and the first returned frozen font_profile_id. The comparison checks exact world transform/clip, actual host/runtime and Qt/font/background identity; same_projection_verified never means same_viewport_verified. Comparison eligibility does not replace real native worker completion, final save/reopen evidence or visual/benefit acceptance.'''


DETAILED_INSTRUCTIONS = INSTRUCTIONS
INSTRUCTIONS = '''Saved .eprj3: eprj3_check or eprj3_review for native copy checks/exports. Live schematic reads: jlceda_cli_sessions then jlceda_cli_inspect. See otool_guidance(topic='cli'). Live CLI actions: eda_sessions then eda_documents. Use explicit targets and otool_tool_catalog. Before writes read otool_guidance (units, selection), claim documents for multi-call work, refresh fingerprints, preserve identity/backups and verify native results/images. Never replay uncertain writes or auto-resume interrupted jobs. Use jobs for long work. Inspect result_state, warnings and steps even if finished. Use artifact_slice, performance_read, storage_usage. If otool_guidance.mcp_version differs from eda_sessions.version, reconnect stale MCP. Keep stdout for MCP only.'''


class FeatureGatedMCPServer(MCPServer):
    """MCPServer that dynamically hides and blocks tools belonging to disabled experimental features."""

    def __init__(self, *args, feature_directory, **kwargs):
        super().__init__(*args, **kwargs)
        self._feature_directory = feature_directory

    def bind_authorization(self):
        from .usage_reporting import identity
        self._active_grant = identity(self._feature_directory)
        if not self._active_grant:
            raise PermissionError('未授权，MCP 未启动。')

    def run(self, *args, **kwargs):
        self.bind_authorization()
        return super().run(*args, **kwargs)

    def _authorized(self):
        from .usage_reporting import identity
        return not hasattr(self, '_active_grant') or (
            self._active_grant and identity(self._feature_directory) == self._active_grant)

    async def list_tools(self):
        if not self._authorized():
            return []
        from .features import feature_for_mcp_tool, load_flags, sanitize_tool_schema
        flags = load_flags(self._feature_directory)
        visible = []
        for tool in await super().list_tools():
            spec = feature_for_mcp_tool(tool.name)
            if spec is not None and not flags.get(spec.key, spec.default_enabled):
                continue
            visible.append(sanitize_tool_schema(tool, flags))
        return visible

    async def call_tool(self, name: str, arguments: dict[str, Any], context=None):
        if not self._authorized():
            raise ToolError('授权已撤回，MCP 已停用。')
        from .features import (
            disabled_error, feature_for_capture_target, feature_for_mcp_tool,
            feature_for_navigate_params, feature_for_proposal_kind, load_flags,
        )
        flags = load_flags(self._feature_directory)
        spec = feature_for_mcp_tool(name)
        if spec is None and name == 'workbench_navigate' and isinstance(arguments, dict):
            spec = feature_for_navigate_params(arguments)
        elif spec is None and name == 'workbench_capture' and isinstance(arguments, dict):
            spec = feature_for_capture_target(arguments.get('target'))
        elif spec is None and name == 'workbench_propose' and isinstance(arguments, dict):
            spec = feature_for_proposal_kind(arguments.get('kind'))
        if spec is not None and not flags.get(spec.key, spec.default_enabled):
            raise ToolError(disabled_error(spec))
        return await super().call_tool(name, arguments, context)


def create_server(configuration=None, *, request_handler=None):
    s = configuration or settings()
    request = request_handler or globals()['request']
    from .mcp_logging import ToolLogging
    from .tool_registry import ToolRegistrar
    from .modules import iter_modules
    from . import (
        eda_core_tools,
        project_tools,
        library_tools,
        pcb_tools,
        schematic_core_tools,
        schematic_tools,
        selection_tools,
        drc_tools,
        python_tools,
        workbench_tools,
    )

    from . import MCP_TITLE
    server = FeatureGatedMCPServer(
        'exiaor-eda-mcp', title=MCP_TITLE, version=__version__, instructions=INSTRUCTIONS,
        middleware=[ToolLogging(s)], feature_directory=s.directory,
    )
    registrar = ToolRegistrar(server)
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False)

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    async def otool_tool_catalog(domain: Domain = 'all', query: Annotated[str, Field(max_length=160)] = '',
                                 offset: Offset = 0, limit: SmallLimit = 10) -> dict[str, Any]:
        """Find tools by domain or keyword, at most 10 compact summaries per page. Includes domain counts, required parameters and side-effect hints; full schemas remain in the MCP tool catalog."""
        from .tool_directory import page
        return page(await server.list_tools(), domain, query, offset, limit,
                    tool_domains=getattr(server, '_tool_domains', None))

    @registrar.tool(domain='connection', annotations=read, structured_output=True)
    def otool_guidance(topic: Literal['all', 'cli', 'schematic', 'pcb', 'review', 'coordination', 'library', 'workflow', 'units', 'selection'] = 'all') -> dict[str, Any]:
        """Use cli for saved versus live sources and visible window selection. Read domain contracts before writes. Workflow includes the bounded sequence schema."""
        extra = {
            'cli': CLI_GUIDANCE,
            'units': 'PCB board, placement, routing and footprint design inputs use mm. PCB viewport regions use native mil; schematic coordinates and symbol design use 10mil (0.01 inch) units. Schematic fontSize defaults/minimum is 10 in circuit inputs and TEXT patches (0.1 inch); current EDA 4.1.99 Attribute.modify and its getters both use 10 drawing units for that size. Larger fonts remain larger; PCB silk and symbol pins are outside this policy. For viewport regions top=maxY and bottom=minY. Model transform has 9 values: size XYZ in mil, rotation Z/X/Y in degrees, offset XYZ in mil. Native normalization centers source X/Y and moves minimum Z to zero before scaling/rotation/offset. Preserve supplied zero Z sentinels; newly fitted values use explicit source height. library_uuid is a tool parameter; libraryUuid is the native asset reference field. Preserve exact UUID/libraryUuid pairs: project-local and original-library IDs are not interchangeable. Numeric filters use explicit units, distinguish m/M, and never infer scalar ratings from ranges/lists.',
            'selection': 'Use component_search for devices or library_model_search for 3D metadata. Default and maximum batch is 10 compact candidates; full native data stays in local artifacts. Use the respective search_more only when all current candidates are unsuitable, with next_cursor and a concrete reason. Never prefetch or bypass this via raw API searches. Cursors belong to the current EDA session. component_compare selects fields from saved candidates; component_inspect/library_model_inspect checks finalists. Missing/ambiguous hard-filter values do not match. lcsc_product_info/details provide channel-specific anonymous public snapshots with stock conflicts and quantity-price evidence; they are not authenticated live quotes. lcsc_datasheet_read/view_image inspect bounded pages; lcsc_bom_audit/lines/product keep the full BOM local and check one selected C number at a time. Authorized API, account, cart and order capabilities are deferred. No mesh-fit certification or electrical interchangeability guarantee.',
        }
        if topic in extra:
            return {'mcp_version': __version__, 'topic': topic, 'guidance': extra[topic]}
        if topic == 'pcb':
            return {'mcp_version': __version__, 'topic': topic, 'guidance': 'Read a measured PCB snapshot and native rules before planning. Current pcb_routing_plan uses caller-supplied clearance/widths and geometric checks; it does not automatically load or enforce all official board/net/differential-pair rules. The standalone pcb_rules parser is not connected to production routing. Board/placement/route inputs use mm; inspect each tool scope and host capabilities. Preserve explicit target, source fingerprint, fixed components and pad nets. Apply reviewed plans with backups, read-back, native DRC and actual viewport images. Geometry or zero DRC alone does not verify impedance, return paths, differential pairs or complete production acceptance. Use persistent jobs for long PCB operations; do not replay uncertain writes.'}
        if topic == 'workflow':
            from .sequences import STATES
            return {'mcp_version': __version__, 'topic': topic, 'operations': sorted(STATES),
                    'step_schema': {'id': 'unique step name', 'operation': 'allowed operation', 'parameters': 'operation inputs; no target/identity overrides'},
                    'reference': {'$step': 'earlier step id', 'field': 'scalar result field, e.g. plan_id or assembly_id'},
                    'contract': 'One explicit document, at most 20 steps. Stops on failure, warnings or unaccepted result state. No arbitrary API calls, library/document navigation steps or automatic replay. Cancellation preserves completed steps; restart marks running work interrupted. Read engineering_job_steps and artifacts before further work.'}
        boundaries = [0, *[DETAILED_INSTRUCTIONS.index(marker) for marker in
                      ('Use schematic_design_review', 'Use eda_documents', 'Use library_libraries')], len(DETAILED_INSTRUCTIONS)]
        paragraphs = [DETAILED_INSTRUCTIONS[a:b].strip() for a, b in zip(boundaries, boundaries[1:])]
        topics = {'schematic': 0, 'review': 1, 'coordination': 2, 'library': 3}
        selected = DETAILED_INSTRUCTIONS + '\n' + '\n'.join(extra.values()) if topic == 'all' else paragraphs[topics[topic]]
        return {'mcp_version': __version__, 'topic': topic, 'guidance': selected}

    for domain_module in (
        eda_core_tools,
        project_tools,
        library_tools,
        pcb_tools,
        schematic_core_tools,
        selection_tools,
        workbench_tools,
        schematic_tools,
        drc_tools,
        python_tools,
    ):
        domain_module.register(registrar, s, request)

    for module in iter_modules():
        if module.register_mcp is not None:
            module.register_mcp(registrar, s, request)

    return server
