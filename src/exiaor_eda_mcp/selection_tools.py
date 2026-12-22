"""Component selection, placement, instance inspection and LCSC catalog/BOM/datasheet MCP tools."""
import base64
import json
from pathlib import Path
from typing import Annotated, Any, Literal
from pydantic import Field
from mcp.types import ToolAnnotations, TextContent, ImageContent

from .selection_models import DeviceProperties, SelectionFilter
from .mcp_models import ComponentPlacement, SmallLimit, FirstPage, payload


def register(registrar, settings, request):
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=False)
    create = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)

    @registrar.tool(domain='selection', annotations=read, structured_output=True)
    async def component_inspect_instance(session: str, project_id: str, document_id: str, primitive_id: str) -> dict[str, Any]:
        """Inspect an existing ordinary schematic instance using project-local Device/Symbol/Footprint UUIDs and independently exported source identities. The requested page must already be active: no activation or EDA writes. Returns original and project library reference pairs, saved symbol/footprint exports, and exact pin/pad-number mapping. Missing footprint is explicit, never a verified PCB mapping. Zero-pin mechanical objects are unsupported. Native getter reference pairs may mix project UUIDs and original library UUIDs; do not reuse them directly."""
        return await request(settings, 'component.inspect_instance', dict(session=session, project_id=project_id, document_id=document_id, primitive_id=primitive_id))

    @registrar.tool(domain='selection', annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True), structured_output=True)
    async def component_pin_no_connect(session: str, project_id: str, document_id: str, primitive_id: str, pin_number: str, enabled: bool = True) -> dict[str, Any]:
        """Set one ordinary schematic component pin's explicit NC flag. Requires exact page/component/pin; unchanged flags return without writes. Backs up before one native call and verifies all pin identities, coordinates and metadata plus component metadata. Does not create wires, plan networks, save the document or retry uncertain writes. Inspect updated/unchanged/needs_review and backup_id."""
        return await request(settings, 'component.pin_no_connect', dict(session=session, project_id=project_id, document_id=document_id,
                             primitive_id=primitive_id, pin_number=pin_number, enabled=enabled))

    @registrar.tool(domain='selection', annotations=read, structured_output=True)
    async def component_inspect(session: str, uuid: str, libraryUuid: str, supplierId: str = '', document_id: str = '', refresh: bool = False) -> dict[str, Any]:
        """Read official symbol subparts, complete pin numbers and effective device properties before placement. refresh bypasses the session symbol cache. Does not create a component."""
        return await request(settings, 'component.inspect', dict(session=session, uuid=uuid, libraryUuid=libraryUuid, supplierId=supplierId, document_id=document_id, refresh=refresh))

    @registrar.tool(domain='selection', annotations=read, structured_output=True)
    async def lcsc_bom_audit(path: str, sheet: str = '', encoding: Literal['auto', 'utf-8-sig', 'utf-16', 'gb18030'] = 'auto') -> dict[str, Any]:
        """Audit a local CSV/XLSX BOM (<=10000 rows), group exact C numbers/quantities and report missing codes, invalid quantities and identity conflicts. Returns <=10 line previews; full rows remain local. XLSX formulas and ambiguous sheets fail. No uploads, network requests, substitutions or purchases."""
        return await request(settings, 'lcsc.bom_audit', dict(path=path, sheet=sheet, encoding=encoding))

    @registrar.tool(domain='selection', annotations=read, structured_output=True)
    async def lcsc_bom_lines(artifact_id: str, offset: Annotated[int, Field(ge=0)] = 0, limit: SmallLimit = 10) -> dict[str, Any]:
        """Read <=10 grouped lines from a local BOM audit. Full input rows remain in the artifact."""
        return await request(settings, 'lcsc.bom_lines', dict(artifact_id=artifact_id, offset=offset, limit=limit))

    @registrar.tool(domain='selection', annotations=read, structured_output=True)
    async def lcsc_bom_product(artifact_id: str, line_index: Annotated[int, Field(ge=0)],
                               channel: Literal['domestic', 'international'] = 'domestic', refresh: bool = False) -> dict[str, Any]:
        """Check one resolved BOM line against a public product snapshot using its exact C number and quantity. Sends only that C number; original BOM stays local. Reports MPN conflict, inventory uncertainty and quantity-price basis. Not a quote, cart change, substitution or purchase. Loop locally for batches and return summaries."""
        return await request(settings, 'lcsc.bom_product', dict(artifact_id=artifact_id, line_index=line_index, channel=channel, refresh=refresh))

    @registrar.tool(domain='selection', annotations=read, structured_output=True)
    async def lcsc_datasheet_read(product_artifact_id: str, pages: Annotated[list[int], Field(min_length=1, max_length=3)] | None = None,
                                  query: Annotated[str, Field(max_length=120)] = '') -> dict[str, Any]:
        """Read a public datasheet linked by a captured product. Select <=3 one-based pages or a literal query. Excerpts are <=60 words/page; full text stays local with SHA-256/page evidence. Exact MPN absence is explicit. No automatic electrical inference; renderer view is needed for tables and pin diagrams."""
        return await request(settings, 'lcsc.document', dict(product_artifact_id=product_artifact_id, pages=pages, query=query))

    @registrar.tool(domain='selection', annotations=read)
    async def lcsc_datasheet_view_image(product_artifact_id: str, page: Annotated[int, Field(ge=1)]) -> list[TextContent | ImageContent]:
        """Render one selected public datasheet page (max 1400 pixels) as an image for table/diagram inspection. No full-document images by default."""
        result = await request(settings, 'lcsc.document_image', dict(product_artifact_id=product_artifact_id, page=page))
        return [TextContent(type='text', text=json.dumps(result, ensure_ascii=False)),
                ImageContent(type='image', mime_type='image/png', data=base64.b64encode(Path(result['path']).read_bytes()).decode())]

    @registrar.tool(domain='selection', annotations=read, structured_output=True)
    async def lcsc_product_info(code: str, channel: Literal['domestic', 'international'] = 'domestic',
                                quantity: Annotated[int, Field(ge=1, le=1000000)] = 1, refresh: bool = False) -> dict[str, Any]:
        """Read an anonymous public product page by exact C number. Returns <=10 parameter previews, quantity-specific public pricing when stated, channel/currency, inventory conflicts and a local artifact. Cache 15 minutes; refresh explicitly. No API key, account, cart or order calls. Public observations are not authenticated quotes or electrical replacement validation."""
        return await request(settings, 'lcsc.product', dict(code=code, channel=channel, quantity=quantity, refresh=refresh))

    @registrar.tool(domain='selection', annotations=read, structured_output=True)
    async def lcsc_product_details(artifact_id: str, section: Literal['parameters', 'prices', 'alternatives'] = 'parameters',
                                   offset: Annotated[int, Field(ge=0)] = 0, limit: SmallLimit = 10) -> dict[str, Any]:
        """Read <=10 rows from a captured public product artifact. Select parameters, price tiers or vendor alternatives; alternatives are unverified. No additional network requests or purchases."""
        return await request(settings, 'lcsc.details', dict(artifact_id=artifact_id, section=section, offset=offset, limit=limit))

    @registrar.tool(domain='selection', annotations=read, structured_output=True)
    async def component_search(session: str, keyword: str = '', limit: SmallLimit = 10, page: FirstPage = 1,
                               properties: DeviceProperties | None = None, filters: list[SelectionFilter] | None = None,
                               lcsc_ids: list[str] | None = None, library_uuid: str = '') -> dict[str, Any]:
        """Return <=10 matching library devices. Keyword/properties or <=100 exact lcsc_ids; C numbers use bounded current-host property queries and report lookup counts. Filters: eq/contains, gte/lte for whole scalar/range bounds, covers/within for stated ranges. Values need units; unknown/conflicting data never matches. Retains attribute/description/value sources locally. Native relevance order, not global ranking, stock/prices or electrical certification. Inspect finalists. Use search_more only after rejecting the batch."""
        return await request(settings, 'component.search', {'session': session, 'keyword': keyword, 'limit': limit, 'page': page,
            'properties': properties.model_dump(exclude_none=True) if properties else None,
            'filters': [rule.model_dump() for rule in filters] if filters else [], 'lcsc_ids': lcsc_ids, 'library_uuid': library_uuid})

    @registrar.tool(domain='selection', annotations=read, structured_output=True)
    async def component_search_more(session: str, cursor: str, reason: Annotated[str, Field(min_length=8, max_length=800)]) -> dict[str, Any]:
        """Get the next <=10 matching candidates only after rejecting all candidates in the previous batch. Supply its next_cursor and a concrete reason (8..800 characters). Continues fixed criteria without repeats; no automatic page fetching. scan_limit means a bounded scan, not no matches. Refresh searches after EDA reconnects."""
        return await request(settings, 'component.search_more', {'session': session, 'cursor': cursor, 'reason': reason})

    @registrar.tool(domain='selection', annotations=read, structured_output=True)
    async def component_compare(search_id: str, uuids: list[str], fields: list[str]) -> dict[str, Any]:
        """Compare 1..10 candidates from one search_id using 1..12 selected parameter keys. Returns captured values and explicit missing/truncated fields, without full library payloads. Not live inventory/prices or a guarantee of interchangeability. Use component_inspect on finalists before placement."""
        return await request(settings, 'component.compare', {'search_id': search_id, 'uuids': uuids, 'fields': fields})

    @registrar.tool(domain='selection', annotations=create, structured_output=True)
    async def component_place(session: str, project_id: str, document_id: str, components: Annotated[list[ComponentPlacement], Field(min_length=1, max_length=100)], strategy: Literal['fixed', 'grid', 'linear'] = 'fixed', origin_x: float = 100, origin_y: float = 100, spacing: float = 100, columns: int = 5, as_job: bool = True) -> dict[str, Any]:
        """Place up to 100 devices with backup and identity/visual verification. Preflight reserves every part designator in the selected schematic, including non-PCB parts, without generating a manufacturing netlist. Defaults to a persistent job_id with progress/created IDs; poll engineering_job_status. Before further edits, pass job_id as placement_job_id and the current geometry-only snapshot fingerprint as expected_fingerprint to schematic_save_reopen_verify. Check any change from result.after_fingerprint before proceeding. as_job=False retains synchronous behavior for small calls. New instance attribute fonts default/minimum to 0.1 inch, preserving larger sizes. Descriptors require uuid/libraryUuid; fixed needs x/y in native EDA coordinates."""
        parameters = dict(session=session, project_id=project_id, document_id=document_id,
                          components=[payload(item) for item in components], strategy=strategy, origin_x=origin_x, origin_y=origin_y, spacing=spacing, columns=columns)
        if strategy == 'fixed' and any('x' not in item or 'y' not in item for item in parameters['components']):
            raise ValueError('Fixed placement requires x and y for every component')
        return await request(settings, 'job.submit', {'operation': 'component.place', 'parameters': parameters}) if as_job else await request(settings, 'component.place', parameters)
