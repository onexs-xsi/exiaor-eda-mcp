"""Schematic-focused MCP workflows; detailed data remains in saved artifacts."""
from typing import Annotated, Any, Literal
from pydantic import Field, StrictBool
from mcp.types import ToolAnnotations
from .mcp_models import Contract, Identifier, Finite, SmallLimit, Offset, LayoutBounds, ViewportRegion


class ConnectedMove(Contract):
    primitive_id: Identifier
    x: Finite
    y: Finite


class SchematicBlock(Contract):
    id: Identifier
    anchor: Identifier
    members: Annotated[list[Identifier], Field(max_length=19)]


class SwitchContacts(Contract):
    designator: Identifier
    signal_net: Identifier
    source_supplier_id: Literal['C87494']
    target_supplier_id: Literal['C2826937']
    equivalent_pairs: list[list[Identifier]]
    pin_map: dict[str, Identifier]


class ReplacementSelection(Contract):
    primitive_id: Identifier
    library_uuid: Identifier
    device_uuid: Identifier
    allow_staged_same_anchor: StrictBool = False
    switch_contacts: SwitchContacts | None = None


def register(registrar, settings, request):
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False)
    view = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)

    @registrar.tool(domain='layout', annotations=view, structured_output=True)
    async def schematic_export_view_capture(session: Identifier, project_id: Identifier, document_id: Identifier,
                                            schematic_id: Identifier, expected_fingerprint: Identifier,
                                            region: ViewportRegion,
                                            pixel_width: Annotated[int, Field(strict=True, ge=1, le=8192)] = 2048,
                                            pixel_height: Annotated[int, Field(strict=True, ge=1, le=8192)] = 1536,
                                            font_profile_id: str = '') -> dict[str, Any]:
        """Capture an explicit native SVG export projected into fixed world coordinates, as a persistent job. Native export SaveAll is a declared side effect: all writable pages must belong to this schematic, with fresh backups and complete source/native evidence. Reuse the returned font_profile_id across comparisons. This is not a viewport bitmap or visual acceptance; unknown dispatches are never replayed."""
        return await request(settings, 'job.submit', {'operation': 'schematic.visual.export', 'parameters': dict(
            session=session, project_id=project_id, document_id=document_id, schematic_id=schematic_id,
            expected_fingerprint=expected_fingerprint, region=region.model_dump(),
            pixel_width=pixel_width, pixel_height=pixel_height, font_profile_id=font_profile_id)})

    @registrar.tool(domain='layout', annotations=view, structured_output=True)
    async def schematic_auto_layout_plan(session: str, project_id: str, document_id: str,
                                         region: LayoutBounds | None = None, grid: Finite = 5, gap: Finite = 30,
                                         candidate_limit: Annotated[int, Field(strict=True, ge=1, le=12)] = 8,
                                         evaluation_budget: Annotated[int, Field(strict=True, ge=1, le=10000)] = 500) -> dict[str, Any]:
        """Plan measured automatic partition, peripheral reservations and global layout candidates without manual block names/coordinates. Persistent job; read result.plan_id. Complete native sources/candidates stay in artifact. Includes protected manufacturing-netlist capture; unsupported, infeasible and no_improvement remain explicit. Units are native schematic 10mil. Apply and native same-view comparison are separate."""
        parameters = dict(session=session, project_id=project_id, document_id=document_id, grid=grid, gap=gap,
                          candidate_limit=candidate_limit, evaluation_budget=evaluation_budget)
        if region is not None:
            parameters['region'] = region.model_dump()
        return await request(settings, 'job.submit', {'operation': 'schematic.auto.plan', 'parameters': parameters})

    @registrar.tool(domain='layout', annotations=write, structured_output=True)
    async def schematic_auto_layout_apply(session: str, project_id: str, document_id: str, plan_id: str,
                                          candidate_id: str = '') -> dict[str, Any]:
        """Apply the saved selected automatic candidate once as a persistent job. Fresh source/geometry/scope, backup, dispatch journal, primitive/pin/contact/netlist and save/reopen verification are mandatory. Uncertain writes are not replayed. Success still needs native images and comparison review; it is not automatic visual acceptance."""
        parameters = dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id)
        if candidate_id:
            parameters['candidate_id'] = candidate_id
        return await request(settings, 'job.submit', {'operation': 'schematic.auto.apply', 'parameters': parameters})

    @registrar.tool(domain='layout', annotations=view, structured_output=True)
    async def schematic_layout_view_capture(session: str, project_id: str, document_id: str,
                                            baseline_plan_id: str, variant: Literal['baseline', 'custom', 'native'],
                                            region: ViewportRegion, native_plan_id: str = '', native_result_id: str = '',
                                            capture_method: Literal['viewport', 'native_svg_projection'] = 'viewport',
                                            pixel_width: Annotated[int, Field(strict=True, ge=1, le=8192)] = 2048,
                                            pixel_height: Annotated[int, Field(strict=True, ge=1, le=8192)] = 1536,
                                            font_profile_id: str = '') -> dict[str, Any]:
        """Capture baseline/custom/native image and complete metrics as a job. Choose viewport or explicit native_svg_projection (declared SaveAll); export is never an automatic fallback. Use identical region/method/host/dimensions and reuse the first returned frozen font_profile_id across export trials. Native variant checks the same-baseline layout+routing result and saved readback. Eligibility means comparable evidence; actual worker completion and final save/reopen still require their own field evidence. Does not run layout/close/reopen or grant visual acceptance."""
        parameters = dict(session=session, project_id=project_id, document_id=document_id,
                          baseline_plan_id=baseline_plan_id, variant=variant, region=region.model_dump(),
                          capture_method=capture_method)
        if capture_method == 'native_svg_projection':
            from .native_svg_render import projection
            projection(parameters['region'], pixel_width, pixel_height)
            parameters.update(pixel_width=pixel_width, pixel_height=pixel_height, font_profile_id=font_profile_id)
        elif pixel_width != 2048 or pixel_height != 1536 or font_profile_id:
            raise ValueError('Pixel dimensions and font profile options require native_svg_projection')
        if native_plan_id:
            parameters['native_plan_id'] = native_plan_id
        if native_result_id:
            parameters['native_result_id'] = native_result_id
        return await request(settings, 'job.submit', {'operation': 'schematic.auto.view', 'parameters': parameters})

    @registrar.tool(domain='layout', annotations=read, structured_output=True)
    async def schematic_layout_compare(baseline_view_id: str, custom_view_id: str, native_view_id: str) -> dict[str, Any]:
        """Compare saved trials from the same original source, actual host, region, capture method and dimensions; export projections additionally require identical world transform, Qt/background and frozen fonts. same_projection_verified never implies same_viewport_verified. Reports metrics and lineage/coverage failures, with actual image review still required."""
        return await request(settings, 'schematic.auto.compare', dict(baseline_view_id=baseline_view_id,
                             custom_view_id=custom_view_id, native_view_id=native_view_id))

    @registrar.tool(domain='layout', annotations=read, structured_output=True)
    async def schematic_block_layout_plan(session: str, project_id: str, document_id: str,
                                          blocks: Annotated[list[SchematicBlock], Field(min_length=1, max_length=4)],
                                          step: Annotated[float, Field(ge=5, le=100)] = 20,
                                          passes: Annotated[int, Field(ge=1, le=5)] = 2,
                                          max_evaluations: Annotated[int, Field(ge=1, le=100)] = 24) -> dict[str, Any]:
        """Search bounded translations for declared functional blocks, including wired anchor devices. Score measured conflicts, wire length/bends, pin alignment and displacement; no new parts. Returns a persistent job with a preview and a fresh connected plan for schematic_connected_apply, or no_improvement. At most 20 distinct existing ordinary parts across all blocks."""
        return await request(settings, 'job.submit', {'operation': 'schematic.block.plan', 'parameters': dict(session=session, project_id=project_id, document_id=document_id, blocks=[b.model_dump() for b in blocks], step=step, passes=passes, max_evaluations=max_evaluations)})

    @registrar.tool(domain='layout', annotations=read, structured_output=True)
    async def schematic_connected_plan(session: str, project_id: str, document_id: str,
                                       changes: Annotated[list[ConnectedMove], Field(min_length=1, max_length=20)],
                                       routing: Literal['tails', 'chains'] = 'tails') -> dict[str, Any]:
        """Plan translation of ordinary already-wired components, maintaining orthogonal leaf routes and fixed junctions. Absolute x/y use native 0.01 inch schematic units. Reject unsupported topology before writing; no whole-page autoroute, rotation, mirror or replacement. Apply verifies source and full manufacturing connectivity."""
        return await request(settings, 'schematic.connected.plan', dict(session=session, project_id=project_id, document_id=document_id, changes=[row.model_dump() for row in changes], routing=routing))

    @registrar.tool(domain='layout', annotations=write, structured_output=True)
    async def schematic_connected_apply(session: str, project_id: str, document_id: str, plan_id: str) -> dict[str, Any]:
        """Apply a fresh connected translation plan once after backup, preserving identities and unrelated records, then verify pin-net connectivity and native image. Unsupported/uncertain operations are not retried. Persistent job; inspect acceptance, not just finished."""
        return await request(settings, 'job.submit', {'operation': 'schematic.connected.apply', 'parameters': dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id)})

    @registrar.tool(domain='schematic', annotations=read, structured_output=True)
    async def schematic_component_replace_plan(session: Identifier, project_id: Identifier, document_id: Identifier,
                                               primitive_id: Identifier | None = None, library_uuid: Identifier | None = None,
                                               device_uuid: Identifier | None = None,
                                               items: Annotated[list[ReplacementSelection], Field(min_length=1, max_length=20)] | None = None,
                                               as_job: StrictBool = False,
                                               previous_switch_job_id: Identifier | None = None,
                                               expected_fingerprint: Identifier | None = None,
                                               allow_staged_same_anchor: StrictBool = False) -> dict[str, Any]:
        """Preflight exact part selections. allow_staged_same_anchor permits staging only after confirmed native rejection with all numbered anchors matched. Short tails can only move along their axis. For reviewed C87494 to C2826937 switches only, use items[].switch_contacts with designator, signal_net, source_supplier_id, target_supplier_id, equivalent_pairs=[["1","2"],["3","4"]] and pin_map={"1":"1","2":"2","3":"4","4":"3"}. Review the new footprint, 180 degree pose, GND on 1, signal on 4, NC on 2/3. Requires an exclusive lease and engineering_job_submit with exclusive_editor_control=true for apply. Set as_job=True for a job receipt."""
        return await request(settings, 'schematic.component_replace.plan', dict(session=session, project_id=project_id,
            document_id=document_id, primitive_id=primitive_id, library_uuid=library_uuid, device_uuid=device_uuid,
            items=None if items is None else [item.model_dump(exclude_none=True) for item in items], as_job=as_job,
            **({'previous_switch_job_id':previous_switch_job_id} if previous_switch_job_id is not None else {}),
            **({'expected_fingerprint':expected_fingerprint} if expected_fingerprint is not None else {}),
            **({'allow_staged_same_anchor': True} if allow_staged_same_anchor else {})))

    @registrar.tool(domain='schematic', annotations=write, structured_output=True)
    async def schematic_component_replace_apply(session: Identifier, project_id: Identifier, document_id: Identifier,
                                                plan_id: Identifier, exclusive_editor_control: StrictBool = False) -> dict[str, Any]:
        """Queue a fresh single or batch replacement on the exact schematic page. Each item has its own pre-write backup and readback of identity, assembly flags, footprint and local electrical contacts. Stops the batch on the first unconfirmed item. Uses schematic verification without invoking Save All. For state=replaced, pass its job_id as replacement_job_id and result.after_fingerprint to schematic_save_reopen_verify under the same lease."""
        return await request(settings, 'job.submit', {'operation': 'schematic.component_replace.apply', 'parameters':
            dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id,
                 **({'exclusive_editor_control':True} if exclusive_editor_control else {}))})

    @registrar.tool(domain='layout', annotations=read, structured_output=True)
    async def schematic_cleanup_plan(session: str, project_id: str, document_id: str,
                                     primitive_ids: Annotated[list[Identifier], Field(min_length=1, max_length=200)],
                                     mode: Literal['text', 'ports', 'labels', 'markers'] = 'text', font_size: Finite = 10,
                                     clearance: Finite = 2, grid: Finite = 5, max_shift: Finite = 100,
                                     gap: Finite = 5, body_sides: dict[str, Literal['left', 'right', 'up', 'down']] | None = None,
                                     anchor_moves: Annotated[list[ConnectedMove], Field(max_length=20)] | None = None,
                                     network_expression: Literal['preserve', 'ports_only'] = 'preserve',
                                     expected_fingerprint: str = '', as_job: StrictBool = False) -> dict[str, Any]:
        """Plan scoped cleanup in a persistent job.

        Quick results include plan_id and job_id. Slow results return job_id for
        engineering_job_status. Set as_job=True for an immediate job receipt.
        Apply only a plan whose state is planned in the inline or saved result.
        Markers use outward horizontal centered Names. ports_only requires no
        flags or visible wire NET names. Explicit anchor_moves extend or shorten
        one straight leaf (max 200 units), preserving contacts under guarded
        project-wide netlist verification. For an inverted lead use
        schematic_component_transform_plan on the marker alone with routing=tails.
        Otherwise anchors stay fixed.
        Labels align explicit NET text and reject body_sides and anchor_moves.
        Font floor 10 units and full-page obstacles apply.
        """
        if network_expression == 'ports_only' and mode != 'markers':
            raise ValueError('network_expression=ports_only requires markers mode')
        p = dict(session=session, project_id=project_id, document_id=document_id, primitive_ids=primitive_ids, mode=mode, font_size=font_size, clearance=clearance, grid=grid, max_shift=max_shift, gap=gap, expected_fingerprint=expected_fingerprint, network_expression=network_expression)
        if body_sides is not None:
            p['body_sides'] = body_sides
        if anchor_moves is not None:
            p['anchor_moves'] = [m.model_dump() for m in anchor_moves]
        if as_job:
            p['as_job'] = True
        return await request(settings, 'schematic.cleanup.plan', p)

    @registrar.tool(domain='layout', annotations=write, structured_output=True)
    async def schematic_cleanup_apply(session: str, project_id: str, document_id: str, plan_id: str) -> dict[str, Any]:
        """Apply a scoped cleanup plan with backup, source and anchor read-back, measured visual review and native image evidence. Partial writes are journaled and never replayed. Persistent job."""
        return await request(settings, 'job.submit', {'operation': 'schematic.cleanup.apply', 'parameters': dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id)})

    @registrar.tool(domain='review', annotations=read, structured_output=True)
    async def schematic_review_compare(before_review_id: str, after_review_id: str, offset: Offset = 0, limit: SmallLimit = 10) -> dict[str, Any]:
        """Compare two saved independent reviews from the same page: resolved, persisting, new, undetermined. Changed constraints or incomplete coverage never imply resolution. Native DRC counts do not identify individual issues. At most 10 rows."""
        return await request(settings, 'design.compare', dict(before_review_id=before_review_id, after_review_id=after_review_id, offset=offset, limit=limit))

    @registrar.tool(domain='review', annotations=view, structured_output=True)
    async def schematic_finding_focus(session: str, project_id: str, document_id: str, review_id: str, finding_id: str) -> dict[str, Any]:
        """Select and zoom to a saved electrical finding's component/pin/net on its exact, unchanged page. Unlocatable/native count-only issues are explicit. Changes selection and viewport, not circuit content."""
        return await request(settings, 'design.focus', dict(session=session, project_id=project_id, document_id=document_id, review_id=review_id, finding_id=finding_id))

    @registrar.tool(domain='schematic', annotations=view, structured_output=True)
    async def schematic_project_index(session: str, project_id: str, document_id: str, schematic_id: str, max_pages: Annotated[int, Field(ge=1, le=50)] = 20, allow_project_save_all: StrictBool = False) -> dict[str, Any]:
        """Capture every page in one schematic under a project lock, restore the starting page, recheck page sources and manufacturing netlist. Preserve multi-unit primitive/pin ownership and expose bus members without claiming bus-tap/hierarchy proof. Runs as a persistent job; query the saved index in batches of 10. allow_project_save_all=True requires explicit user authorization and backs up/verifies every opened SCH/PCB in the exact project."""
        return await request(settings, 'job.submit', {'operation': 'schematic.project_index', 'parameters': dict(session=session, project_id=project_id, document_id=document_id, schematic_id=schematic_id, max_pages=max_pages, allow_project_save_all=allow_project_save_all)})

    @registrar.tool(domain='schematic', annotations=read, structured_output=True)
    async def schematic_project_query(index_id: str, refs: list[str] | None = None, nets: list[str] | None = None, offset: Offset = 0, limit: SmallLimit = 10, include_pins: bool = False) -> dict[str, Any]:
        """Query a saved cross-page index by exact designator/net, returning up to 10 parts with unit/page locations. Stored snapshot only. Bus details are in artifact_slice path ['buses']; raw full data is not returned by default."""
        return await request(settings, 'schematic.project_query', dict(index_id=index_id, refs=refs, nets=nets, offset=offset, limit=limit, include_pins=include_pins))

    @registrar.tool(domain='schematic', annotations=view, structured_output=True)
    async def schematic_part_inventory(session: Identifier, project_id: Identifier, document_id: Identifier,
                                       schematic_id: Identifier, max_pages: Annotated[int, Field(ge=1, le=50)] = 20) -> dict[str, Any]:
        """Read all component instances in one schematic with original designators, UID, manufacturer/supplier part numbers and both assembly flags. Checks complete page sources before and after, restores the starting page, and never invokes annotation, save or manufacturing export. Returns a job. Read the saved parts list with artifact_slice."""
        return await request(settings, 'job.submit', {'operation': 'schematic.part_inventory', 'parameters': dict(
            session=session, project_id=project_id, document_id=document_id, schematic_id=schematic_id, max_pages=max_pages)})

    @registrar.tool(domain='data', annotations=read, structured_output=True)
    async def schematic_export(session: str, project_id: str, document_id: str, schematic_id: str,
                               artifact_type: Literal['bom', 'netlist', 'pdf', 'svg', 'png'], scope: Literal['page', 'schematic'],
                               format: Literal['csv', 'xlsx', 'JLCEDA', 'pdf', 'svg', 'png'], file_name: str = '', expected_fingerprint: str = '', allow_project_save_all: StrictBool = False) -> dict[str, Any]:
        """Export official BOM CSV/XLSX, JLCEDA netlist or PDF/SVG/PNG with hash and stable native source/scope. BOM/netlist require schematic scope. Flat ordinary-part netlists are checked against every selected page's exact native identities, UIDs and designators, with Save All protection; unsupported hierarchy or ambiguous identity is refused. Graphics support explicit page/schematic scope. No base64 in result. Persistent job. For netlists only, allow_project_save_all=True requires explicit user authorization and backs up/verifies every opened SCH/PCB in the exact project."""
        return await request(settings, 'job.submit', {'operation': 'schematic.export', 'parameters': dict(session=session, project_id=project_id, document_id=document_id, schematic_id=schematic_id, artifact_type=artifact_type, scope=scope, format=format, file_name=file_name, expected_fingerprint=expected_fingerprint, allow_project_save_all=allow_project_save_all)})

    @registrar.tool(domain='connection', annotations=write, structured_output=True)
    async def eda_schematic_page_manage(session: str, project_id: str, document_id: str, schematic_id: str,
                                        action: Literal['copy', 'rename', 'title_block'], name: str = '',
                                        show_title_block: bool | None = None, title_block_data: dict[str, Any] | None = None,
                                        expected_fingerprint: str = '') -> dict[str, Any]:
        """Copy one schematic page with host-generated name, rename a page, or patch existing title-block fields. Explicit target, metadata backup and read-back; uncertain writes are never replayed. Copy then rename separately. Title-block entries use showTitle/showValue/value. Persistent job."""
        p = dict(session=session, project_id=project_id, document_id=document_id, schematic_id=schematic_id, action=action, expected_fingerprint=expected_fingerprint)
        if name:
            p['name'] = name
        if show_title_block is not None:
            p['show_title_block'] = show_title_block
        if title_block_data is not None:
            p['title_block_data'] = title_block_data
        return await request(settings, 'job.submit', {'operation': 'schematic.page.manage', 'parameters': p})

    @registrar.tool(domain='schematic', annotations=read, structured_output=True)
    async def schematic_cbb_search(session: str, keyword: str, library_uuid: str = '', page: Annotated[int, Field(ge=1)] = 1, limit: SmallLimit = 10, reason: str = '') -> dict[str, Any]:
        """Search official reusable CBB modules, at most 10 per batch. Page >1 requires a concrete reason why current candidates are unsuitable. Does not open a CBB project or discard the current project."""
        return await request(settings, 'cbb.search', dict(session=session, keyword=keyword, library_uuid=library_uuid, page=page, limit=limit, reason=reason))

    @registrar.tool(domain='schematic', annotations=read, structured_output=True)
    async def schematic_cbb_inspect(session: str, library_uuid: str, cbb_uuid: str) -> dict[str, Any]:
        """Inspect CBB library identity, available schematic pages and symbols. Returns up to 10 choices per kind; complete metadata remains in artifact. No project open or import."""
        return await request(settings, 'cbb.inspect', dict(session=session, library_uuid=library_uuid, cbb_uuid=cbb_uuid))

    @registrar.tool(domain='schematic', annotations=read, structured_output=True)
    async def schematic_cbb_plan(session: str, project_id: str, document_id: str, library_uuid: str, cbb_uuid: str, asset_uuid: str, mode: Literal['symbol', 'page'], x: Finite, y: Finite) -> dict[str, Any]:
        """Plan CBB symbol placement or expansion of one CBB schematic page. Verify exact asset ownership and save target/source fingerprints. Coordinates use native schematic 0.01 inch units; electrical design acceptance is separate."""
        return await request(settings, 'cbb.plan', dict(session=session, project_id=project_id, document_id=document_id, library_uuid=library_uuid, cbb_uuid=cbb_uuid, asset_uuid=asset_uuid, mode=mode, x=x, y=y))

    @registrar.tool(domain='schematic', annotations=write, structured_output=True)
    async def schematic_cbb_apply(session: str, project_id: str, document_id: str, plan_id: str) -> dict[str, Any]:
        """Apply one fresh saved CBB plan once, after backup. Verify existing records and newly materialized objects; keep needs_review until native image/electrical review. Uncertain or already attempted placement is not retried. Persistent job."""
        return await request(settings, 'job.submit', {'operation': 'cbb.apply', 'parameters': dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id)})
