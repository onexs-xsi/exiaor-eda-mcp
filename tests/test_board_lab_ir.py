"""Source consistency and geometry regressions from the M2 host calibration."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from exiaor_eda_mcp.board_lab.adapters.jlceda_geometry import path_contour
from exiaor_eda_mcp.board_lab.adapters.jlceda_pro import JlcedaProAdapter
from exiaor_eda_mcp.board_lab.geometry import geometry_bounds
from exiaor_eda_mcp.document_source import content_fingerprint, parse_source


def captured(records=(), *, copper=(1, 2), native=None, geometry=None, bounds=None, rules=None):
    identity = {"uuid": "board", "parentProjectUuid": "project", "tabId": "tab", "documentType": 3}
    rows = [("DOCHEAD", "DOCHEAD", {"uuid": "board", "docType": "PCB", "updateTime": 10})]
    rows += [("LAYER", json.dumps(["LAYER", key]), {"layerId": key, "use": True}) for key in (*copper, 11, 12)]
    rows.append(("POLY", "outline", {"layerId": 11, "polyType": "BOARD_OUTLINE", "path": ["R", -100, 50, 200, 100, 0, 0]}))
    rows.extend(records)
    source = "\n".join(json.dumps({"type": kind, "id": key, "ticket": index}) + "||" + json.dumps(p) + "|"
                       for index, (kind, key, p) in enumerate(rows))
    fingerprint = content_fingerprint(parse_source(source, identity, "pcb"))
    return {
        "source": source, "target": {"document_id": "board", "project_id": "project", "tab_id": "tab", "name": "Board"},
        "identity": identity, "identity_after": dict(identity), "stable": True,
        "raw_before_sha256": sha256(source.encode()).hexdigest(), "raw_after_sha256": "other-raw-serialization",
        "source_fingerprint": fingerprint, "after_fingerprint": fingerprint,
        "native": {"copper_layers": len(copper), "ratlines": {"items": [], "complete": True}, **(native or {})},
        "component_geometry": geometry or {}, "primitive_bounds": bounds or {}, "rules_export": rules or {},
    }


@pytest.mark.parametrize("field,value", [
    ("after_fingerprint", "different"), ("stable", False), ("raw_before_sha256", "different"),
    ("identity_after", {"uuid": "other"}),
])
def test_rejects_mixed_or_tampered_capture(field, value):
    capture = captured()
    capture[field] = value
    with pytest.raises(ValueError, match="identity changed|fingerprint"):
        JlcedaProAdapter().decode(capture)


def test_outline_constant_scale_and_open_arc_with_stable_ids():
    arc = {"layerId": 11, "startX": -40, "startY": 0, "endX": 40, "endY": 0, "angle": 180, "width": 8}
    capture = captured([("ARC", "arc-cut", arc)])
    board = JlcedaProAdapter().decode(capture)
    assert board.outline_bounds_mm == pytest.approx((-2.54, -1.27, 2.54, 1.27))
    feature = next(f for f in board.features if board.source.object_ids[f.id] == "arc-cut")
    assert feature.geometry[0].contours[0].segments == ((1.016, 0, 180),)
    assert [f.id for f in JlcedaProAdapter().decode(deepcopy(capture)).features] == [f.id for f in board.features]
    assert board.coverage_audit["connectivity"]["missing"] == 0


def test_native_poured_geometry_and_unsupported_shape_gets_protected_area():
    records = [
        ("POUR", "copper", {"layerId": 1, "netName": "GND", "path": [0, 0, "L", 50, 0, 50, 50, 0, 50]}),
        ("POURED", '["POURED","copper"]', {"pourFill": [{"fill": True, "strokeWidth": 0,
           "path": [[0, 0, "L", 4, 0, 4, 4, 0, 4], [1, 1, "L", 2, 1, 2, 2, 1, 2]]}]}),
        ("REGION", "unsupported", {"layerId": 12, "path": [0, 0, "CARC", 90, 40, 10]}),
        ("REGION", "unbounded", {"layerId": 1, "path": [0, 0, "CARC", 90, 40, 10]}),
    ]
    board = JlcedaProAdapter().decode(captured(records, bounds={
        "unsupported": {"minX": 0, "minY": 0, "maxX": 40, "maxY": 10}
    }))
    fill = next(f for f in board.features if f.kind == "poured")
    assert geometry_bounds(fill.geometry[0]) == pytest.approx((0, 0, 1.016, 1.016))
    assert len(fill.geometry[0].contours) == 2
    assert board.coverage_audit["keepouts"] == {"decoded": 0, "protected": 1, "missing": 1}
    protected = next(f for f in board.features if f.kind == "protected")
    assert protected.layers == ("copper:0", "copper:1")
    assert {w.code for w in board.coverage_warnings} >= {"protected_geometry", "missing_geometry"}


def test_physical_layer_order_via_span_slot_and_special_pad_override():
    pad = {"PrimitiveId": "p", "Layer": 12, "X": 0, "Y": 0, "Net": "N", "PadNumber": "1",
           "Pad": ["OVAL", 20, 40], "Hole": ["SLOT", 10, 20], "HoleRotation": 90, "Metallization": True,
           "SpecialPad": [[15, 16, ["RECT", 20, 30, 0]]]}
    via = {"centerX": 25, "centerY": 0, "viaDiameter": 20, "holeDiameter": 10, "viaType": "BLIND",
           "startLayerId": 15, "endLayerId": 2, "unusedInnerLayers": [16], "netName": "N"}
    board = JlcedaProAdapter().decode(captured([("VIA", "via", via)], copper=(1, 15, 16, 2),
                                             native={"free_pads": [pad]}))
    assert [board.source.layer_ids[f"copper:{n}"] for n in range(4)] == ["1", "15", "16", "2"]
    matching = [f for f in board.features if f.kind == "pad"]
    assert [f.layers for f in matching] == [("copper:0", "copper:3"), ("copper:1",), ("copper:2",)]
    assert matching[0].hole.oval.kind == "slot"
    assert matching[0].hole.oval.height_mm == pytest.approx(0.508)
    assert next(f for f in board.features if f.kind == "via").layers == ("copper:1", "copper:3")


def test_axes_and_commands_preserve_signed_arcs_and_cubic_controls():
    path = path_contour([0, 0, "ARC", 180, 100, 0, "C", 100, 50, 50, 100, 0, 100], closed=True)
    assert path.closed
    assert path.segments[0] == (2.54, 0, 180)
    assert path.segments[1] == (2.54, 1.27, 1.27, 2.54, 0, 2.54)
