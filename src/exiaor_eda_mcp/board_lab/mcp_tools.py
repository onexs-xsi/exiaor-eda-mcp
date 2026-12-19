"""Self-contained MCP tool definitions for the Board Lab vertical slice."""
from __future__ import annotations

from typing import Any, Annotated, Literal
from pydantic import Field
from mcp.types import ToolAnnotations

from .routing_options import RoutingMode

DOMAIN = 'pcb'
FEATURE = 'board_lab'


def register(registrar, s, request) -> None:
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False)
    control = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=control, structured_output=True)
    async def board_lab_mirror(
        session: str,
        project_id: str,
        document_id: str,
        workbench_id: str | None = None,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        """Queue a read-only capture of an opened PCB. Read engineering_job_status for mirror_id, source fingerprint and coverage."""
        return await request(s, 'board_lab.submit', dict(session=session, project_id=project_id, document_id=document_id,
                             workbench_id=workbench_id, expected_revision=expected_revision))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_rules(
        mirror_id: str,
        net: str | None = None,
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> dict[str, Any]:
        """Read an existing mirror's official layer and net rules. Via minimums and maximums are reported when proven."""
        return await request(s, 'board_lab.rules', dict(mirror_id=mirror_id, net=net, offset=offset, limit=limit))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=control, structured_output=True)
    async def board_lab_place(
        mirror_id: str, component_ids: list[str], branch_id: str | None = None,
        action: Literal['move','flip','align','distribute','lock','key_layout','rule_place'] = 'move',
        dx_mm: float = 0, dy_mm: float = 0, rotation_deg: float = 0, grid_mm: float = 0,
        alignment: Literal['min_x','center_x','max_x','min_y','center_y','max_y'] = 'center_x',
        locked: bool = True, workbench_id: str | None = None, expected_revision: int | None = None,
        key_positions_mm: dict[str, list[float]] | None = None, mechanical: dict[str, Any] | None = None,
        placement_rules: dict[str, Any] | None = None, plan_token: str | None = None,
    ) -> dict[str, Any]:
        """Place components in a separate local PCB candidate. Units are mm and CCW degrees.
        rule_place previews a top-side array in component_ids order (+X then -Y). Provide placement_rules
        {columns, gap_mm, edge_mm, pitch_x_mm?, pitch_y_mm?, origin_mm?}. Zero pitch fits envelopes.
        After review, repeat unchanged with the returned plan_token to save locally within 5 minutes.
        For key_layout supply key_positions_mm mapping every selected component ID to its absolute [x,y]
        switch origin, +Y up. Supply mechanical={gap_mm, models:{component_id:{digest,hull,z}}} with
        SHA256 and local XY convex hull and Z range of the registered meshes in mm. Review DRC."""
        return await request(s, 'board_lab.place', dict(
            mirror_id=mirror_id, branch_id=branch_id, component_ids=component_ids, action=action,
            dx_mm=dx_mm, dy_mm=dy_mm, rotation_deg=rotation_deg, grid_mm=grid_mm, alignment=alignment,
            key_positions_mm=key_positions_mm, mechanical=mechanical, placement_rules=placement_rules, plan_token=plan_token,
            locked=locked, workbench_id=workbench_id, expected_revision=expected_revision))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=control, structured_output=True)
    async def board_lab_route(
        mirror_id: str, nets: list[str] | None = None, branch_id: str | None = None,
        action: Literal['route','ripup','via','differential','match_length','clean_routes','rule_route'] = 'route', feature_ids: list[str] | None = None,
        bounds_mm: tuple[float,float,float,float] | None = None, corners: Literal[45,90] | None = None,
        guide: list[tuple[float,float]] | None = None, guide_width_mm: float = 1,
        layers: list[str] | None = None, width_mm: float | None = None, allow_vias: bool = True,
        step_mm: float = .075, timeout_s: float = 8, at_mm: tuple[float,float] | None = None,
        rebuild_pours: bool = False,
        workbench_id: str | None = None, expected_revision: int | None = None,
        manufacturing_profile: Literal['jlcpcb_multilayer_1oz'] | None = None,
        routing_mode: RoutingMode | None = None,
        via_diameter_mm: float | None = None, via_hole_mm: float | None = None,
        group: str | None = None, gap_mm: float | None = None, tolerance_mm: float | None = None,
        target_mm: float | None = None, amplitude_mm: float | None = None, max_uncoupled_mm: float | None = None,
        plan_token: str | None = None,
    ) -> dict[str, Any]:
        """Route from pad centers, route a coupled pair, match a point-to-point group, clean old routes, add a via or rip up copper. Length and edge gaps use mm.
        rule_route previews 1-8 ordinary nets using board rules, optional layers and allow_vias.
        After review repeat unchanged with plan_token within 5 minutes to save a local candidate."""
        return await request(s, 'board_lab.route', dict(
            mirror_id=mirror_id, branch_id=branch_id, nets=nets, action=action, feature_ids=feature_ids, plan_token=plan_token,
            bounds_mm=bounds_mm, corners=corners, guide=guide, guide_width_mm=guide_width_mm, layers=layers,
            width_mm=width_mm, allow_vias=allow_vias, step_mm=step_mm, timeout_s=timeout_s, at_mm=at_mm,
            rebuild_pours=rebuild_pours, manufacturing_profile=manufacturing_profile, routing_mode=routing_mode,
            via_diameter_mm=via_diameter_mm, via_hole_mm=via_hole_mm,
            group=group, gap_mm=gap_mm, tolerance_mm=tolerance_mm, target_mm=target_mm,
            amplitude_mm=amplitude_mm, max_uncoupled_mm=max_uncoupled_mm, workbench_id=workbench_id, expected_revision=expected_revision))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=control, structured_output=True)
    async def board_lab_repour(
        mirror_id: str, branch_id: str | None = None, layers: list[str] | None = None,
        workbench_id: str | None = None, expected_revision: int | None = None,
        manufacturing_profile: Literal['jlcpcb_multilayer_1oz'] | None = None,
    ) -> dict[str, Any]:
        """Rebuild solid, direct-connect copper pours into an offline branch. By default rebuild all physical copper layers."""
        return await request(s, 'board_lab.repour', dict(mirror_id=mirror_id, branch_id=branch_id, layers=layers,
                             workbench_id=workbench_id, expected_revision=expected_revision,
                             manufacturing_profile=manufacturing_profile))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_drc(
        mirror_id: str, branch_id: str | None = None, offset: int = 0, limit: int = 100,
        annular_min_mm: float | None = None, hole_gap_mm: float | None = None,
        equal_length_tolerances_mm: dict[str,float] | None = None,
        manufacturing_profile: Literal['jlcpcb_multilayer_1oz'] | None = None,
        return_paths: dict[str, Any] | None = None,
        pad_contacts: bool = False,
    ) -> dict[str, Any]:
        """Check local DRC and optionally include fabrication geometry, reference planes or weak SMT pad contacts."""
        return await request(s, 'board_lab.drc', dict(
            mirror_id=mirror_id, branch_id=branch_id, offset=offset, limit=limit,
            annular_min_mm=annular_min_mm, hole_gap_mm=hole_gap_mm,
            equal_length_tolerances_mm=equal_length_tolerances_mm, manufacturing_profile=manufacturing_profile,
            return_paths=return_paths, pad_contacts=pad_contacts))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_score(
        mirror_id: str, branch_id: str | None = None,
        preset: Literal['general','power','highspeed','compact'] = 'general',
        weights: list[float] | None = None, context: dict | None = None,
    ) -> dict[str, Any]:
        """Measure five dimensions and 21 metrics on a local snapshot. Missing engineering context remains visible."""
        return await request(s, 'board_lab.score', dict(
            mirror_id=mirror_id, branch_id=branch_id, preset=preset, weights=weights, context=context))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_compare(
        mirror_id: str, branch_id: str, preset: Literal['general','power','highspeed','compact'] = 'general',
        weights: list[float] | None = None, context: dict | None = None,
    ) -> dict[str, Any]:
        """Compare an immutable local candidate against its own source mirror under the same scoring context."""
        return await request(s, 'board_lab.compare', dict(
            mirror_id=mirror_id, branch_id=branch_id, preset=preset, weights=weights, context=context))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_pours(mirror_id: str, branch_id: str | None = None) -> dict[str, Any]:
        """Inspect pour outlines, measured copper islands, and unavailable fill on a saved board."""
        return await request(s, 'board_lab.pours', dict(mirror_id=mirror_id, branch_id=branch_id))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_clearance(
        mirror_id: str, branch_id: str | None = None, step_mm: float = .05, layers: list[str] | None = None,
        at_mm: list[tuple[float, float]] | None = None, engine: Literal['auto', 'cpu', 'cuda'] = 'auto',
    ) -> dict[str, Any]:
        """Sample a layer-local clearance grid in mm. Unknown fill remains flagged and exact DRC is separate."""
        return await request(s, 'board_lab.clearance', dict(mirror_id=mirror_id, branch_id=branch_id,
                             step_mm=step_mm, layers=layers, at_mm=at_mm, engine=engine))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=control, structured_output=True)
    async def board_lab_explore(
        mirror_id: str, branch_id: str | None = None, nets: list[str] | None = None,
        component_ids: list[str] | None = None, population: int = 256, radius_mm: float = .25,
        top: int = 4, timeout_s: float = 12, preset: Literal['general','power','highspeed','compact'] = 'general',
        workbench_id: str | None = None, expected_revision: int | None = None,
    ) -> dict[str, Any]:
        """Search bounded placement and routing alternatives and retain offline candidates checked by local DRC."""
        return await request(s, 'board_lab.explore', dict(mirror_id=mirror_id, branch_id=branch_id, nets=nets,
                             component_ids=component_ids, population=population, radius_mm=radius_mm, top=top,
                             timeout_s=timeout_s, preset=preset, workbench_id=workbench_id, expected_revision=expected_revision))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_branches(mirror_id: str, offset: int = 0, limit: int = 128) -> dict[str, Any]:
        """List local candidate history with parent IDs and pagination."""
        return await request(s, 'board_lab.branches', dict(mirror_id=mirror_id, offset=offset, limit=limit))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=control, structured_output=True)
    async def board_lab_merge(
        mirror_id: str, branch_id: str, other_branch_id: str, workbench_id: str | None = None,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        """Merge nonconflicting local branches from their common ancestor, then verify the combined geometry."""
        return await request(s, 'board_lab.merge', dict(mirror_id=mirror_id, branch_id=branch_id,
                             other_branch_id=other_branch_id, workbench_id=workbench_id, expected_revision=expected_revision))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=control, structured_output=True)
    async def board_lab_apply_plan(
        mirror_id: str, branch_id: str, source_fingerprint: str, propose: bool = False,
        plan_id: str | None = None, proposal_id: str | None = None, workbench_id: str | None = None,
    ) -> dict[str, Any]:
        """Create an offline review plan, or replay a saved plan against the same mirror. This operation is local-only."""
        return await request(s, 'board_lab.apply_plan', dict(mirror_id=mirror_id, branch_id=branch_id,
                             source_fingerprint=source_fingerprint, propose=propose, plan_id=plan_id,
                             proposal_id=proposal_id, workbench_id=workbench_id))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_exchange(mirror_id: str, branch_id: str | None = None) -> dict[str, Any]:
        """Export a checksummed canonical Board IR artifact without native project or primitive bindings."""
        return await request(s, 'board_lab.exchange', dict(mirror_id=mirror_id, branch_id=branch_id))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_library(
        query: str = '', archived: bool = False, favorites: bool = False, offset: int = 0, limit: int = 30,
    ) -> dict[str, Any]:
        """Find captured PCBs by board, project, fingerprint, alias, tag or note. Returns one page with total and next_offset."""
        return await request(s, 'board_lab.summaries', dict(query=query, archived=archived, favorites=favorites, offset=offset, limit=limit))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=control, structured_output=True)
    async def board_lab_annotate(
        mirror_id: str, alias: str | None = None, note: str | None = None, tags: list[str] | None = None,
        favorite: bool | None = None, archived: bool | None = None, workbench_id: str | None = None,
        expected_revision: int | None = None, map_action: Literal['list','add','remove'] | None = None,
        branch_id: str | None = None, layer: str | None = None, at_mm: tuple[float,float] | None = None,
        note_id: str | None = None, feature_id: str | None = None,
    ) -> dict[str, Any]:
        """Update mirror metadata, or manage coordinate-based review notes on a specific immutable version."""
        if map_action:
            return await request(s, 'board_lab.map_notes', dict(action=map_action, mirror_id=mirror_id, branch_id=branch_id,
                                 layer=layer, at_mm=at_mm, text=note, note_id=note_id, feature_id=feature_id,
                                 workbench_id=workbench_id, expected_revision=expected_revision))
        fields = dict(mirror_id=mirror_id, alias=alias, note=note, tags=tags, favorite=favorite, archived=archived,
                      workbench_id=workbench_id, expected_revision=expected_revision)
        return await request(s, 'board_lab.label', {k: v for k, v in fields.items() if v is not None})

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_metrics(mirror_id: str, branch_id: str | None = None, quality: bool = False) -> dict[str, Any]:
        """Measure a specific board version. Includes connectivity, open connections, pad contact, scoped compliance, coverage and optional score."""
        return await request(s, 'board_lab.metrics', dict(mirror_id=mirror_id, branch_id=branch_id, quality=quality))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_layer_overlay(
        mirror_id: str, layer: str, mode: Literal['density','clearance','reference'], branch_id: str | None = None,
        signal: str | None = None, reference: str | None = None,
    ) -> dict[str, Any]:
        """Measure layer-local copper occupancy, sampled clearance margins, or geometric signal projection onto adjacent reference copper."""
        return await request(s, 'board_lab.overlay', dict(mirror_id=mirror_id, branch_id=branch_id, layer=layer,
                             mode=mode, signal=signal, reference=reference))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_diff(
        mirror_id: str, branch_id: str | None = None, base_mirror_id: str | None = None,
        base_branch_id: str | None = None, offset: int = 0, limit: int = 100, include_metrics: bool = False,
        issue_kind: Literal['drc','contact','fab'] | None = None, change: Literal['new','worsened','resolved','existing'] | None = None,
        severity: str | None = None,
    ) -> dict[str, Any]:
        """Compare geometry and measured quality, or classify findings as new, worsened, resolved or existing for two versions of the same PCB."""
        options = dict(mirror_id=mirror_id, branch_id=branch_id, base_mirror_id=base_mirror_id, base_branch_id=base_branch_id,
                       offset=offset, limit=limit)
        if issue_kind:
            return await request(s, 'board_lab.issue_changes', dict(**options, kind=issue_kind, state=change, severity=severity))
        return await request(s, 'board_lab.diff', dict(**options, include_metrics=include_metrics))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=control, structured_output=True)
    async def board_lab_edit_geometry(
        mirror_id: str, action: Literal['draw','vertex','move'], branch_id: str | None = None,
        preview: bool = True, feature_id: str | None = None, vertex: int | None = None,
        points_mm: list[tuple[float,float]] | None = None, at_mm: tuple[float,float] | None = None,
        from_mm: tuple[float,float] | None = None, net: str | None = None, layer: str | None = None,
        width_mm: float | None = None, workbench_id: str | None = None, expected_revision: int | None = None,
    ) -> dict[str, Any]:
        """Preview a direct track or through-via edit against an immutable version. Set preview=false to retain a local candidate after checks."""
        return await request(s, 'board_lab.geometry', dict(mirror_id=mirror_id, branch_id=branch_id, action=action,
                             preview=preview, feature_id=feature_id, vertex=vertex, points_mm=points_mm, at_mm=at_mm,
                             from_mm=from_mm, net=net, layer=layer, width_mm=width_mm, workbench_id=workbench_id,
                             expected_revision=expected_revision))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=read, structured_output=True)
    async def board_lab_resources(
        mirror_id: str | None = None, run_id: str | None = None, workbench_id: str | None = None, history: bool = False,
    ) -> dict[str, Any]:
        """Read measured host and process load, optional GPU telemetry and per-round distributions for a routing run."""
        return await request(s, 'board_lab.resources', dict(mirror_id=mirror_id, run_id=run_id, workbench_id=workbench_id, history=history))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=control, structured_output=True)
    async def board_lab_writeback(
        action: Literal['plan','submit','status','history','recovery'], mirror_id: str | None = None, branch_id: str | None = None,
        plan_id: str | None = None, session: str | None = None, project_id: str | None = None,
        document_id: str | None = None, workbench_id: str | None = None,
    ) -> dict[str, Any]:
        """Review a local copper diff, request approval at the named desktop, or read the writeback receipt. Only the desktop reviewer can authorize execution."""
        return await request(s, 'board_lab.writeback.' + action, dict(mirror_id=mirror_id, branch_id=branch_id, plan_id=plan_id,
                             session=session, project_id=project_id, document_id=document_id, workbench_id=workbench_id))

    @registrar.tool(domain=DOMAIN, feature=FEATURE, annotations=control, structured_output=True)
    async def board_lab_routing_experiment(
        mirror_id: str, action: Literal['view','configure','start','pause','resume','cancel','compare'] = 'view', run_id: str | None = None,
        base_run_id: str | None = None,
        branch_id: str | None = None, profile: dict | None = None, workbench_id: str | None = None,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        """Run local routing experiments or compare evidence, per-net failures and timings. Only comparable completed runs may report a speed ratio."""
        return await request(s, 'board_lab.experiment.' + action, dict(mirror_id=mirror_id, run_id=run_id, base_run_id=base_run_id,
                             branch_id=branch_id, profile=profile, workbench_id=workbench_id, expected_revision=expected_revision))
