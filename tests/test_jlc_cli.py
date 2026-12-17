"""Offline tests for the fixed official CLI boundary. Never launch an EDA session."""

import hashlib
import json
import os
from pathlib import Path
import sys

import pytest

from exiaor_eda_mcp import jlc_cli as cli


def test_session_list_projects_only_public_fields(monkeypatch):
    monkeypatch.setattr(cli, "_discover", lambda: (Path("client"), "4.1.128"))

    def command(args, *, installation):
        assert installation == (Path("client"), "4.1.128")
        if args == ["doctor"]:
            return "4.1.128", {"connected": True, "versionMatch": True, "endpoint": "private"}
        assert args == ["session", "list"]
        return "4.1.128", [{"sessionId": 42, "title": "示例", "path": "private", "renderId": 9,
                            "origin": "user", "headless": False, "status": "alive"}]

    monkeypatch.setattr(cli, "_command", command)
    result = cli.list_sessions()
    assert result["state"] == "ready" and result["alive"] == 1
    assert "private" not in json.dumps(result)
    assert result == {
        "version": "4.1.128", "alive": 1, "bridge_connected": True, "data_source": "editor",
        "state": "ready", "message": result["message"],
        "sessions": [{"session_id": "42", "title": "示例", "status": "alive",
                      "headless": False, "origin": "user"}],
    }


@pytest.mark.parametrize("args", [
    ("--help",), ("",), ("1;exit",), ("1\n",), ("x" * 129,), ("s", "p"), ("s", None, "d"),
    ("s", "p", 'a";return eda'), ("s", "../project", "d"),
])
def test_bad_or_partial_identity_never_dispatches(monkeypatch, args):
    monkeypatch.setattr(cli, "_command", lambda *_: pytest.fail("unsafe dispatch"))
    with pytest.raises(cli.JlcCliError):
        cli.inspect_session(*args)


def _source(page="page", stamp=1):
    head = {"docType": "SCH_PAGE", "uuid": page, "updateTime": stamp}
    return "\n".join(['{"type":"DOCHEAD"}||' + json.dumps(head) + "|",
                      '{"type":"COMPONENT"}||{"text":"private"}|',
                      '{"type":"PRIVATE_UNKNOWN"}||{}|',
                      '{"type":"WIRE"}||{}'])


def _inspection():
    return {"project": {"id": "project", "name": "Demo"}, "active_document_id": "page",
            "schematics": [{"id": "schema", "name": "Demo", "pages": [{"id": "page", "name": "P1"}]}],
            "source": _source()}


def test_query_is_fixed_and_only_scoped_read_returns_evidence(monkeypatch):
    monkeypatch.setattr(cli, "list_sessions", lambda: dict(sessions=[dict(
        session_id="s1", status="alive", headless=False, origin="user")]))
    data = _inspection()
    calls = []

    def command(args):
        assert args == ["invoke", "--session", "s1", "--code", cli._INSPECT, "--args", args[6],
                        "--timeout", "12000"]
        calls.append(json.loads(args[6]))
        return "4.1.126", data

    monkeypatch.setattr(cli, "_command", command)
    for unsafe in ("openDocument", "activateDocument", "getNetlist", "save", "eval("):
        assert unsafe not in cli._INSPECT
    listing = cli.inspect_session("s1")
    assert "source" not in listing and "evidence" not in listing
    assert listing["schematics"] == data["schematics"]
    evidence = cli.inspect_session("s1", "project", "page")["evidence"]
    assert evidence["record_types"] == {"COMPONENT": 1, "WIRE": 1}
    assert evidence["records"] == 4
    assert evidence["sha256"] == hashlib.sha256(data["source"].encode()).hexdigest()
    assert "private" not in json.dumps(evidence).lower()
    assert calls == [{"project_id": None, "document_id": None}, {"project_id": "project", "document_id": "page"}]
    data["source"] = _source(stamp=2)
    next_read = cli.inspect_session("s1", "project", "page")["evidence"]
    assert evidence["body_sha256"] == next_read["body_sha256"]
    assert evidence["sha256"] != next_read["sha256"]


@pytest.mark.parametrize("patch", [
    {"active_document_id": "other"}, {"project": None}, {"project": {"id": "other"}}, {"schematics": []},
    {"source": None}, {"source": _source("other")}, {"source": _source().replace("SCH_PAGE", "PCB")},
    {"source": _source() + "|\n" + _source()}, {"source": "private malformed source"},
])
def test_focus_or_source_mismatch_is_an_error(monkeypatch, patch):
    monkeypatch.setattr(cli, "list_sessions", lambda: dict(sessions=[dict(
        session_id="s1", status="alive", headless=False, origin="user")]))
    monkeypatch.setattr(cli, "_command", lambda args: ("4.1.126", {**_inspection(), **patch}))
    with pytest.raises(cli.JlcCliError) as exc:
        cli.inspect_session("s1", "project", "page")
    assert "private" not in str(exc.value)


def test_validation_uses_snapshot_and_checks_business_failure(monkeypatch, tmp_path):
    path = tmp_path / "含空格 示例.esch2"
    raw = b"invalid"
    path.write_bytes(raw)
    copies = []

    def command(args):
        copy = Path(args[3])
        copies.append(copy)
        assert args == ["format", "validate", "--file", str(copy), "--max-problems", "20"]
        assert copy != path and copy.read_bytes() == raw
        return "4.1.126", {
            "ok": False, "input": {"bytes": len(raw), "records": 1, "path": str(copy)},
            "summary": {"error": 1, "warning": 0, "info": 0},
            "problems": [{"severity": "error", "message": "输入不是记录流", "code": "UNSUPPORTED_FORMAT",
                          "fileLine": 1, "hint": "检查格式", "details": "private"}],
        }

    monkeypatch.setattr(cli, "_command", command)
    result = cli.validate_schematic(path)
    assert len(copies) == 1 and not copies[0].exists() and path.read_bytes() == raw
    assert not result["valid"] and result["sha256"] == hashlib.sha256(raw).hexdigest()
    assert result["problems"] == [{"severity": "error", "message": "输入不是记录流",
                                   "code": "UNSUPPORTED_FORMAT", "line": 1, "hint": "检查格式"}]
    assert str(tmp_path) not in json.dumps(result)


@pytest.mark.parametrize("patch", [
    {"ok": "false"}, {"ok": False}, {"summary": {}}, {"input": {"bytes": 2}},
    {"problems": [{"severity": "error"}]},
])
def test_malformed_validation_cannot_pass(monkeypatch, tmp_path, patch):
    file = tmp_path / "test.esch2"
    file.write_bytes(b"x")
    data = {"ok": True, "input": {"records": 1, "bytes": 1},
            "summary": {"error": 0, "warning": 0, "info": 0}, "problems": [], **patch}
    monkeypatch.setattr(cli, "_command", lambda args: ("4.1.126", data))
    with pytest.raises(cli.JlcCliError):
        cli.validate_schematic(file)


def test_file_gate_rejects_ambiguous_inputs_before_launch(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.eprj3, "_SHEET_BYTES", 1)
    monkeypatch.setattr(cli, "_command", lambda *_: pytest.fail("unsafe dispatch"))
    file = tmp_path / "x.esch2"
    file.write_bytes(b"xx")
    for path in (file, tmp_path / "demo.eprj3", r"\\server\share\x.esch2", "not_found.esch2"):
        with pytest.raises(cli.JlcCliError):
            cli.validate_schematic(path)


@pytest.mark.skipif(os.name != "nt", reason="Windows executable discovery")
def test_no_path_or_current_directory_fallback(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    (tmp_path / "lceda-pro.exe").write_bytes(b"fake")
    calls = []

    def fake_run(exe, args, *rest):
        assert exe.name == "powershell.exe" and exe.is_absolute() and exe.parent != tmp_path
        assert "-NoProfile" in args and "Get-AuthenticodeSignature" in args[-1]
        calls.append(exe)
        raise cli.JlcCliError("untrusted")

    monkeypatch.setattr(cli, "_run", fake_run)
    with pytest.raises(cli.JlcCliError, match="签名"):
        cli.list_sessions()
    assert len(calls) == 1


@pytest.mark.parametrize("code,expected", [
    ("print('not-json private')", "格式异常"),
    ("""print('{"ok":false,"ok":true}')""", "格式异常"),
    ("""print('{"ok":false,"error":{"code":"REQUEST_TIMEOUT","message":"private"}}')""", "REQUEST_TIMEOUT"),
    ("""print('{"ok":true}');raise SystemExit(1)""", "CLI_ERROR"),
    ("print('x' * 500000)", "超出限制"),
    ("import time;time.sleep(10)", "超时"),
])
def test_bounded_process_no_raw_diagnostics(code, expected):
    timeout = 0.1 if expected == "超时" else 5
    with pytest.raises(cli.JlcCliError, match=expected) as exc:
        cli._run(Path(sys.executable), ["-I", "-c", code], timeout, 1024)
    assert "private" not in str(exc.value)



def test_packaged_probe_rejects_modified_script(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.sys, "frozen", True, raising=False)
    script = tmp_path / "current-document.js"
    script.write_bytes(b"export async function readDocumentIdentity() {}")
    manifest = dict(version=cli.__version__, document_probe_sha256=hashlib.sha256(script.read_bytes()).hexdigest())
    (tmp_path/"build-info.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert cli._document_probe(tmp_path).startswith("async function")
    script.write_bytes(b"other code")
    with pytest.raises(cli.JlcCliError) as error:
        cli._document_probe(tmp_path)
    assert error.value.code == "probe_mismatch"
