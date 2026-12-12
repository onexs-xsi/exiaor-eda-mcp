"""Wire-name visibility is verified at the external API and final source boundary.

The transport doubles can acknowledge writes yet expose conflicting state. Tests
exercise real style/finalize consumers, not closed-host persistence internals.
"""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp.circuit_workflows import CircuitWorkflows


@pytest.mark.asyncio
@pytest.mark.parametrize("field,getter", [
    ("valueVisible", "ValueVisible"), ("keyVisible", "KeyVisible"),
])
async def test_visibility_only_ignored_native_write_is_rejected(field, getter):
    workflow = CircuitWorkflows()
    async def api(params, path, args):
        if path == "sch_PrimitiveAttribute.modify":
            return {"PrimitiveId": "net-name", getter: False}
        if path == "sch_PrimitiveAttribute.get":
            return {"PrimitiveId": "net-name", "Key": "Name", "Value": "RTC_VBAT",
                    "ParentPrimitiveId": "wire", "KeyVisible": True, "ValueVisible": True}
        raise AssertionError(path)
    workflow.api = AsyncMock(side_effect=api)
    with pytest.raises(RuntimeError):
        await workflow.circuit_attribute_style({}, "net-name", {field: False})


@pytest.mark.asyncio
@pytest.mark.parametrize("field,getter", [
    ("valueVisible", "ValueVisible"), ("keyVisible", "KeyVisible"),
])
@pytest.mark.parametrize("actual", [None, 0, 1, "false", "missing"])
async def test_visibility_getter_requires_exact_boolean(field, getter, actual):
    workflow = CircuitWorkflows()
    async def api(params, path, args):
        if path == "sch_PrimitiveAttribute.modify":
            return {"PrimitiveId": "net-name"}
        if path == "sch_PrimitiveAttribute.get":
            return {"PrimitiveId": "net-name", **({} if actual == "missing" else {getter: actual})}
        raise AssertionError(path)
    workflow.api = AsyncMock(side_effect=api)
    with pytest.raises(RuntimeError):
        await workflow.circuit_attribute_style({}, "net-name", {field: False})


@pytest.mark.asyncio
@pytest.mark.parametrize("requested", [False, True])
async def test_visibility_only_independent_boolean_readback_succeeds(requested):
    workflow = CircuitWorkflows()
    async def api(params, path, args):
        if path == "sch_PrimitiveAttribute.modify":
            # A stale returned wrapper must not decide whether the write passed.
            return {"PrimitiveId": "net-name", "ValueVisible": not requested}
        if path == "sch_PrimitiveAttribute.get":
            return {"PrimitiveId": "net-name", "ValueVisible": requested, "KeyVisible": False}
        raise AssertionError(path)
    workflow.api = AsyncMock(side_effect=api)
    await workflow.circuit_attribute_style({}, "net-name", {"valueVisible": requested, "keyVisible": False})



@pytest.mark.asyncio
@pytest.mark.parametrize("requested", [None, 0, 1, "false"])
async def test_visibility_request_requires_boolean_before_native_write(requested):
    workflow = CircuitWorkflows()
    workflow.api = AsyncMock(side_effect=AssertionError("Malformed visibility must not write"))
    with pytest.raises(ValueError):
        await workflow.circuit_attribute_style({}, "net-name", {"valueVisible": requested})


def finalization_host(defect=None, label=False):
    workflow = CircuitWorkflows()
    document = {"id": "rtc", "project_id": "project"}
    route = {"net": "RTC_VBAT", "points": [[0, 0], [30, 0]]}
    if label:
        route["label"] = {"x": 15, "y": 9}
    assembly = {"document": document, "fingerprint": "stable", "parts": {},
                "spec": {"parts": [], "network_expression": "explicit_labels"}, "routes": [route]}
    snapshot = {"document": document, "fingerprint": "stable", "records": [
        {"type": "WIRE", "id": "wire", "properties": {"color": None, "lineWidth": None}},
        {"type": "LINE", "id": "line", "properties": {
            "lineGroup": "wire", "startX": 0, "startY": 0, "endX": 30, "endY": 0}},
        {"type": "ATTR", "id": "net-name", "properties": {
            "parentId": "wire", "key": "NET", "value": "RTC_VBAT",
            "keyVisible": False, "valueVisible": True, "fontSize": 10}},
        {"type": "ATTR", "id": "empty-net", "properties": {
            "parentId": "wire", "key": "NET", "value": "", "keyVisible": True,
            "valueVisible": True, "fontSize": 10}},
    ]}
    def source_attr(aid):
        return next(row["properties"] for row in snapshot["records"] if row["id"] == aid)
    workflow.check_target = AsyncMock()
    def capture_snapshot(params):
        result=deepcopy(snapshot)
        result["source"]='{"type":"DOCHEAD"}||{"uuid":"rtc","docType":"SCH_PAGE"}|\n'+"|\n".join(
            json.dumps({"type":row["type"],"id":row["id"]})+"||"+json.dumps(row["properties"])
            for row in snapshot["records"])+"|\n"
        return result
    workflow.capture = AsyncMock(side_effect=capture_snapshot)
    workflow.backup = AsyncMock(return_value={"backup_id": "backup", "fingerprint": "stable"})
    workflow.api_reads = AsyncMock(return_value=[])
    workflow.service = SimpleNamespace(jobs=SimpleNamespace(checkpoint=lambda *args, **kwargs: None))
    workflow.store = SimpleNamespace(get=lambda key: deepcopy(assembly), save=lambda kind, value: "result")
    getters = {}
    async def api(params, path, args=None):
        if path == "sch_PrimitiveComponent.getAll":
            return []
        if path == "sch_PrimitiveWire.getAll":
            return [{"PrimitiveId": "wire", "Net": "RTC_VBAT"}]
        if path == "sch_PrimitiveAttribute.modify":
            aid, patch = args
            mapped = {({"y": "y", "alignMode": "align"}.get(k, k)): (
                -v if k == "y" else "CENTER_MIDDLE" if k == "alignMode" else
                v * 100 if k == "fontSize" else v) for k, v in patch.items()}
            source_attr(aid).update(mapped)
            getters.setdefault(aid, {}).update({k: v for k, v in patch.items()})
            if aid == "net-name":
                if defect == "nonempty_visible": source_attr(aid)["valueVisible"] = True
                if defect == "wire_color": snapshot["records"][0]["properties"]["color"] = "red"
                if defect == "wire_bool": snapshot["records"][0]["properties"]["lineWidth"] = False
                if defect == "line_endpoint": snapshot["records"][1]["properties"]["endX"] = 31
                if defect == "net_color": source_attr(aid)["color"] = "red"
                if defect == "net_owner": source_attr(aid)["parentId"] = "other-wire"
            if aid == "empty-net":
                if defect == "empty_key_visible": source_attr(aid)["keyVisible"] = True
                if defect == "empty_value_visible": source_attr(aid)["valueVisible"] = True
            return {"PrimitiveId": aid}
        if path == "sch_PrimitiveAttribute.get":
            aid = args[0]; values = getters[aid]
            return {"PrimitiveId": aid, "Key": "Name", "Value": source_attr(aid)["value"],
                    "ParentPrimitiveId": "wire", "KeyVisible": values.get("keyVisible", False),
                    "ValueVisible": values.get("valueVisible", False), "FontSize": 10,
                    "Rotation": values.get("rotation", 0), "AlignMode": values.get("alignMode", 5),
                    "X": values.get("x"), "Y": values.get("y"), "Bold": values.get("bold",False)}
        raise AssertionError(path)
    workflow.api = AsyncMock(side_effect=api)
    return workflow, snapshot


@pytest.mark.asyncio
async def test_finalize_rejects_visible_nonempty_net_in_final_source_even_if_getter_says_hidden():
    workflow, _ = finalization_host("nonempty_visible")
    result = await workflow.circuit_finalize({"assembly_id": "assembly"})
    assert result["state"] == "partial", result


@pytest.mark.asyncio
@pytest.mark.parametrize("defect", ["empty_key_visible", "empty_value_visible", "wire_color",
                                    "wire_bool", "line_endpoint", "net_color", "net_owner"])
async def test_finalize_rejects_redundant_visibility_or_unrequested_wire_field_drift(defect):
    workflow, _ = finalization_host(defect)
    result = await workflow.circuit_finalize({"assembly_id": "assembly"})
    assert result["state"] == "partial", result


@pytest.mark.asyncio
@pytest.mark.parametrize("label", [False, True])
async def test_finalize_accepts_exact_requested_visibility_without_persistence_claim(label):
    workflow, snapshot = finalization_host(label=label)
    result = await workflow.circuit_finalize({"assembly_id": "assembly"})
    assert result["state"] == "finalized_needs_verification", result
    names = {r["id"]: r["properties"] for r in snapshot["records"] if r["type"] == "ATTR"}
    assert names["net-name"]["value"] == "RTC_VBAT"
    assert names["net-name"]["valueVisible"] is label
    assert names["net-name"]["keyVisible"] is False
    assert names["empty-net"]["value"] == ""
    assert names["empty-net"]["keyVisible"] is False
    assert names["empty-net"]["valueVisible"] is False
    assert result.get("persistence_verified") is False


@pytest.mark.asyncio
@pytest.mark.parametrize("field,getter,requested",[("x","X",15),("y","Y",20),("bold","Bold",False)])
@pytest.mark.parametrize("actual",[None,0,"missing","wrong",True])
async def test_requested_visual_fields_need_independent_strict_readback(field,getter,requested,actual):
    workflow=CircuitWorkflows()
    async def api(params,path,args):
        if path=="sch_PrimitiveAttribute.modify":return {"PrimitiveId":"n",getter:requested}
        if path=="sch_PrimitiveAttribute.get":
            return {"PrimitiveId":"n",**({} if actual=="missing" else {getter:actual})}
        raise AssertionError(path)
    workflow.api=AsyncMock(side_effect=api)
    with pytest.raises(RuntimeError,match="readback"):
        await workflow.circuit_attribute_style({},"n",{field:requested})


@pytest.mark.asyncio
async def test_position_and_bold_success_preserves_unrequested_font():
    workflow=CircuitWorkflows()
    async def api(params,path,args):
        if path=="sch_PrimitiveAttribute.modify":return {"PrimitiveId":"n"}
        if path=="sch_PrimitiveAttribute.get":return {"PrimitiveId":"n","X":15,"Y":20,"Bold":True,"FontSize":18}
        raise AssertionError(path)
    workflow.api=AsyncMock(side_effect=api)
    await workflow.circuit_attribute_style({},"n",{"x":15,"y":20,"bold":True})
    assert workflow.api.call_args_list[0].args[2][1]=={"x":15,"y":20,"bold":True}
