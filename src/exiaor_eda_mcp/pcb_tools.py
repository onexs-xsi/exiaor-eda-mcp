"""Core PCB measurement, placement, routing, copper, outline, DRC and visual MCP tools."""
import json
from typing import Annotated, Any, Literal
from pydantic import Field
from mcp.types import ToolAnnotations, TextContent, ImageContent

from .mcp_models import Identifier, LocalFootprintHole


def register(registrar, settings, request):
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False)
    create = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)

    @registrar.tool(domain='pcb', annotations=read, structured_output=True)
    async def pcb_snapshot(session: str, document_id: str, include_pads: bool = False, mechanical_ids: list[str] | None = None) -> dict[str, Any]:
        """Start measured PCB capture: footprint bounds, pad net assignments, native rules and optional pad geometry. Read job result then artifact sections; rules are not a DRC pass."""
        return await request(settings, 'job.submit', {'operation': 'pcb.scene', 'parameters': dict(session=session, document_id=document_id, kind='pcb', include_pads=include_pads, mechanical_ids=mechanical_ids or [])})

    @registrar.tool(domain='pcb', annotations=read, structured_output=True)
    async def pcb_ground_plan(session: str, document_id: str, snapshot_id: str, board: dict[str, float]) -> dict[str, Any]:
        """Plan short ground stubs and standard through vias from measured PCB pads. Apply with pcb_routing_apply, then add reference planes and rebuild copper. Refuses existing ground traces."""
        return await request(settings, 'job.submit', {'operation': 'pcb.ground_plan', 'parameters': dict(session=session, document_id=document_id, snapshot_id=snapshot_id, board=board, kind='pcb')})

    @registrar.tool(domain='pcb', annotations=read, structured_output=True)
    async def pcb_copper_plan(session: str, document_id: str, board: dict[str, float], areas: list[dict[str, Any]]) -> dict[str, Any]:
        """Plan new copper polygons. areas=[{net,layer,points_mm:[[x,y],...]}]. Inset polygons at least 0.4 mm from rectangular board. Existing pours are preserved. Does not certify connectivity."""
        return await request(settings, 'pcb.copper_plan', dict(session=session, document_id=document_id, kind='pcb', board=board, areas=areas))

    @registrar.tool(domain='pcb', annotations=write, structured_output=True)
    async def pcb_copper_apply(session: str, project_id: str, document_id: str, plan_id: str) -> dict[str, Any]:
        """Create planned pours on an unchanged board, rebuild copper, save and run native DRC. Check the native copper rebuild result before accepting the output."""
        return await request(settings, 'job.submit', {'operation': 'pcb.copper_apply', 'parameters': dict(session=session, project_id=project_id, document_id=document_id, kind='pcb', plan_id=plan_id)})

    @registrar.tool(domain='pcb', annotations=read, structured_output=True)
    async def pcb_local_npth_plan(session: Identifier, project_id: Identifier, document_id: Identifier,
                                  component_id: Identifier, footprint_uuid: Identifier,
                                  holes: Annotated[list[LocalFootprintHole], Field(min_length=1, max_length=32)]) -> dict[str, Any]:
        """Plan round, unplated holes in footprint-local millimetres on an exact project-owned asset with one matching instance on the selected PCB. Checks existing pad/drill envelopes and scope. Returns a job; review the plan before applying the project footprint edit."""
        return await request(settings, 'job.submit', {'operation': 'pcb.local_npth.plan', 'parameters': dict(
            session=session, project_id=project_id, document_id=document_id, component_id=component_id,
            footprint_uuid=footprint_uuid, holes=[hole.model_dump() for hole in holes])})

    @registrar.tool(domain='pcb', annotations=write, structured_output=True)
    async def pcb_local_npth_apply(session: Identifier, project_id: Identifier, document_id: Identifier,
                                   plan_id: Identifier) -> dict[str, Any]:
        """Apply one reviewed project-footprint NPTH plan via its named native editor. Saves the footprint and verifies every original pad and board net binding. The job preserves both backups and returns the original receipt for repeated plan submissions."""
        return await request(settings, 'job.submit', {'operation': 'pcb.local_npth.apply', 'parameters': dict(
            session=session, project_id=project_id, document_id=document_id, plan_id=plan_id)})

    @registrar.tool(domain='pcb', annotations=read, structured_output=True)
    async def pcb_drc(session: str, document_id: str) -> dict[str, Any]:
        """Queue detailed native PCB DRC and persist original evidence with object IDs. Read engineering_job_status for the result and its completeness. After a timeout, the same job can adopt the original receipt when the PCB fingerprint still matches. Use drc_findings to page or filter available details."""
        return await request(settings, 'job.submit', {'operation': 'pcb.drc', 'parameters': dict(session=session, document_id=document_id, kind='pcb')})

    @registrar.tool(domain='pcb', annotations=read, structured_output=True)
    async def pcb_routing_plan(session: str, document_id: str, snapshot_id: str, board: dict[str, float], nets: list[str], widths_mm: dict[str, float] | None = None, layers: list[int] | None = None, top_only: list[str] | None = None, fanouts: list[dict[str, Any]] | None = None, clearance_mm: float = 0.1524) -> dict[str, Any]:
        """Plan missing connections on selected nets from measured pads, existing copper, obstacles and board in mm. Reuses existing copper for incremental connections; fully connected nets can need no additions. board contains width_mm, height_mm and optional x_mm, y_mm only. Its extent must match a closed native line rectangle or a single closed line/arc POLY. Pass clearance_mm separately (0.1 to 1, default 0.1524). Use a fresh include_pads=true snapshot. Check outline_proof, copper_proof, drilled pad and NPTH counts, failures and warnings. No automatic rule extraction. Not an impedance, differential-pair or return-path solver; review before apply."""
        return await request(settings, 'job.submit', {'operation': 'pcb.routing_plan', 'parameters': dict(session=session, document_id=document_id, snapshot_id=snapshot_id, board=board, nets=nets, widths_mm=widths_mm or {}, layers=layers or [1, 2], top_only=top_only or [], fanouts=fanouts or [], clearance_mm=clearance_mm)})

    @registrar.tool(domain='pcb', annotations=write, structured_output=True)
    async def pcb_routing_apply(session: str, project_id: str, document_id: str, plan_id: str) -> dict[str, Any]:
        """Reject legacy plans lacking copper_proof. Recheck fresh pad and drill geometry and rounded clearances, then draw against unchanged PCB, back up, read back and run native DRC. Does not claim the whole board is routed or manufacturable."""
        return await request(settings, 'job.submit', {'operation': 'pcb.routing_apply', 'parameters': dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id, kind='pcb')})

    @registrar.tool(domain='pcb', annotations=read, structured_output=True)
    async def pcb_outline_plan(session: str, document_id: str, width_mm: float = 50, height_mm: float = 50, x_mm: float = 0, y_mm: float = 0) -> dict[str, Any]:
        """Plan a closed rectangular board in millimetres. Existing outlines are preserved and cause refusal. No writes."""
        return await request(settings, 'pcb.outline_plan', dict(session=session, document_id=document_id, width_mm=width_mm, height_mm=height_mm, x_mm=x_mm, y_mm=y_mm))

    @registrar.tool(domain='pcb', annotations=create, structured_output=True)
    async def pcb_outline_apply(session: str, project_id: str, document_id: str, plan_id: str) -> dict[str, Any]:
        """Create a planned board outline on unchanged PCB, back up, verify dimensions/closure and save. Inspect result.state."""
        return await request(settings, 'pcb.outline_apply', dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id))

    @registrar.tool(domain='pcb', annotations=read, structured_output=True)
    async def pcb_placement_plan(session: str, document_id: str, snapshot_id: str, board: dict[str, float], placements: list[dict[str, Any]], gap_mm: float = .25, edge_margin_mm: float = .25, critical_connections: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Preview unrouted PCB placement. board={width_mm,height_mm,x_mm,y_mm}; placements=[{ref,x_mm,y_mm,rotation?}] allows quarter turns. Optional critical_connections=[{from_ref,from_pad,to_ref,to_pad,max_mm}] requires pad geometry and same-net endpoints. Not a router."""
        return await request(settings, 'pcb.placement_plan', dict(session=session, document_id=document_id, snapshot_id=snapshot_id, board=board, placements=placements, gap_mm=gap_mm, edge_margin_mm=edge_margin_mm, critical_connections=critical_connections or []))

    @registrar.tool(domain='pcb', annotations=read, structured_output=True)
    async def pcb_placement_optimize(session: str, document_id: str, snapshot_id: str, board: dict[str, float], placements: list[dict[str, Any]], critical_connections: list[dict[str, Any]], fixed_refs: list[str], max_shift_mm: float = 2.5) -> dict[str, Any]:
        """Bounded local position optimization on a measured unrouted PCB. Fix anchors; minimize collisions and same-net critical pad distances. Starts a job that returns a guarded placement plan; never writes the board."""
        return await request(settings, 'job.submit', {'operation': 'pcb.placement_optimize', 'parameters': dict(session=session, document_id=document_id, snapshot_id=snapshot_id, board=board, placements=placements, critical_connections=critical_connections, fixed_refs=fixed_refs, max_shift_mm=max_shift_mm)})

    @registrar.tool(domain='pcb', annotations=read, structured_output=True)
    async def pcb_text_plan(session: str, document_id: str, board: dict[str, float], max_shift_mm: float = 6, preferred_positions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Plan PCB designator avoidance using real boxes on rectangular boards, including routed boards. Search around each owning footprint within max_shift_mm, normalize horizontal text, preserve content/font. Optional preferred_positions=[{ref,x_mm,y_mm}] reserves explicit label slots subject to collision and lock checks. Returns a job."""
        return await request(settings, 'job.submit', {'operation': 'pcb.text_plan', 'parameters': dict(session=session, document_id=document_id, board=board, max_shift_mm=max_shift_mm, preferred_positions=preferred_positions or [], kind='pcb')})

    @registrar.tool(domain='pcb', annotations=write, structured_output=True)
    async def pcb_text_apply(session: str, project_id: str, document_id: str, plan_id: str) -> dict[str, Any]:
        """Apply a ready PCB text plan with backup and exact source change verification; saves without moving copper, footprints or changing text/font."""
        return await request(settings, 'job.submit', {'operation': 'pcb.text_apply', 'parameters': dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id, kind='pcb')})

    @registrar.tool(domain='pcb', annotations=write, structured_output=True)
    async def pcb_placement_apply(session: str, project_id: str, document_id: str, plan_id: str) -> dict[str, Any]:
        """Start an initial PCB placement job. Backs up, verifies identity/pad nets and bounds, saves. Inspect job result.state; does not route copper."""
        return await request(settings, 'job.submit', {'operation': 'pcb.placement_apply', 'parameters': dict(session=session, project_id=project_id, document_id=document_id, plan_id=plan_id, kind='pcb')})

    @registrar.tool(domain='pcb', annotations=read, structured_output=False)
    async def pcb_view_image(session: str, document_id: str, region: dict[str, float] | None = None,
                             capture_mode: Literal['viewport', 'geometry'] = 'viewport'):
        """Native viewport pixels can be stale. Inspect state=needs_review, positioning and render_state. Use geometry for independent live footprint bounds and pad centers without zoom, activation or native refresh. Optional region={left,right,top,bottom} in mil with left<right, top>bottom. Only viewport moves the camera for a region. Neither image verifies persistence."""
        result = await request(settings, 'visual.image', dict(session=session, document_id=document_id, kind='pcb',
                                                               region=region, capture_mode=capture_mode))
        return [TextContent(type='text', text=json.dumps({k: v for k, v in result.items() if k != 'base64'}, ensure_ascii=False)),
                ImageContent(type='image', data=result['base64'], mime_type=result['mime'])]

    @registrar.tool(domain='pcb', annotations=read, structured_output=True)
    async def pcb_visual_review(session: str, document_id: str, board: dict[str, float]) -> dict[str, Any]:
        """Start a measured PCB footprint/visible-attribute collision and board-edge review. Real host boxes; not a substitute for manufacturing DRC or native image review."""
        return await request(settings, 'job.submit', {'operation': 'pcb.visual_review', 'parameters': dict(session=session, document_id=document_id, board=board, kind='pcb')})
