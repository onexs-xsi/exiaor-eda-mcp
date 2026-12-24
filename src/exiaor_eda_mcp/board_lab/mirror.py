"""Read a single opened PCB and bind every observation to its source revision."""
import asyncio
import base64
from dataclasses import replace
from hashlib import sha256
from time import perf_counter
import json

from ..capabilities import BATCH_LIMIT
from ..document_source import content_fingerprint, parse_source
from ..pcb_rules import EXPORT_APIS, RULE_CONFIGURATION_API
from ..pcb_workflows import clean
from ..store import now
from ..native_scope import TargetChanged, pin_target
from .adapters.base import BoardAdapter
from .adapters.jlceda_geometry import native_bounds
from .adapters.jlceda_pro import JlcedaProAdapter, copper_pours, plated_spans
from .ir import BoardSnapshot
from .rules import with_rules


def _file_json(value):
    if not isinstance(value, dict) or value.get("kind") != "file":
        raise ValueError("宿主未返回 JSON 文件")
    raw = base64.b64decode(value["base64"], validate=True)
    if value.get("size") != len(raw):
        raise ValueError("宿主 JSON 文件长度校验失败")
    result = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(result, dict):
        raise ValueError("宿主 JSON 文件未包含对象")
    return {"data": result, "sha256": sha256(raw).hexdigest()}


def decode_mirror(capture, adapter: BoardAdapter | None = None):
    if adapter is not None:
        return adapter.decode(capture)
    return with_rules(JlcedaProAdapter().decode(capture), capture)


def read_mirror(data):
    board = BoardSnapshot.from_dict(data)
    if board.source.adapter == "jlceda-pro":
        changes = {}
        if "copper_pours" not in data:
            changes["copper_pours"] = copper_pours(board.features, board.source.object_ids)
        if "plated_spans" not in data:
            changes["plated_spans"] = plated_spans(board.features, board.source.object_ids)
        if changes:
            return replace(board, **changes)
    return board


async def capture_open_board(service, p, *, bound=None):
    session, project, document = (p[key] for key in ("session", "project_id", "document_id"))
    job = p.get("_job_id")
    start = now()
    service.jobs.checkpoint(job, stage="board-lab:target")
    listing = await service.call(session, "documents.list", {"include_projects": False})
    tabs = [row for row in listing.get("tabs", []) if row.get("document_id") == document
            and row.get("project_id") == project and row.get("type") == 3 and row.get("tab_id")]
    if len(tabs) != 1:
        raise TargetChanged("请指定唯一已打开的 PCB 标签页")
    target = tabs[0]
    tab = target["tab_id"]
    instance = service.extensions[session]["instance_id"]
    target_id = dict(session=session, project_id=project, document_id=document, tab_id=tab,
                     instance_id=instance, document_type=3)
    if bound is None:
        await service.activate_target(session, project, document, tab_id=tab)
    elif target_id != bound:
        raise TargetChanged('写回目标不再是已审阅的唯一标签')
    with pin_target(service, target_id, writing=bound is not None):
        return await _capture(service, p, target, target_id, start)


async def _capture(service, p, target, target_id, start):
    session, project, document, tab, instance = (target_id[key] for key in
        ('session', 'project_id', 'document_id', 'tab_id', 'instance_id'))
    job = p.get('_job_id')
    identity = {"uuid": document, "parentProjectUuid": project, "tabId": tab, "documentType": 3}
    expected_scope = {k: p[k] for k in ("session", "project_id", "document_id")}
    issues = []

    async def read(path, args=None):
        return clean(await service.workflows.api({**expected_scope, "_job_id": job}, path, args))

    async def require_identity():
        value = await read("dmt_SelectControl.getCurrentDocumentInfo")
        if not isinstance(value, dict) or any(value.get(k) != v for k, v in identity.items()):
            raise ValueError("采集期间 PCB、工程或标签页已变化")
        return identity

    async def optional(path, args=None):
        try:
            value = await read(path, args)
            if value is None:
                issues.append(path)
            return value
        except TargetChanged:
            raise
        except (RuntimeError, ValueError, TimeoutError, OSError):
            issues.append(path)
            return None

    async def exported(path):
        value = await optional(path)
        if value is None:
            return None
        try:
            return {"api": path, **_file_json(value)}
        except (TypeError, ValueError, KeyError):
            issues.append(path)
            return None

    def parse(source):
        if not isinstance(source, str) or not source:
            raise ValueError("PCB 源为空")
        parsed = parse_source(source, identity, "pcb")
        heads = parsed.get("dochead", [])
        if len(heads) != 1 or heads[0]["properties"].get("uuid") != document or heads[0]["properties"].get("docType") != "PCB":
            raise ValueError("源文档标识与 PCB 目标不符")
        return parsed, content_fingerprint(parsed), sha256(source.encode()).hexdigest()

    await require_identity()
    before = await read("sys_FileManager.getDocumentSource")
    parsed, source_fingerprint, source_sha = await asyncio.to_thread(parse, before)
    service.jobs.checkpoint(job, stage="board-lab:rules-and-inventory")
    rules = None
    for path in sorted(EXPORT_APIS, key=len):
        rules = await exported(path)
        if rules:
            break

    native = {}
    for key, path in (
        ("copper_layers", "pcb_Layer.getTheNumberOfCopperLayers"),
        ("layers", "pcb_Layer.getAllLayers"),
        ("net_names", "pcb_Net.getAllNetsName"),
        ("components", "pcb_PrimitiveComponent.getAll"),
        ("free_pads", "pcb_PrimitivePad.getAll"),
        ("regions", "pcb_PrimitiveRegion.getAll"),
        ("rule_configuration", RULE_CONFIGURATION_API),
        ("equal_length_groups", "pcb_Drc.getAllEqualLengthNetGroups"),
    ):
        native[key] = await optional(path)
    ratline_status_api = "pcb_Document.getCalculatingRatlineStatus"
    ratline_status = await optional(ratline_status_api)
    native["ratlines"] = await _ratlines(optional)
    if ratline_status == "active" and await optional(ratline_status_api) == "active":
        native["ratline_calculation_status"] = ratline_status

    netlist = await exported("pcb_ManufactureData.getNetlistFile")
    if netlist and netlist["data"].get("projectId") != project:
        issues.append("pcb_ManufactureData.getNetlistFile")
        netlist = None
    service.jobs.checkpoint(job, stage="board-lab:geometry")
    measurements = {}
    measure_start = perf_counter()
    geometry, bounds = await _measure(service, expected_scope, job, parsed["records"], issues, measurements)
    await _internal_vias(native, geometry, optional, measurements)
    measurements['elapsed_ms'] = round(1000 * (perf_counter() - measure_start), 2)
    after = await read("sys_FileManager.getDocumentSource")
    await require_identity()
    _, after_fingerprint, after_sha = await asyncio.to_thread(parse, after)
    if service.extensions.get(session, {}).get('instance_id') != instance:
        raise ValueError("采集期间窗口实例已变化")
    if after_fingerprint != source_fingerprint:
        raise ValueError("采集期间 PCB 内容指纹已变化，请从稳定的副板重新镜像")
    return {
        "source": before, "source_fingerprint": source_fingerprint, "after_fingerprint": after_fingerprint,
        "raw_before_sha256": source_sha, "raw_after_sha256": after_sha, "stable": True,
        "identity": identity, "identity_after": identity, "captured_at": start,
        "measurements": measurements, "instance_id": instance,
        "target": {**expected_scope, "tab_id": tab, "name": target.get("title") or document},
        "native": native, "component_geometry": geometry, "primitive_bounds": bounds,
        "rules_export": rules, "netlist_export": netlist, "unavailable_reads": sorted(set(issues)),
    }


async def _internal_vias(native, geometry, optional, audit):
    """Probe unmatched component children, within the same pinned source capture."""
    direct = {p.get('PrimitiveId') for p in native.get('free_pads') or [] if isinstance(p, dict)}
    for component in native.get('components') or []:
        owner = component.get('PrimitiveId') if isinstance(component, dict) else None
        if not isinstance(owner, str) or owner not in geometry:
            continue
        item = geometry[owner]
        if not isinstance(item.get('pads'),list):
            continue
        known = direct.union(p.get('PrimitiveId') for p in item['pads'])
        for entry in component.get('Pads') or []:
            suffix = entry.get('primitiveId') if isinstance(entry,dict) else None
            if not isinstance(suffix,str) or not suffix or owner+suffix in known:
                continue
            key = owner+suffix
            known.add(key)
            audit['total'] += 1
            via = await optional('pcb_PrimitiveVia.get', [key])
            if (not isinstance(via,dict) or via.get('PrimitiveType')!='Via'
                    or via.get('PrimitiveId')!=key or via.get('Net')!=entry.get('net')):
                audit['missing'].append(dict(id=key, field='internal_via'))
                continue
            audit['confirmed'] += 1
            item.setdefault('internal_vias',[]).append(via)


async def _ratlines(optional):
    path = "pcb_Document.getRatlines"
    cursor = None
    seen = set()
    items = []
    while True:
        options = {"limit": 200}
        if cursor:
            options["cursor"] = cursor
        result = await optional(path, [options])
        if not isinstance(result, dict) or not isinstance(result.get("items"), list):
            break
        items.extend(result["items"])
        if result.get("hasMore") is False:
            if type(result.get("total")) is int and result["total"] != len(items):
                break
            return {"items": items, "complete": True}
        cursor = result.get("nextCursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            break
        seen.add(cursor)
    return {"items": items, "complete": False}


async def _measure(service, scope, job, records, issues, audit=None):
    geometry, bounds, probes = {}, {}, []
    for row in records:
        key, kind = row.get("id"), row["type"]
        if not isinstance(key, str):
            continue
        if kind == "COMPONENT":
            geometry[key] = {}
            probes.append((key, "pads", "pcb_PrimitiveComponent.getAllPinsByPrimitiveId", [key]))
            probes.append((key, "bbox", "pcb_Primitive.getPrimitivesBBox", [[key]]))
        elif kind in {"POLY", "POUR", "REGION", "FILL", "ARC", "CARC", "PAD", "HOLE", "SLOT",
                      "OBJECT", "IMAGE", "STRING", "TEXT", "VIA", "TEARDROP"}:
            probes.append((key, "bounds", "pcb_Primitive.getPrimitivesBBox", [[key]]))
    audit = audit if audit is not None else {}
    audit.update(total=len(probes), confirmed=0, missing=[], not_attempted=[], batches=0, response_bytes=0)

    def scope_item(probe):
        return dict(id=probe[0], field=probe[1])

    for start in range(0, len(probes), BATCH_LIMIT):
        service.jobs.checkpoint(job)
        chunk = probes[start:start + BATCH_LIMIT]
        audit['batches'] += 1
        try:
            result = await service.call(scope["session"], "api.read_batch", {
                **scope, "calls": [{"path": path, "args": args} for _, _, path, args in chunk]
            })
            audit['response_bytes'] += len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode())
            rows = result.get("results") if isinstance(result, dict) else None
            if not isinstance(rows, list) or len(rows) != len(chunk):
                raise ValueError("批量测量结果不完整")
        except TargetChanged:
            raise
        except (RuntimeError, ValueError, TimeoutError, OSError):
            audit['missing'].extend(map(scope_item, chunk))
            audit['not_attempted'].extend(map(scope_item, probes[start+len(chunk):]))
            issues.append("api.read_batch")
            break
        for (key, field, path, _), row in zip(chunk, rows, strict=True):
            if not isinstance(row, dict) or row.get("ok") is not True or "result" not in row:
                audit['missing'].append(dict(id=key, field=field))
                issues.append(path)
                continue
            value = clean(row.get("result"))
            if field == "pads":
                valid = isinstance(value, list) and all(isinstance(row, dict) for row in value)
            else:
                valid = native_bounds(value) is not None
            if not valid:
                audit['missing'].append(dict(id=key, field=field))
                issues.append(path)
                continue
            audit['confirmed'] += 1
            if field == "bounds":
                bounds[key] = value
            else:
                geometry[key][field] = value
    return geometry, bounds
