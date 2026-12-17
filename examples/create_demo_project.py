"""Generate a self-contained JLCEDA Pro folder project with two test points.

Usage: python examples/create_demo_project.py path/to/new-directory
The sheet contains TP1 and TP2 on DEMO_SIGNAL. No PCB or footprint is needed.
"""

import argparse
import json
from pathlib import Path
from secrets import token_hex


def _json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def create_demo_project(destination: Path, *, blank: bool = False) -> Path:
    """Create a new project directory, returning the path of its .eprj3 index."""
    board, schematic, page, symbol, device, client = (token_hex(8) for _ in range(6))
    index = {
        "format": "folder",
        "name": "demo",
        "config": {"defaultSheet": page, "settings": {}},
        "profile": {
            "boards": {board: {"uuid": board, "title": "Demo", "zIndex": 1}},
            "schematics": {schematic: {"uuid": schematic, "name": "Demo", "board": board}},
            "sheets": {page: {"uuid": page, "title": "Signal", "schematic_uuid": schematic, "zIndex": 1}},
            "pcbs": {},
            "panels": {},
        },
    }
    lines: list[str] = []

    def record(kind: str, data: dict, identifier: str | None = None) -> None:
        head = {"type": kind, "ticket": len(lines) + 1}
        if kind != "DOCHEAD":
            head["id"] = identifier or token_hex(8)
        lines.append(f"{_json(head)}||{_json(data)}|\n")

    def document(kind: str, uid: str, **metadata) -> None:
        record("DOCHEAD", {"docType": kind, "uuid": uid, "client": client})
        if kind in {"SYMBOL", "SCH_PAGE"}:
            record("CANVAS", {"originX": 0, "originY": 0, "yAxisDirection": "up"}, "CANVAS")
        record("META", metadata, "META")

    def attribute(parent: str, key: str, value: str, x=None, y=None, **extra) -> None:
        record("ATTR", {
            "parentId": parent, "key": key, "value": value,
            "x": x, "y": y, "rotation": 0, "yAxisDirection": "up",
            "keyVisible": False, "valueVisible": x is not None,
            "zIndex": None, "align": "CENTER_BOTTOM", "color": None, "fillColor": None,
            "fontFamily": None, "fontSize": 10, "underline": False,
            "italic": False, "fontWeight": False, **extra,
        })

    if blank:
        document("SCH_PAGE", page, title="Signal", schematic=schematic, source="", zIndex=1)
        return _write(destination, index, lines)

    # Symbols and devices travel with the sheet. No client library is needed.
    name = "Demo test point"
    part, pin = token_hex(8), token_hex(8)
    stroke = dict(strokeColor=None, strokeStyle=None, fillColor=None, strokeWidth=None, fillStyle=None)
    document("SYMBOL", symbol, title=name, description="", tags=[], source="", docType=2)
    record("PART", {"title": name}, part)
    record("CIRCLE", dict(partId=part, centerX=0, centerY=15, radius=5, zIndex=1,
                          yAxisDirection="up", **stroke))
    record("PIN", dict(partId=part, locked=False, zIndex=2, display=True,
                       x=0, y=0, length=10, rotation=90, yAxisDirection="up",
                       color=None, pinShape="NONE"), pin)
    for key, value in (("Pin Name", "TEST"), ("Pin Number", "1"), ("Pin Type", "Passive")):
        attribute(pin, key, value, partId=part)
    document("DEVICE", device, title=name, source="", tags=[], images=[],
             attributes={"Symbol": symbol, "Designator": "TP?"})

    document("SCH_PAGE", page, title="Signal", schematic=schematic, source="", zIndex=1)
    attrs = {
        "DeviceName": _json({"uuid": device, "name": name, "source": ""}),
        "SymbolName": _json({"uuid": symbol, "name": name, "source": ""}),
        "FootprintName": "{}", "Devices": "[]", "Symbols": "[]", "Footprints": "[]",
    }
    left, right, height = 200, 360, 100
    for number, x in enumerate((left, right), 1):
        ref = token_hex(8)
        record("COMPONENT", dict(partId=part, x=x, y=height, rotation=0, isMirror=False,
                                 yAxisDirection="up", zIndex=number, attrs=attrs), ref)
        attribute(ref, "Designator", f"TP{number}", x, height + 25)
        attribute(ref, "Symbol", symbol)
        attribute(ref, "Device", device)
        attribute(ref, "Unique ID", ref)
        attribute(ref, "Convert to PCB", "no")
    wire = token_hex(8)
    record("WIRE", {"zIndex": 3}, wire)
    record("LINE", dict(lineGroup=wire, startX=left, startY=height, endX=right, endY=height,
                        yAxisDirection="up", **stroke))
    attribute(wire, "NET", "DEMO_SIGNAL", (left + right) // 2, height)

    return _write(destination, index, lines)


def _write(destination, index, lines):
    destination.mkdir(parents=True, exist_ok=False)
    sheet = destination / "sch" / "Demo" / "Signal.esch2"
    sheet.parent.mkdir(parents=True)
    project = destination / "demo.eprj3"
    with sheet.open("x", encoding="utf-8", newline="\n") as stream:
        stream.writelines(lines)
    with project.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(index, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return project


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New project directory (must not exist)")
    parser.add_argument("--blank", action="store_true", help="Create an empty page without embedded test points")
    args = parser.parse_args()
    try:
        print(create_demo_project(args.destination, blank=args.blank).resolve())
    except OSError as exc:
        parser.error(str(exc))
