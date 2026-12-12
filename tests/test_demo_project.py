"""Exercise the public example command without requiring an EDA installation."""

import json
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "examples" / "create_demo_project.py"


def generate(path: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPT), str(path)],
        capture_output=True, encoding="utf-8", timeout=15,
    )


def test_generated_sheet_and_references(tmp_path):
    folder = tmp_path / "样例 工程" / "demo"
    result = generate(folder)
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()) == (folder / "demo.eprj3").resolve()
    index = json.loads((folder / "demo.eprj3").read_text("utf-8"))
    assert index["format"] == "folder"
    profile = index["profile"]
    page_id = index["config"]["defaultSheet"]
    page = profile["sheets"][page_id]
    schematic = profile["schematics"][page["schematic_uuid"]]
    assert schematic["board"] in profile["boards"]
    sheet = folder / "sch" / schematic["name"] / f'{page["title"]}.esch2'
    assert sheet == folder / "sch" / "Demo" / "Signal.esch2"

    docs = {}
    for line in sheet.read_text("utf-8").splitlines():
        assert line.endswith("|")
        head, data = map(json.loads, line[:-1].split("||", 1))
        if head["type"] == "DOCHEAD":
            current = docs[data["docType"]] = {"id": data["uuid"]}
        else:
            current.setdefault(head["type"], {})[head["id"]] = data
    drawing = docs["SCH_PAGE"]
    assert drawing["id"] == page_id
    assert drawing["META"]["META"]["schematic"] == schematic["uuid"]
    assert len(drawing["COMPONENT"]) == 2
    attrs = {(a["parentId"], a["key"]): a["value"] for a in drawing["ATTR"].values()}
    assert {attrs[key, "Designator"] for key in drawing["COMPONENT"]} == {"TP1", "TP2"}
    for key, part in drawing["COMPONENT"].items():
        assert attrs[key, "Device"] == docs["DEVICE"]["id"]
        assert attrs[key, "Symbol"] == docs["SYMBOL"]["id"]
        assert part["partId"] in docs["SYMBOL"]["PART"]
    wire, = drawing["WIRE"]
    segment, = drawing["LINE"].values()
    assert segment["lineGroup"] == wire
    assert attrs[wire, "NET"] == "DEMO_SIGNAL"
    assert {(part["x"], part["y"]) for part in drawing["COMPONENT"].values()} == {
        (segment["startX"], segment["startY"]), (segment["endX"], segment["endY"]),
    }


def test_demo_passes_offline_acceptance(tmp_path):
    from exiaor_eda_mcp.project_check import analyze_project

    folder = tmp_path / "demo"
    result = generate(folder)
    assert result.returncode == 0, result.stderr
    report = analyze_project(folder / "demo.eprj3", required_refs=["TP1", "TP2"], required_nets=["DEMO_SIGNAL"])
    assert report["state"] == "passed"
    page, = report["pages"]
    assert page["name"] == "Signal"
    assert {part["ref"] for part in page["components"]} == {"TP1", "TP2"}
    assert page["net_labels"] == ["DEMO_SIGNAL"]


@pytest.mark.parametrize("existing", ["file", "directory", "project"])
def test_generator_refuses_existing_destination(tmp_path, existing):
    destination = tmp_path / "demo"
    if existing == "file":
        destination.write_bytes(b"untouched")
    elif existing == "directory":
        destination.mkdir()
    else:
        assert generate(destination).returncode == 0

    def snapshot():
        return {p: p.read_bytes() if p.is_file() else None for p in tmp_path.rglob("*")}

    before = snapshot()
    assert generate(destination).returncode != 0
    assert snapshot() == before
