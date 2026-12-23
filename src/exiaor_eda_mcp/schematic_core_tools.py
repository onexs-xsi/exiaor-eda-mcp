"""Core schematic capture, circuit planning, visual/text/port layout and design review MCP tools."""
import json
from typing import Annotated, Any, Literal
from pydantic import Field, StrictBool
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations, TextContent, ImageContent

from .review_models import ReviewConstraints
from .mcp_models import ComponentTransform, GraphicEdit, Identifier, WireEdit, payload


def _review(allow_schematic_save_all, scope_id, sibling_fingerprints):
    return {
        **({'allow_schematic_save_all': True} if allow_schematic_save_all else {}),
        **({'scope_id': scope_id} if scope_id is not None else {}),
        **({'sibling_fingerprints': sibling_fingerprints} if sibling_fingerprints is not None else {}),
    }


def register(registrar, settings, request):
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False)
    create = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)

    # --- schematic ---

    @registrar.tool(domain='schematic', annotations=read, structured_output=True)
    async def schematic_component_remove_plan(session: str, project_id: str, document_id: str,
                                              expected_fingerprint: Annotated[str, Field(pattern='^[0-9a-f]{64}$')],
                                              primitive_ids: Annotated[list[Identifier], Field(min_length=1, max_length=32)],
                                              as_job: StrictBool = False,
                                              verification: Literal['folder', 'project_export'] = 'folder') -> dict[str, Any]:
        """Preview removal of 1..32 isolated ordinary parts or network markers by component primitive ID. Use a fresh schematic_wire_inventory fingerprint. Refuses attached wires, shared pin positions, NC or ambiguous instances. Check all designators, UIDs, marker nets, pins and BOM implications. For non-folder projects only, verification=project_export authorizes native project exports and editor readback, without a disk or remote-sync claim. Apply inherits this choice."""
        return await request(settings, 'schematic.component_remove_plan', dict(session=session, project_id=project_id, verification=verification,
                            document_id=document_id, expected_fingerprint=expected_fingerprint,
                            primitive_ids=primitive_ids, as_job=as_job))

    @registrar.tool(domain='schematic', annotations=write, structured_output=True)
    async def schematic_component_remove_apply(session: str, project_id: str, document_id: str, plan_id: str,
                                               exclusive_editor_control: StrictBool = False,
                                               allow_remove: StrictBool = False,
                                               allow_schematic_save_all: StrictBool = False,
                                               scope_id: Annotated[str, Field(pattern='^[0-9a-f]{32}$')] | None = None,
                                               sibling_fingerprints: dict[str, str] | None = None) -> dict[str, Any]:
        """Remove only the reviewed instances with allow_remove=true and the same active lease. Back up, save, check disk, close and reopen the active local sheet. Inspect removal_on_disk_verified and persistence_verified. Does not delete library assets or reroute wires. For multiple open pages use schematic_save_scope, allow_schematic_save_all=true, scope_id, sibling_fingerprints and every page lease."""
        return await request(settings, 'job.submit', dict(operation='schematic.component_remove_apply',
                            parameters=dict(session=session, project_id=project_id, document_id=document_id,
                                            plan_id=plan_id, **_review(allow_schematic_save_all, scope_id, sibling_fingerprints),
                                            exclusive_editor_control=exclusive_editor_control,
                                            allow_remove=allow_remove)))

    @registrar.tool(domain='schematic', annotations=read, structured_output=True)
    async def schematic_wire_inventory(session: str, project_id: str, document_id: str,
                                        as_job: StrictBool = False) -> dict[str, Any]:
        """Measure ordinary parts, network markers, pins, named wires and crossings on the current schematic. Check disk_identity_verified. Non-folder projects have read-only live evidence here, without on-disk proof or edit eligibility. Returns 10mil API coordinates, primitive IDs, terminal IDs and a source fingerprint. Merged hidden wire names corroborated by a single matching marker report net, native_net and name_evidence. Requires complete orthogonal wire geometry. Standalone point wires are reported in point_wire_ids for read-only inspection. Use the same page and fingerprint for schematic_wire_plan."""
        return await request(settings, 'schematic.wire_inventory', dict(session=session, project_id=project_id,
                            document_id=document_id, as_job=as_job))

    @registrar.tool(domain='schematic', annotations=read, structured_output=True)
    async def schematic_wire_plan(session: str, project_id: str, document_id: str,
                                  expected_fingerprint: Annotated[str, Field(pattern='^[0-9a-f]{64}$')],
                                  changes: Annotated[list[WireEdit], Field(min_length=1, max_length=32)],
                                  as_job: StrictBool = False,
                                  verification: Literal['folder', 'project_export'] = 'folder') -> dict[str, Any]:
        """Review wire edits on one local schematic. Reroute by primitive_id and points, preserving original endpoints and contacts. Connect two isolated pins with exact terminal_ids, net and points. Delete with primitive_id, net and all terminal_ids. For rename, specify each wire of one old net once with primitive_id, net, new_net and all terminal_ids including any connected port or flag. No merges or mixed operations. Orthogonal paths only. No new crossings or junctions. New names use uppercase ASCII. Named nets may join other pages. Review changes and terminal IDs. For non-folder projects only, verification=project_export authorizes native project exports and editor readback, without a disk or remote-sync claim. Apply inherits this choice."""
        return await request(settings, 'schematic.wire_plan', dict(session=session, project_id=project_id, verification=verification,
                            document_id=document_id, expected_fingerprint=expected_fingerprint,
                            changes=[payload(item) for item in changes], as_job=as_job))

    @registrar.tool(domain='schematic', annotations=write, structured_output=True)
    async def schematic_wire_apply(session: str, project_id: str, document_id: str, plan_id: str,
                                   exclusive_editor_control: StrictBool = False,
                                   allow_connectivity_change: StrictBool = False,
                                   allow_schematic_save_all: StrictBool = False,
                                   scope_id: Annotated[str, Field(pattern='^[0-9a-f]{32}$')] | None = None,
                                   sibling_fingerprints: dict[str, str] | None = None) -> dict[str, Any]:
        """Apply the exact reviewed wire plan under the active lease. Save, close and reopen the active local page. Connect/delete/rename requires allow_connectivity_change=true. Inspect job state, persistence_verified, terminal_contacts_verified and the project netlist. Never replay an uncertain write. For multiple open pages use schematic_save_scope, allow_schematic_save_all=true, scope_id, sibling_fingerprints and every page lease."""
        return await request(settings, 'job.submit', dict(operation='schematic.wire_apply',
                            parameters=dict(session=session, project_id=project_id, document_id=document_id,
                                            plan_id=plan_id, **_review(allow_schematic_save_all, scope_id, sibling_fingerprints),
                                            exclusive_editor_control=exclusive_editor_control,
                                            allow_connectivity_change=allow_connectivity_change)))


    @registrar.tool(domain='layout', annotations=read, structured_output=True)
    async def schematic_graphics_plan(session: str, project_id: str, document_id: str,
                                      changes: Annotated[list[GraphicEdit], Field(min_length=1, max_length=100)],
                                      expected_fingerprint: Annotated[str, Field(pattern='^[0-9a-f]{64}$')] | None = None,
                                      as_job: StrictBool = False,
                                      verification: Literal['folder', 'project_export'] = 'folder') -> dict[str, Any]:
        """Preview create/update/delete of independent schematic graphics on the active tab. Native API 10mil coordinates. For create supply x,y and width,height for rectangle, x,y,radius for circle, points for arc or polyline, x,y,text for text. Updates/deletes require primitive_id and kind. One edit per graphic. Lines are drawings without electrical connectivity. Review every change before applying. Use as_job for slow pages. For non-folder projects only, verification=project_export authorizes native project exports and editor readback, without a disk or remote-sync claim. Apply inherits this choice."""
        params = dict(session=session, project_id=project_id, verification=verification, document_id=document_id, as_job=as_job,
                      changes=[payload(item) for item in changes])
        if expected_fingerprint is not None:
            params['expected_fingerprint'] = expected_fingerprint
        return await request(settings, 'schematic.graphics_plan', params)

    @registrar.tool(domain='layout', annotations=write, structured_output=True)
    async def schematic_graphics_apply(session: str, project_id: str, document_id: str, plan_id: str,
                                       exclusive_editor_control: StrictBool = False,
                                       allow_schematic_save_all: StrictBool = False,
                                       scope_id: Annotated[str, Field(pattern='^[0-9a-f]{32}$')] | None = None,
                                       sibling_fingerprints: dict[str, str] | None = None) -> dict[str, Any]:
        """Apply one reviewed graphics plan to the exact unchanged page, save, close and reopen. Keep the document lease and confirm no manual edits with exclusive_editor_control=true. Read job status, persistence_verified, graphics_verified and edit_backup_id. Never replay an uncertain write. For multiple open pages use schematic_save_scope, allow_schematic_save_all=true, scope_id, sibling_fingerprints and every page lease."""
        return await request(settings, 'job.submit', dict(operation='schematic.graphics_apply',
                            parameters=dict(session=session, project_id=project_id, document_id=document_id,
                                            plan_id=plan_id, **_review(allow_schematic_save_all, scope_id, sibling_fingerprints),
                                            exclusive_editor_control=exclusive_editor_control)))

    @registrar.tool(domain='schematic', annotations=read, structured_output=True)
    async def schematic_native_plan(session: str, project_id: str, document_id: str, mode: Literal['routing', 'layout', 'layout_and_routing'] = 'routing') -> dict[str, Any]:
        """Prepare one explicit schematic PAGE for official BETA layout/routing with source and manufacturing-netlist fingerprints. Does not invoke the native writer. layout_and_routing reconnects moved parts; bare layout is restricted to unwired pages."""
        return await request(settings, 'job.submit', {'operation': 'sch.native_plan', 'parameters': dict(session=session, project_id=project_id, document_id=document_id, mode=mode)})

    @registrar.tool(domain='schematic', annotations=write, structured_output=True)
    async def schematic_native_apply(session: str, project_id: str, document_id: str, plan_id: str) -> dict[str, Any]:
        """Run a planned official BETA operation on exactly one unchanged schematic page, with backup and component/NC/netlist read-back. A null native return is not success; inspect job result and native image. No write retry."""
        return await request(settings, 'job.submit', {'operation': 'sch.native_apply', 'parameters': dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id)})

    @registrar.tool(domain='schematic', annotations=read, structured_output=True)
    async def schematic_circuit_plan(session: str, document_id: str, spec: dict[str, Any]) -> dict[str, Any]:
        """Save explicit parts/pin-net intent before assembly. spec.network_expression defaults to ports_only; only explicit_labels permits requested wire labels/flags. New parts require official uuid/libraryUuid/supplierId, ref, x/y, pins; existing parts use existing_id. Null net means NC. Optional wiring_policy={mode:'local_first',blocks:[{id,anchor,members}],boundary_nets:[...]} requires physical local wiring and explicit signal boundaries. Does not infer electrical design.

        Example existing part {ref:'J1',existing_id:'<PrimitiveId>',pins:{'1':'GND','2':'KEY','3':null}}. Supply all pins. Omit supplierId for an existing custom part. Null writes a no-connect marker. With session/project_id/document_id and lease submit circuit.apply phase=parts + plan_id, then phase=wiring + returned assembly_id, wires=[{net:'KEY',points:['J1.2',[x,y]]},...] and flags=[{net:'KEY',style:'port',direction:'IN',x:x,y:y},{net:'GND',style:'flag',kind:'Ground',x:gx,y:gy}]. Measure API coordinates first. Branch at an explicit shared point. Keep existing-only routes clear of old wires. Submit circuit.finalize with the wired assembly_id. Saving is separate.

        Separate active-page preview only on explicit request: spec={mode:'convert_named_wires',project_id,expected_fingerprint,netlist_snapshot_id?}. Convert named wire labels and mismatched markers to native Ground-GND flags and other Netport-IN ports using the page's verified examples.
        For explicit same-name junction repair only, add spec.repair={join_wires:[visible_wire_id,...],left_out:{out_port_id:[],other_out_id:[x,y]}}. This requires isolated crossings with an existing same-name port. Each selected OUT rotates left. [] keeps its anchor. A new anchor also reroutes its unnamed leaf. Inspect all junctions and changed leads. GND flags and all other network ports are retained.
        Review changes, direction and bounds before engineering_job_submit('circuit.apply', {phase:'convert_named_wires',session,project_id,document_id,plan_id,expected_fingerprint,exclusive_editor_control:true}) with the same client and exact lease. One source edit without save. Inspect result.state and backup. Read back via spec={mode:'verify_named_wires',project_id,plan_id,netlist_snapshot_id?,save_job_id?}. Reuse the original plan for acknowledged conversions needing review. After a verified single-page project_export save/reopen pass save_job_id to check both sides. For a legacy junction repair with acknowledged reopen and only a wire_digest failure at checking_readback, pass the original save_job_id for a read-only recovered_save_review. The failed job remains unchanged. Optional matching semantic snapshots before and after enable manufacturing pin comparison. These modes do not request a netlist or save."""
        return await request(settings, 'circuit.plan', dict(session=session, document_id=document_id, spec=spec))

    @registrar.tool(domain='schematic', annotations=write, structured_output=True)
    async def schematic_snapshot(session: str, document_id: str, include_semantics: bool = True, include_pins: bool = False,
                                 project_id: str = '', as_job: StrictBool = False) -> dict[str, Any]:
        """Persist geometry and optional device/netlist data. Semantic capture requires exact project/document and runs as a durable job. Use as_job=True for an immediate job ID, then engineering_job_status to get the original receipt and observed source effects. Native generation can annotate and Save All under existing scope and backup checks. For verified_layer_defaults use the returned post-capture fingerprint. Check native_netlist.omitted_non_pcb for verified PCB exclusions. For a read-only cross-page parts list use schematic_part_inventory. Geometry-only capture stays inline."""
        if include_semantics and (not project_id.strip() or not document_id.strip()):
            raise ToolError('Semantic schematic snapshot requires explicit project_id and document_id')
        if as_job and not include_semantics:
            raise ToolError('as_job is for semantic schematic snapshots')
        parameters = {'session': session, 'document_id': document_id, 'kind': 'sch',
                      'semantic': include_semantics, 'include_pins': include_pins}
        if project_id:
            parameters['project_id'] = project_id
        if as_job:
            parameters['as_job'] = True
        return await request(settings, 'snapshot', parameters)

    @registrar.tool(domain='schematic', annotations=read, structured_output=True)
    async def schematic_annotation_plan(session: str, project_id: str, document_id: str,
                                         expected_fingerprint: Annotated[str, Field(pattern='^[0-9a-f]{64}$')],
                                         changes: list[dict[str, Any]], as_job: StrictBool = False,
                                         verification: Literal['folder', 'project_export'] = 'folder') -> dict[str, Any]:
        """Preview existing Designator, Name and NET fields on a reviewed schematic. Check owner, native values, placement and project designator conflicts without saving. Use schematic_annotation_apply with the same changes and original fingerprint. Non-folder project_export explicitly authorizes a private export."""
        return await request(settings, 'schematic.annotation_plan', dict(session=session,project_id=project_id,
            document_id=document_id,expected_fingerprint=expected_fingerprint,changes=changes,
            as_job=as_job,verification=verification))

    @registrar.tool(domain='schematic', annotations=write, structured_output=True)
    async def schematic_annotation_apply(session: str, project_id: str, document_id: str,
                                          expected_fingerprint: Annotated[str, Field(pattern='^[0-9a-f]{64}$')],
                                          changes: list[dict[str, Any]], exclusive_editor_control: StrictBool = False,
                                         allow_schematic_save_all: StrictBool = False,
                                         scope_id: Annotated[str, Field(pattern='^[0-9a-f]{32}$')] | None = None,
                                         sibling_fingerprints: dict[str, str] | None = None,
                                         verification: Literal['folder', 'project_export'] = 'folder') -> dict[str, Any]:
        """Edit, save, close and reopen the active local schematic as a persistent job. Requires a live eda_document_claim lease and the exact schematic_snapshot(include_semantics=False) fingerprint. Pass exclusive_editor_control=True only when nobody else will edit. Supply 1..32 existing ATTR rows {primitive_id,parent_id,key,value?,x?,y?,keyVisible?,valueVisible?} in API coordinates. Designator or Name value changes require ordinary parts. Wire NET and port/flag Name accept x/y only. The host can reveal hidden wire names on reopen. Use explicit unique designators. No automatic PCB synchronization. Changes run sequentially with backup and full readback. Check engineering_job_status for verified_persistence. On failure inspect progress and edit_backup_id before further edits. Never replay uncertain writes. For multiple open pages use schematic_save_scope, allow_schematic_save_all=true, scope_id, sibling_fingerprints and every page lease. For non-folder projects only, verification=project_export authorizes native project exports and editor readback, without a disk or remote-sync claim."""
        return await request(settings, 'job.submit', {'operation': 'schematic.annotation_apply', 'parameters': dict(
            session=session, project_id=project_id, verification=verification, document_id=document_id, expected_fingerprint=expected_fingerprint,
            changes=changes, **_review(allow_schematic_save_all, scope_id, sibling_fingerprints),
            exclusive_editor_control=exclusive_editor_control)})

    @registrar.tool(domain='schematic', annotations=read, structured_output=True)
    async def schematic_save_scope(session: str, project_id: str, document_id: str) -> dict[str, Any]:
        """Preview native Save All on the active schematic without switching tabs or saving. Lists opened pages, sibling_ids, conflicts, project_storage (folder or non_folder) and local_save_candidate. Folder mode is required for local persistence. Non-folder verification needs explicit project_export and project download access. An outside or unverified tab blocks saving. For multiple pages review a geometry snapshot of each page and claim each lease before using scope_id with schematic_save_reopen_verify."""
        return await request(settings, 'schematic.save_scope', dict(session=session, project_id=project_id,
                                                                   document_id=document_id))

    @registrar.tool(domain='schematic', annotations=write, structured_output=True)
    async def schematic_save_reopen_verify(session: str, project_id: str, document_id: str,
                                           expected_fingerprint: Annotated[str, Field(pattern='^[0-9a-f]{64}$')],
                                           exclusive_editor_control: StrictBool = False,
                                           text_patch_job_id: Annotated[str, Field(pattern='^[0-9a-f]{32}$')] | None = None,
                                           replacement_job_id: Annotated[str, Field(pattern='^[0-9a-f]{32}$')] | None = None,
                                           placement_job_id: Annotated[str, Field(pattern='^[0-9a-f]{32}$')] | None = None,
                                           allow_schematic_save_all: StrictBool = False,
                                           scope_id: Annotated[str, Field(pattern='^[0-9a-f]{32}$')] | None = None,
                                           sibling_fingerprints: dict[str, str] | None = None,
                                           verification: Literal['folder', 'project_export'] = 'folder') -> dict[str, Any]:
        """Back up, save, close and reopen the active local schematic as a persistent job. Requires this client's eda_document_claim lease and the edited schematic_snapshot(include_semantics=False) fingerprint. Defaults to one editable page. To save every open page of the same schematic, explicitly set allow_schematic_save_all=True with a schematic_save_scope scope_id, leases for all pages, and sibling_fingerprints mapping every other page ID to its reviewed fingerprint. This navigates and backs up siblings, verifies them after saving and reopens only the target. For newly placed library parts pass placement_job_id from component_place on the only editable page and the current geometry-only fingerprint. The receipt may reconcile only verified hidden Unique ID layer defaults. Inspect placement_layout_review_required separately. After a verified schematic_component_replace_apply, pass replacement_job_id and result.after_fingerprint for its first save. Use only one edit receipt per call. For a successful schematic_text_patch pass its job_id as text_patch_job_id to bind the exact patch receipt and embedded part, pin and wire checks. Pass exclusive_editor_control=True only if no manual editing will occur until the job ends. Keep the lease alive. No atomic UI lock. Poll engineering_job_status. For folder projects require result.persistence_verified=True. For project_export require result.editor_roundtrip_verified and result.project_export_verified instead. For a placement also require result.placement_receipt_verified. Never repeat uncertain writes. This checks the reopened tab and native model, without restarting the application. For non-folder projects only, verification=project_export authorizes native project exports and editor readback, without a disk or remote-sync claim."""
        return await request(settings, 'job.submit', {'operation': 'schematic.save_reopen_verify', 'parameters': dict(
            session=session, project_id=project_id, verification=verification, document_id=document_id,
            expected_fingerprint=expected_fingerprint, exclusive_editor_control=exclusive_editor_control,
            **_review(allow_schematic_save_all, scope_id, sibling_fingerprints),
            **({'replacement_job_id': replacement_job_id} if replacement_job_id is not None else {}),
            **({'placement_job_id': placement_job_id} if placement_job_id is not None else {}),
            **({'text_patch_job_id': text_patch_job_id} if text_patch_job_id is not None else {}))})

    @registrar.tool(domain='schematic', annotations=create, structured_output=True)
    async def netlabel_place(session: str, project_id: str, document_id: str, placements: list[dict[str, Any]],
                             network_expression: Literal['strict', 'preserve'] = 'strict', arrange: StrictBool = True,
                             expected_fingerprint: Annotated[str, Field(pattern='^[0-9a-f]{64}$')] | None = None) -> dict[str, Any]:
        """Place real network ports through a persistent job, at x/y or component_id+pin_number. Pin leads follow the native outward axis (90 up, 270 down) after symbol bounds checks. Each item needs net; direction IN/OUT/BI defaults to power IN, signal/ground BI. Only explicit style='flag' creates a flag. Signal ports require scope='boundary'. Strict mode rejects conflicting existing flags or visible NET labels before creation. To keep those exact displays and prior components, pass network_expression='preserve' and a reviewed geometry-only snapshot expected_fingerprint. Use arrange=false for review without automatic layout and save. Inspect job steps and native source/type/angle proof. Fonts default/minimum to 0.1 inch; saving is not close/reopen proof."""
        params = {'placements': placements}
        if not arrange:
            params['arrange'] = False
        if network_expression != 'strict':
            params['network_expression'] = network_expression
        if expected_fingerprint is not None:
            params['expected_fingerprint'] = expected_fingerprint
        return await request(settings, 'job.submit', {'operation': 'workflow.run', 'parameters': dict(
            session=session, project_id=project_id, document_id=document_id,
            steps=[{'id': 'network_markers', 'operation': 'netlabel.place', 'parameters': params}])})

    @registrar.tool(domain='schematic', annotations=write, structured_output=True)
    async def netlabel_modify(session: str, project_id: str, document_id: str, primitive_id: str, new_net: str,
                              expected_net: str | None = None,
                              expected_fingerprint: Annotated[str, Field(pattern='^[0-9a-f]{64}$')] | None = None) -> dict[str, Any]:
        """Rename one isolated flag or port. Supply expected_net and a geometry-only snapshot fingerprint to pin the review. Verify Name, flag Global Net Name, pins, wires and source. Inspect layout before separate save. For connected markers use schematic_wire_plan with action=rename."""
        params = dict(session=session, project_id=project_id, document_id=document_id, primitive_id=primitive_id, new_net=new_net)
        if expected_net is not None:
            params['expected_net'] = expected_net
        if expected_fingerprint is not None:
            params['expected_fingerprint'] = expected_fingerprint
        return await request(settings, 'netlabel.modify', params)

    # --- review ---

    @registrar.tool(domain='review', annotations=write, structured_output=True)
    async def schematic_design_review(session: str, project_id: str, document_id: str, constraints: ReviewConstraints, include_native_drc: bool = True) -> dict[str, Any]:
        """Start a read-only job capturing the current page and checking independent pin, voltage, bias, capacitance and LDO constraints. Query engineering_job_status. esp32_s3_refs opts into the exact bare-chip supply/EN profile; it does not validate RF, eFuses or every pin. Inputs must cite their source."""
        return await request(settings, 'job.submit', {'operation': 'design.review', 'parameters': {
            'session': session, 'project_id': project_id, 'document_id': document_id, 'constraints': constraints.model_dump(), 'include_native_drc': include_native_drc}})

    @registrar.tool(domain='review', annotations=read, structured_output=True)
    async def schematic_review_snapshot(snapshot_id: str, constraints: ReviewConstraints) -> dict[str, Any]:
        """Run independent rules on an existing semantic snapshot/graph/review without reading or writing EDA. Returns a saved report; freshness is the stored snapshot, not the live page."""
        return await request(settings, 'design.review', {'snapshot_id': snapshot_id, 'constraints': constraints.model_dump()})

    @registrar.tool(domain='review', annotations=read, structured_output=True)
    async def schematic_query(snapshot_id: str, refs: list[str] | None = None, nets: list[str] | None = None, hops: int = 0, offset: int = 0, limit: int = 20, include_pins: bool = False) -> dict[str, Any]:
        """Query a saved semantic snapshot/graph/review by exact designator or net, with 0..2 network hops and 1..50 components per page. Pins optional. Ground/power hops may select many parts; results remain paginated. No live freshness claim."""
        return await request(settings, 'design.query', dict(snapshot_id=snapshot_id, refs=refs, nets=nets, hops=hops, offset=offset, limit=limit, include_pins=include_pins))

    @registrar.tool(domain='review', annotations=read, structured_output=True)
    async def schematic_review_findings(review_id: str, severity: str = '', offset: int = 0, limit: int = 20) -> dict[str, Any]:
        """Read a saved independent design review's error/warning/unknown findings, with source, component/pin/net and bounded pagination."""
        return await request(settings, 'design.findings', dict(review_id=review_id, severity=severity, offset=offset, limit=limit))

    @registrar.tool(domain='review', annotations=read, structured_output=True)
    async def engineering_review(session: str, document_id: str, kind: str = 'sch', include_drc: bool = True) -> dict[str, Any]:
        """Collect official DRC and manufacturing netlist for review; this does not certify circuit design."""
        return await request(settings, 'review', {'session': session, 'document_id': document_id, 'kind': kind, 'include_drc': include_drc})

    # --- layout ---

    @registrar.tool(domain='layout', annotations=read, structured_output=True)
    async def schematic_native_check(session: str, project_id: str, document_id: str) -> dict[str, Any]:
        """Check canvas consistency, folder persistence queue and native component overlaps on the already active schematic. Incomplete coverage is reported explicitly."""
        return await request(settings, 'schematic.native_check', dict(session=session, project_id=project_id, document_id=document_id))

    @registrar.tool(domain='layout', annotations=read, structured_output=True)
    async def schematic_visual_review(session: str, document_id: str, max_objects: int = 400) -> dict[str, Any]:
        """Measure schematic body/text/wire/pin geometry and report collisions. Saves an SVG envelope preview. Incomplete coverage is never a pass."""
        return await request(settings, 'visual.review', dict(session=session, document_id=document_id, max_objects=max_objects))

    @registrar.tool(domain='layout', annotations=read, structured_output=False)
    async def schematic_view_image(session: str, document_id: str, region: dict[str, float] | None = None,
                                   capture_mode: Literal['auto','viewport','geometry'] = 'auto'):
        """Check capture_method before reviewing. Auto reads the native viewport and returns a marked measured_geometry preview after three transparent frames. Use viewport to require a native image. Both can zoom once to region={left,right,top,bottom} in schematic 0.01 inch units, left<right and top>bottom. Geometry reads the active page without zoom, save or export and previews the specified region or measured extent. Geometry cannot verify symbol graphics, text rendering or viewport freshness."""
        result = await request(settings, 'visual.image', dict(session=session, document_id=document_id,
                               region=region, capture_mode=capture_mode))
        return [TextContent(type='text', text=json.dumps({k: v for k, v in result.items() if k != 'base64'}, ensure_ascii=False)),
                ImageContent(type='image', data=result['base64'], mime_type=result['mime'])]

    @registrar.tool(domain='layout', annotations=read, structured_output=True)
    async def schematic_port_layout_plan(session: str, project_id: str, document_id: str, primitive_ids: list[str] | None = None, body_sides: dict[str, str] | None = None, gap: float = 5) -> dict[str, Any]:
        """Plan net-port body orientation and attached Name positions from measured pins/wires. Keeps electrical anchors and IN/OUT/BI identity. Optional body_sides selects left/right/up/down per port; ambiguous approaches or new collisions block apply. Inspect warnings/preview."""
        return await request(settings, 'visual.port_plan', dict(session=session, project_id=project_id, document_id=document_id, primitive_ids=primitive_ids, body_sides=body_sides, gap=gap))

    @registrar.tool(domain='layout', annotations=write, structured_output=True)
    async def schematic_port_layout_apply(session: str, project_id: str, document_id: str, plan_id: str) -> dict[str, Any]:
        """Apply a fresh port-layout plan once, with backup and durable write receipt. Verify saved source, unchanged pin anchors and native project netlist, then review geometry. No automatic replay or persistence/reopen claim; inspect native images."""
        return await request(settings, 'visual.port_apply', dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id))

    @registrar.tool(domain='layout', annotations=read, structured_output=True)
    async def schematic_text_plan(session: str, document_id: str, primitive_ids: list[str] | None = None, max_shift: float = 100) -> dict[str, Any]:
        """Preview visible-attribute avoidance against full-sheet geometry. Optional IDs select attributes or their parent components. No writes; preserves text, fonts and electrical geometry."""
        return await request(settings, 'visual.plan', dict(session=session, document_id=document_id, primitive_ids=primitive_ids, max_shift=max_shift))

    @registrar.tool(domain='layout', annotations=write, structured_output=True)
    async def schematic_text_apply(session: str, project_id: str, document_id: str, plan_id: str) -> dict[str, Any]:
        """Apply a stored text-position plan to unchanged content, back up first, verify only planned X/Y changed and repeat collision review. Inspect returned state and native image."""
        return await request(settings, 'visual.apply', dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id))

    @registrar.tool(domain='layout', annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False), structured_output=True)
    async def schematic_text_patch(session: str, project_id: str, document_id: str, expected_fingerprint: str,
                                   updates: list[dict[str, Any]] | None = None, delete_ids: list[str] | None = None,
                                   reconcile_artifact_id: str = '',
                                   verification: Literal['folder', 'project_export'] = 'folder') -> dict[str, Any]:
        """Start a persistent job to patch/delete up to 500 exact existing free TEXT records using a current snapshot fingerprint. Returns job_id; inspect engineering_job_status/steps and the saved result before acceptance. reconcile_artifact_id explicitly repairs only an observed partial TEXT source handoff at its exact fingerprint, without repeating TEXT edits; updates/deletions must be empty. For non-folder projects set verification=project_export here and on save to authorize project export checks. Embedded devices require matching device, symbol, instance and pin identities. For a patched step pass this job_id as text_patch_job_id when calling schematic_save_reopen_verify. Native device caches are hydrated from independent references and only proven NET display drift is restored. updates=[{primitive_id,content?,x?,y?,fontSize?,bold?,italic?,underline?}], strict booleans for styles, API coordinates; Y is converted to source coordinates. fontSize uses 0.01 inch units, positive sizes below 10 clamp to 10 (0.1 inch), null selects 10, omission preserves existing size. Zero coordinates and empty content are explicit values; unsupported native empty TEXT can be rejected with a partial receipt. Back up current source, preserve all other records, call the native source writer once and verify full readback. No automatic retry/rollback. Save and reopen before claiming persistence; do not use legacy Text.modify/delete on affected V3 hosts."""
        # Full native source verification may exceed the short control socket.
        # Persist the intent first and return a job; never repeat the source write
        # merely because the caller stopped waiting for its acknowledgement.
        patch = dict(expected_fingerprint=expected_fingerprint,
                     **({'verification': verification} if verification != 'folder' else {}),
                     updates=updates if updates is not None else [],
                     delete_ids=delete_ids if delete_ids is not None else [],
                     **({'reconcile_artifact_id': reconcile_artifact_id} if reconcile_artifact_id else {}))
        return await request(settings, 'job.submit', {'operation': 'workflow.run', 'parameters': dict(
            session=session, project_id=project_id, document_id=document_id,
            steps=[{'id': 'text_patch', 'operation': 'document.text_patch', 'parameters': patch}])})

    @registrar.tool(domain='layout', annotations=read, structured_output=True)
    async def schematic_layout_plan(session: str, document_id: str, region: dict[str, float], primitive_ids: list[str] | None = None, columns: int = 5, gap: float = 20, escape: float = 20) -> dict[str, Any]:
        """Preview independent measured-envelope packing of unconnected devices. Region requires minX/minY/maxX/maxY in API coordinates. Includes visible text/pins and escape clearance. Connected/locked devices remain fixed; unresolved means preview-only."""
        return await request(settings, 'layout.plan', dict(session=session, document_id=document_id, region=region,
                             primitive_ids=primitive_ids, columns=columns, gap=gap, escape=escape))

    @registrar.tool(domain='layout', annotations=write, structured_output=True)
    async def schematic_layout_apply(session: str, project_id: str, document_id: str, plan_id: str) -> dict[str, Any]:
        """Apply a complete measured layout plan to unchanged content. Backs up, preserves device metadata and relative text positions, verifies full source diff and reviews geometry. Stops and attempts recovery on failure."""
        return await request(settings, 'layout.apply', dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id))

    @registrar.tool(domain='layout', annotations=read, structured_output=True)
    async def schematic_component_transform_plan(session: str, project_id: str, document_id: str,
                                                 changes: Annotated[list[ComponentTransform], Field(min_length=1, max_length=100)],
                                                 routing: Literal['chains', 'tails'] = 'chains',
                                                 expected_fingerprint: Annotated[str, Field(pattern='^[0-9a-f]{64}$')] | None = None,
                                                 as_job: StrictBool = False,
                                                 verification: Literal['folder', 'project_export'] = 'folder') -> dict[str, Any]:
        """Preview absolute part x/y in 10mil units, rotation in quarter turns (degrees) and mirror on the active local schematic. Routes attached orthogonal wires around fixed electrical nodes. For one-pin netports/netflags use x/y and rotation only. Direction and net must stay fixed. To reverse a straight inward lead, preview just its marker with routing=tails and preserve its rotation. Check reversed_leads, pin_moves, wires and device_cache_ids. Standalone wire points stay fixed and block new contacts. Up to 20 parts on wired pages. Rejects buses and ambiguous contacts. Use as_job=True to poll engineering_job_status for the plan_id. For non-folder projects only, verification=project_export authorizes native project exports and editor readback, without a disk or remote-sync claim. Apply inherits this choice."""
        params = dict(session=session, project_id=project_id, verification=verification, document_id=document_id,
                      changes=[payload(change) for change in changes], routing=routing, as_job=as_job)
        if expected_fingerprint is not None:
            params['expected_fingerprint'] = expected_fingerprint
        return await request(settings, 'component.transform_plan', params)

    @registrar.tool(domain='layout', annotations=write, structured_output=True)
    async def schematic_component_transform_apply(session: str, project_id: str, document_id: str,
                                                  plan_id: str, exclusive_editor_control: StrictBool = False,
                                                  allow_schematic_save_all: StrictBool = False,
                                                  scope_id: Annotated[str, Field(pattern='^[0-9a-f]{32}$')] | None = None,
                                                  sibling_fingerprints: dict[str, str] | None = None) -> dict[str, Any]:
        """Apply a reviewed pose and its connected wires together, save and reopen the exact active page. Requires its eda_document_claim lease and exclusive_editor_control=True (no manual editing). Check terminal_contacts_preserved and the job acceptance, verified_persistence or verified_editor_roundtrip. Readback checks native geometry, identity and pin contacts. Review the actual drawing separately. Do not replay uncertain writes. For multiple open pages use schematic_save_scope, allow_schematic_save_all=true, scope_id, sibling_fingerprints and every page lease."""
        return await request(settings, 'job.submit', {'operation': 'component.transform_apply', 'parameters': dict(
            session=session, project_id=project_id, document_id=document_id, plan_id=plan_id,
            **_review(allow_schematic_save_all, scope_id, sibling_fingerprints),
            exclusive_editor_control=exclusive_editor_control)})
