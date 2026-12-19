"""Offline end-to-end Board Lab tests, using the normal service/job entry."""
import asyncio
import base64
from collections import Counter
import json

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.features import save_flags
from exiaor_eda_mcp.pcb_rules import RULE_CONFIGURATION_API, parse_autoroute_rules, routing_policy
from exiaor_eda_mcp.service import Service


@pytest.fixture(autouse=True)
def _enable_board_lab(tmp_path):
    save_flags(tmp_path, {'board_lab': True})

from test_board_lab_ir import captured
from test_pcb_rules import API, export


def test_native_writeback_rejects_existing_or_duplicate_create_ids():
    from exiaor_eda_mcp.board_lab.writeback import verify_native

    props = {
        "net": "SIGNAL", "layer": 1, "startX": 0, "startY": 0, "endX": 20, "endY": 0, "lineWidth": 6,
    }
    op = {"action": "create", "kind": "Line", "props": props}
    record = {"type": "LINE", "id": "reused", "properties": {
        "netName": "SIGNAL", "layerId": 1, "startX": 0, "startY": 0, "endX": 20, "endY": 0, "width": 6,
    }}
    receipt = {"id": record["id"]}
    empty = {"records": []}
    one = {"records": [record]}
    verify_native(empty, one, [op], [receipt], [])

    with pytest.raises(ValueError, match="重复"):
        verify_native(one, one, [op], [receipt], [])
    with pytest.raises(ValueError, match="重复"):
        verify_native(empty, one, [op, op], [receipt, receipt], [])
    with pytest.raises(ValueError, match="重复"):
        verify_native(empty, {"records": [record, record]}, [op], [receipt], [])


def file_value(value):
    raw = json.dumps(value).encode("utf-8")
    return {"kind": "file", "base64": base64.b64encode(raw).decode(), "size": len(raw)}


def test_resolves_more_than_100_networks_and_keeps_real_pair_metadata():
    data = export()
    fixture = data["nets"][0]
    data["nets"] = [dict(fixture, net=f"N{i}", routing=i != 135) for i in range(136)]
    data["classes"]["differentialPairClasses"] = {"D": ["N0", "N1"]}
    data["rules"]["differentialPairs"] = {fixture["differentialPair"]: [
        {"layers": [1, 2], "width": [.1, .2, .3], "clearance": [.15, .2], "lengthTolerance": .25}]}
    names = [n["net"] for n in data["nets"]]
    parsed = parse_autoroute_rules(data, names, source_api=API, for_mirror=True)
    assert len(parsed["nets"]) == 136
    assert parsed["nets"]["N135"]["routing_enabled"] is False
    assert parsed["differential_pairs"] == {"D": ["N0", "N1"]}
    assert parsed["differential_presets"][fixture["differentialPair"]][2]["length_tolerance_mm"] == .25
    assert parsed["nets"]["N2"]["differential_pair"] is None
    with pytest.raises(ValueError, match="coupled"):
        routing_policy(data, ["N0"], source_api=API)


def test_mirror_retains_disjoint_layer_widths_with_no_global_scalar():
    data = export()
    data["rules"]["trackWidths"]["track"] = [
        {"layer": 1, "trackWidth": [.1, .12, .15]},
        {"layer": 2, "trackWidth": [.2, .23, .25]},
    ]
    row = parse_autoroute_rules(data, ["SIGNAL"], source_api=API, for_mirror=True)["nets"]["SIGNAL"]
    assert row["track_width"] is None
    assert row["layers"][2]["track_width"]["preferred_mm"] == .23


class Host:
    def __init__(self, service, changed=False):
        self.capture = captured([("NET", '["NET","SIGNAL"]', {})])
        self.reads = Counter()
        self.changed = changed
        self.service = service
        service.extensions["session"] = {"version": "0.2.29", "instance_id": "host",
                                        "document": {"id": "board", "project_id": "project", "tab_id": "tab", "type": 3}}
        service.call = self.call

    async def call(self, session, action, p, timeout=40):
        assert session == "session"
        if action == "documents.list":
            return {"tabs": [{"document_id": "board", "project_id": "project", "tab_id": "tab", "type": 3, "title": "副板"}]}
        if action == "documents.ready":
            return {"current": self.service.extensions[session]["document"]}
        if action == "api.read_batch":
            return {"results": [{"ok": True, "result": dict(minX=-100, minY=-50, maxX=100, maxY=50)}
                                for _ in p["calls"]]}
        assert action == "api.call"
        path = p["path"]
        assert path.split(".")[-1].startswith(("get", "is"))
        self.reads[path] += 1
        if path == "dmt_SelectControl.getCurrentDocumentInfo":
            return self.capture["identity"]
        if path == "sys_FileManager.getDocumentSource":
            source = self.capture["source"]
            if self.changed and self.reads[path] > 1:
                return source.replace("SIGNAL", "CHANGED")
            return source.replace('"updateTime": 10', '"updateTime": 11') if self.reads[path] > 1 else source
        if path == API:
            return file_value(export())
        if path == "pcb_Layer.getTheNumberOfCopperLayers":
            return 2
        if path == "pcb_Net.getAllNetsName":
            return ["SIGNAL"]
        if path == RULE_CONFIGURATION_API:
            rule = {"unit": "mm", "isSetDefault": True, "column": ["Slot Region"],
                    "row": ["Slot Region", "Board Outline"],
                    "tables": {"1": {"status": 1, "content": [[.15], [.3]]}}}
            return {"config": {"Spacing": {"Safe Spacing": {"standard": rule}}}}
        if path == "pcb_Document.getCalculatingRatlineStatus":
            return "active"
        if path == "pcb_Document.getRatlines":
            if self.reads[path] == 1:
                return {"items": [], "hasMore": True, "nextCursor": "page-2"}
            assert p["args"][0]["cursor"] == "page-2"
            return {"items": [], "hasMore": False}
        if path == "pcb_ManufactureData.getNetlistFile":
            return file_value({"projectId": "project", "components": {}})
        return []


@pytest.mark.parametrize("changed", (False, True))
async def test_board_lab_job_verifies_scoped_capture_and_persists_only_matches(tmp_path, changed):
    service = Service(Settings(tmp_path, 18767, "test"))
    host = Host(service, changed)
    try:
        submitted = await service.dispatch("board_lab.submit", dict(session="session", project_id="project", document_id="board"))
        await asyncio.wait_for(service.jobs.tasks[submitted["job_id"]], 5)
        job = service.jobs.status(submitted["job_id"])
        assert host.reads["pcb_Document.getRatlines"] == 2
        assert host.reads["pcb_Document.getCalculatingRatlineStatus"] == 2
        assert host.reads["sys_FileManager.getDocumentSource"] == 2
        if changed:
            assert job["execution_state"] == "failed" and "指纹" in job["error"]
            assert service.board_lab.summaries()["items"] == []
            return
        assert job["result"]["state"] == "completed"
        key = job["result"]["mirror_id"]
        header = await service.dispatch("board_lab.header", {"mirror_id": key})
        assert header["board_name"] == "副板" and header["nets"] == ["SIGNAL"]
        features = await service.dispatch("board_lab.features", {"mirror_id": key})
        assert features["total"] == 1 and features["items"][0]["kind"] == "outline"
        rules = await service.dispatch("board_lab.rules", {"mirror_id": key, "net": "SIGNAL"})
        assert rules["outline_slot"] == {"source_api": RULE_CONFIGURATION_API, "name": "standard", "minimum_mm": .3}
        assert rules["native_ratlines"]["source_fingerprint"] == header["source_fingerprint"]
        assert rules["net_rules"]["SIGNAL"]["layers"]["copper:1"]["clearance_mm"] == .152
        assert rules["net_rules"]["SIGNAL"]["via"]["minimums_known"] is False
    finally:
        service.store.db.close()


async def test_workbench_gate_runs_before_host_rpc(tmp_path):
    service = Service(Settings(tmp_path, 18767, "test"))
    host = Host(service)
    peer = {"revision": 12, "collab_mode": "manual_lock", "pid": 29897}
    service.workbench_registry.workbenches["wb"] = peer
    params = dict(session="session", project_id="project", document_id="board", workbench_id="wb")
    try:
        blocked = await service.dispatch("board_lab.submit", params)
        assert blocked["reason"] == "rejected_by_human_lock"
        peer["collab_mode"] = "follow"
        missing = await service.dispatch("board_lab.submit", params)
        stale = await service.dispatch("board_lab.submit", {**params, "expected_revision": 11})
        assert missing["reason"] == "expected_revision_required"
        assert stale["reason"] == "revision_conflict"
        assert not host.reads
    finally:
        service.store.db.close()
