"""Personal library, custom symbol/footprint/device and 3D model MCP tools."""
import json
from typing import Annotated, Any, Literal
from pydantic import Field
from mcp.types import ToolAnnotations, TextContent, ImageContent

from .mcp_models import LibraryReference, ProcurementProperties, SmallLimit, FirstPage, Offset, Finite, payload
from .symbol_edit_workflows import SymbolPinEdit


def register(registrar, settings, request):
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False)
    create = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)
    view = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_libraries(session: str) -> dict[str, Any]:
        """List personal/available library UUIDs and the last selected library. Does not create library assets."""
        return await request(settings, 'library.libraries', {'session': session})

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_model_search(session: str, library_uuid: str, keyword: Annotated[str, Field(max_length=128)] = '', page: FirstPage = 1, limit: SmallLimit = 10) -> dict[str, Any]:
        """Return up to 10 compact 3D model candidates in an explicit library (default 10). Native 100-item pages stay local. page must be 1; only use library_model_search_more with a reason when all current candidates are unsuitable. UUIDs are metadata references, not verified mesh fit."""
        return await request(settings, 'library.model_search', dict(session=session, library_uuid=library_uuid, keyword=keyword, page=page, limit=limit))

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_model_search_more(session: str, cursor: str, reason: Annotated[str, Field(min_length=8, max_length=800)]) -> dict[str, Any]:
        """Continue a model search only after all current candidates are unsuitable; explain why. Same-session cursor retains library/query and removes repeats. Each batch <=10; scan_limit is not exhaustion, refine_query means narrow the query."""
        return await request(settings, 'library.model_search_more', dict(session=session, cursor=cursor, reason=reason))

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_model_inspect(session: str, library_uuid: str, uuid: str) -> dict[str, Any]:
        """Read and archive exact 3D model metadata. Public API has no standalone mesh export; this does not verify model geometry or appearance."""
        return await request(settings, 'library.model_inspect', dict(session=session, library_uuid=library_uuid, uuid=uuid))

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_file_plan(library_uuid: str, path: str, sha256: str, name: str, source: str) -> dict[str, Any]:
        """Plan a single-device .elibz geometry reconstruction using official primitives. Supports one centered rectangular symbol with equal-length orthogonal pins and plain top-SMD/plated-THT pads or round NPTH holes; unsupported graphics/resources fail. Native font/style defaults apply. Does not import mesh or reuse foreign UUIDs. Apply with library_apply, import STEP separately and fit/bind explicitly."""
        return await request(settings, 'library.file_plan', dict(library_uuid=library_uuid, path=path, sha256=sha256, name=name, source=source))

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_model_fit_plan(session: str, library_uuid: str, uuid: str, source: str,
                                     model_ref: LibraryReference, path: str, sha256: str,
                                     model_bounds_mm: dict[str, Any], anchors: list[dict[str, Any]],
                                     rotation_zxy_deg: Annotated[list[Finite], Field(min_length=3, max_length=3)] | None = None, mount_z_mm: Finite = 0,
                                     scale: Finite = 1, tolerance_mm: Finite = .01) -> dict[str, Any]:
        """Plan device/model binding from a hashed source STEP, supplied min/max XYZ bounds and anchors [{pad_number,model_mm:[x,y,z],pad_id?}] (exact exported pad_id required for repeated pad numbers). Reads saved native pads; preserves aspect ratio, uses official Z/X/Y fields and centered-XY/bottom-Z normalization. Default fits yaw with at least two horizontal anchors; explicit single-axis rotations are supported, mixed axes rejected pending native verification. Returns a library_device_update_apply plan plus residuals/evidence. No writes. Supplied geometry and metadata are not native mesh verification."""
        return await request(settings, 'library.model_fit_plan', dict(session=session, library_uuid=library_uuid, uuid=uuid, source=source,
                             model_ref=payload(model_ref), path=path, sha256=sha256, model_bounds_mm=model_bounds_mm, anchors=anchors,
                             rotation_zxy_deg=rotation_zxy_deg, mount_z_mm=mount_z_mm, scale=scale, tolerance_mm=tolerance_mm))

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_model_import_plan(session: str, library_uuid: str, path: str, name: str, source: str, sha256: str) -> dict[str, Any]:
        """Plan a personal-library import from an explicit absolute .step/.stp file or ZIP containing one flat STEP file. Input <=20 MiB; ZIP member <=24 MiB. Verifies SHA-256, size, format, provenance and duplicate name without writing. Runtime >=0.1.71."""
        return await request(settings, 'library.model_import_plan', dict(session=session, library_uuid=library_uuid,
                             path=path, name=name, source=source, sha256=sha256))

    @registrar.tool(domain='library', annotations=create, structured_output=True)
    async def library_model_import_apply(session: str, plan_id: str) -> dict[str, Any]:
        """Import one planned STEP/STP file or one flat single-STEP ZIP as a persistent, journaled job. Never replay uncertain imports. Returns the personal-library model reference after native metadata readback; mesh appearance still requires inspection."""
        return await request(settings, 'job.submit', {'operation': 'library.model_import_apply', 'parameters': dict(session=session, plan_id=plan_id)})

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_device_update_plan(session: str, library_uuid: str, uuid: str, source: str,
                                         model_ref: LibraryReference | None = None, transform: Annotated[list[Finite], Field(min_length=9, max_length=9)] | None = None,
                                         properties: ProcurementProperties | None = None, classification: list[str] | None = None,
                                         model_name: str | None = None, copy_model: bool = True) -> dict[str, Any]:
        """Plan a scoped personal-device update with fresh metadata/export backup. Optional model_ref={uuid,libraryUuid} is copied locally if foreign unless copy_model=False explicitly reuses the existing reference; transform has 9 native values (size XYZ in mil, rotation Z/X/Y degrees, offset XYZ in mil), including native zero Z sentinel. Model fit needs explicit source evidence. properties allows manufacturer/manufacturerId/supplier/supplierId/Datasheet only. Preserves symbol, footprint, name and category. No writes; runtime >=0.1.53."""
        args = dict(session=session, library_uuid=library_uuid, uuid=uuid, source=source)
        args.update({k: v for k, v in dict(model_ref=payload(model_ref) if model_ref else None, transform=transform, properties=payload(properties) if properties else None,
                    classification=classification, model_name=model_name, copy_model=copy_model).items() if v is not None})
        return await request(settings, 'library.device_update_plan', args)

    @registrar.tool(domain='library', annotations=write, structured_output=True)
    async def library_device_update_apply(session: str, plan_id: str) -> dict[str, Any]:
        """Apply one fresh device-update plan as a persistent job. Copies or reuses the exact model reference according to the saved plan, journals each mutation, patches only planned model/procurement attributes, verifies independent export and unchanged symbol/footprint bytes. Repeated apply returns receipt, never replays or resumes uncertain writes. Inspect updated/partial, warnings and mesh_verified=false."""
        return await request(settings, 'job.submit', {'operation': 'library.device_update_apply', 'parameters': dict(session=session, plan_id=plan_id)})

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_device_footprint_plan(session: str, library_uuid: str, uuid: str, source: str,
                                            footprint_ref: LibraryReference, description: str | None = None,
                                            footprint_description: str | None = None) -> dict[str, Any]:
        """Plan an exact personal-device default-footprint rebind with fresh source/metadata/export backups. footprint_ref must resolve in the same personal library. Validates all pin/pad mappings, retaining repeated same-number pads. Optional descriptions change metadata only; geometry, symbol and project instances remain untouched. No writes; runtime >=0.1.144."""
        args = dict(session=session, library_uuid=library_uuid, uuid=uuid, source=source, footprint_ref=payload(footprint_ref))
        args.update({k: v for k, v in dict(description=description, footprint_description=footprint_description).items() if v is not None})
        return await request(settings, 'library.device_footprint_plan', args)

    @registrar.tool(domain='library', annotations=write, structured_output=True)
    async def library_device_footprint_apply(session: str, plan_id: str) -> dict[str, Any]:
        """Apply one saved default-footprint/description plan as a persistent job. Rechecks exact library assets, journals each mutation and verifies independent exports plus unchanged geometry. Repeated apply returns its receipt without replay; inspect updated/partial and warnings. Does not modify placed project instances."""
        return await request(settings, 'job.submit', {'operation': 'library.device_footprint_apply', 'parameters': dict(session=session, plan_id=plan_id)})

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_merge_plan(session: str, library_uuid: str, source_names: list[str], target_name: str = 'otool_eda') -> dict[str, Any]:
        """Preview exact case-sensitive personal-library group merge for devices, symbols and footprints. Preserves children and asset identity. Requires runtime >=0.1.50. No writes."""
        return await request(settings, 'library.merge_plan', dict(session=session, library_uuid=library_uuid, source_names=source_names, target_name=target_name))

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_device_delete_plan(session: str, library_uuid: str, uuid: str, name: str) -> dict[str, Any]:
        """Back up and plan deletion of exactly one named EXIAOR-created personal device. Requires its completed local creation receipt, exact name/library/UUID and native creation marker. Keeps associated symbols, footprints, models and project copies. No native writes; runtime >=0.1.85. Use only when the user requests this device's deletion."""
        return await request(settings, 'library.device_delete_plan', dict(session=session, library_uuid=library_uuid, uuid=uuid, name=name))

    @registrar.tool(domain='library', annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True), structured_output=True)
    async def library_device_delete_apply(session: str, plan_id: str) -> dict[str, Any]:
        """Delete only the exact device from its fresh saved deletion plan as a persistent job. Rechecks metadata/export and dependencies, backs up, calls official lib_Device.delete once and verifies absence plus unchanged dependency metadata. Repeated apply returns the durable receipt without writes; never resumes uncertain deletion. Inspect deleted/delete_partial and backup artifacts."""
        return await request(settings, 'job.submit', {'operation': 'library.device_delete_apply', 'parameters': dict(session=session, plan_id=plan_id)})

    @registrar.tool(domain='library', annotations=write, structured_output=True)
    async def library_merge_apply(session: str, plan_id: str) -> dict[str, Any]:
        """Apply a fresh merge plan as a persistent job: back up exports, migrate classification only, verify content/associations, remove verified empty sources. Repeated apply returns receipt without writes; never resumes uncertain writes. Inspect merged/partial and warnings."""
        return await request(settings, 'job.submit', {'operation': 'library.merge_apply', 'parameters': {'session': session, 'plan_id': plan_id}})

    @registrar.tool(domain='library', annotations=write, structured_output=True)
    async def library_merge_repair_name(session: str, plan_id: str, kind: Literal['footprint', 'symbol'], uuid: str) -> dict[str, Any]:
        """Restore only a case-only symbol/footprint native name-label side effect of this plan's acknowledged category migration. Requires original backup and unchanged native contents/other metadata. Returns a verified job; never replays a repair. Replan remaining category migration afterward."""
        return await request(settings, 'job.submit', {'operation': 'library.merge_repair_name', 'parameters': dict(session=session, plan_id=plan_id, kind=kind, uuid=uuid)})

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_plan(spec: dict, library_uuid: str = '') -> dict[str, Any]:
        """Plan a new symbol/footprint/device and create a local SVG preview; no EDA writes. spec: {kind,name,source,classification?,designator?,mechanical?:boolean,symbol?:{pins:[{number,name?,side?,type?,offset?,group?}],width?,height?,pin_pitch?,pin_length?,fill_color?:#RRGGBB,top_pin_reason?,bottom_pin_reason?},footprint?:{pads:[{number,x,y,width,height,kind:tht|smd,drill?,slot?:{width,length,rotation?},shape:ellipse|rect|oval,rotation?,side?:top|bottom,corner_radius?,mask_expansion?:{topSolderMask?,bottomSolderMask?,topPasteMask?,bottomPasteMask?},suppress_mask?:boolean,suppress_paste?:boolean}],apertures?:[{kind:solder_mask|paste,pads:[numbers],points:[[x,y],...]}],connected_pad_groups?:[[numbers]],outlines?:[{layer:3|4|11|13|48,width,points:[[x,y],...]}],holes?:[{x,y,diameter}],cutouts?:[{x,y,diameter}],keepouts?:[{x,y,diameter,rules:[vias|tracks|fills|pours|planes|components]}],body?:{width,height,x?,y?},clearance?,annular_ring?,silk_clearance?},symbol_ref?:{uuid,libraryUuid},footprint_ref?:{uuid,libraryUuid}}. mechanical:true permits zero-pin/zero-pad assets with actual holes/cutouts; no electrical contacts allowed. Cutouts are native circular multilayer board-removal fills, including intersection with a board edge. Keepouts are native multilayer circular prohibition regions, not drawn outlines. Footprint mm, symbol 10mil; slots have finished width/overall length and rotation relative to pad; SMD side defaults top, THT spans both sides. Repeated numbers retain every physical pad and permit same-pin copper overlap; identical number/centre/layer contacts are refused. Number-addressed custom apertures/groups require unique pad numbers. Opposite-side SMD pads may overlap. Explicit connected_pad_groups permit touching common copper; verify equal nonempty networks when placing/updating a PCB. Mask expansion and recipe corner_radius are mm; native RECT[3] is percent of half the shorter side (0..100), converted by the adapter, while width/height remain mil. Export inspection reports this unit exception and decoded corner_radius_mm. Old rounded-pad plans require replanning before apply/resume. Null rule inheritance differs from explicit zero. Suppressed automatic mask/paste requires complete explicit bounded apertures assigned to those pads. Custom SMD mask overrides require both active-side solder and paste values (or complete explicit suppression apertures); the native encoding supplies all four finite fields. THT custom mask overrides are unsupported; omitted overrides retain native rules. Aperture points, outlines and pad centres share the same footprint coordinate frame and Y sign. Native source/export/reopen checks include every manufacturing fill. Outlines are exact straight segments; use sufficiently sampled curves explicitly, no automatic smoothing. Optional pin offset sets Y on left/right or X on top/bottom, on the 5-unit grid. group names preserve functional ordering and add 10-unit inter-group gaps to automatic offsets. Advisory defaults prefer left/right, top for an explained user/peripheral need, bottom for ground/NC. Explicit user layout overrides are preserved; missing top_pin_reason/bottom_pin_reason produces advice, not a geometry prohibition. symbol_design_review is advisory; inspect native saved copies. source must explain dimensional/pin provenance. References and new geometry are exclusive per asset. Omitted library uses last successful target. Replan edited inputs before apply."""
        return await request(settings, 'library.plan', {'spec': spec, 'library_uuid': library_uuid})

    @registrar.tool(domain='library', annotations=write, structured_output=True)
    async def library_apply(session: str, plan_id: str, resume: bool = False, repair_classification: bool = False,
                            save_project_id: str | None = None, save_schematic_id: str | None = None,
                            accept_native_via_limit: bool = False) -> dict[str, Any]:
        """Create NEW assets from a saved plan in its selected library; never overwrite unrelated assets. Returns a job. Default reapply returns the receipt without writes. resume=True recovers only this plan's tagged partial objects after inspecting geometry; unknown writes are never replayed. repair_classification=True rechecks a completed standalone symbol/footprint against its saved export and creation marker, then repairs only its exact category; no create, drawing or saving. New geometry creation checks classification again after native save/reopen. Optional save_project_id/save_schematic_id restrict current-host Save All to the owned library editor and that explicit schematic. Inspect result.state, warnings, saved exports and reopen checks."""
        """accept_native_via_limit explicitly resumes an owned partial mechanical plan with native track/fill/pour/plane keepout only. Original specification and receipts remain archived; descriptions disclose that vias require PCB local rules and edge cutouts require outline conversion. Use only after the user accepts this host limitation."""
        return await request(settings, 'job.submit', {'operation': 'library.apply', 'parameters': {
            'session': session, 'plan_id': plan_id, 'resume': resume, 'repair_classification': repair_classification,
            'save_project_id': save_project_id, 'save_schematic_id': save_schematic_id,
            'accept_native_via_limit': accept_native_via_limit}})

    @registrar.tool(domain='library', annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True), structured_output=True)
    async def library_remove_test_assets(session: str, plan_id: str) -> dict[str, Any]:
        """Delete only an OTool_Test_ plan's recorded owned library assets and explicitly recorded authorized test-project copies. Returns a job. Back up exports, reject live references, delete devices before dependencies, and verify absence. Never deletes reused assets/classifications or repeats an uncertain deletion. Remove test schematic/PCB instances first; project copies require the authorized project active and no other EDA session on it. Rerun only reconciles the durable receipt. Inspect deleted/delete_partial and backup artifacts. Requires runtime >=0.1.28."""
        return await request(settings, 'job.submit', {'operation': 'library.remove_test_assets', 'parameters': {'session': session, 'plan_id': plan_id}})

    @registrar.tool(domain='library', annotations=read, structured_output=True)
    async def library_inspect(session: str, library_uuid: str, kind: Literal['symbol', 'footprint', 'device'], uuid: str, editor: bool = False) -> dict[str, Any]:
        """Read an exact saved library asset and export it. Returns metadata, export artifact and native image artifact where available. editor=True also opens its editor read-only and restores previous focus, leaving existing tabs intact. Never changes geometry."""
        return await request(settings, 'library.inspect', dict(session=session, library_uuid=library_uuid, kind=kind, uuid=uuid, editor=editor))

    @registrar.tool(domain='library', annotations=read)
    async def library_preview(plan_id: str) -> list[TextContent | ImageContent]:
        """Display the local symbol/footprint plan as a PNG before saving. This is a plan preview, not an EDA persistence or manufacturing check."""
        result = await request(settings, 'library.preview', {'plan_id': plan_id})
        return [TextContent(type='text', text=json.dumps({k: v for k, v in result.items() if k != 'base64'}, ensure_ascii=False)),
                ImageContent(type='image', data=result['base64'], mimeType=result['mime'])]

    @registrar.tool(domain='library', annotations=view, structured_output=True)
    async def library_symbol_inspect(session: str, library_uuid: str, uuid: str, offset: Offset = 0,
                                     limit: Annotated[int, Field(ge=1, le=100)] = 10) -> dict[str, Any]:
        """Inspect an existing personal symbol's exact source pin IDs/names/numbers/electrical type/geometry and preview. Opens/restores the symbol tab. Geometry uses source coordinate axes, not public API Y. Pin findings are bounded; library identity and complete source are saved locally."""
        return await request(settings, 'library.symbol_inspect', dict(session=session, library_uuid=library_uuid, uuid=uuid, offset=offset, limit=limit))

    @registrar.tool(domain='library', annotations=view, structured_output=True)
    async def library_symbol_edit_plan(session: str, library_uuid: str, uuid: str,
                                       updates: Annotated[list[SymbolPinEdit], Field(min_length=1, max_length=32)]) -> dict[str, Any]:
        """Plan point edits of existing personal-library symbol pins: name, number, electrical type and source-coordinate translation with attached labels. Preserve remaining source and identity. No body reshape/new pins or implicit placed-instance/pad-map update. Preview the exact source before apply."""
        return await request(settings, 'library.symbol_edit_plan', dict(session=session, library_uuid=library_uuid, uuid=uuid, updates=[row.model_dump(exclude_unset=True) for row in updates]))

    @registrar.tool(domain='library', annotations=write, structured_output=True)
    async def library_symbol_edit_apply(session: str, plan_id: str) -> dict[str, Any]:
        """Apply a saved fresh symbol edit once in its original session, after source/export backup and save-scope preflight. Close/reopen and compare complete persisted source. Does not automatically update placed instances or pin-pad mappings. Persistent job; uncertain save is not replayed."""
        return await request(settings, 'job.submit', {'operation': 'library.symbol_edit_apply', 'parameters': dict(session=session, plan_id=plan_id)})
