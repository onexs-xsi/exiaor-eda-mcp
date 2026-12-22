"""Offline tests for the fixed official CLI boundary. Never launch an EDA session."""

from contextlib import ExitStack
from dataclasses import replace
import base64
import hashlib
import json
import os
from pathlib import Path
import sys

import pytest

from exiaor_eda_mcp import jlc_cli as cli


def test_session_list_projects_only_public_fields(monkeypatch):
    client = cli._Installation(Path("client"), "4.1.128")
    monkeypatch.setattr(cli, "_discover", lambda: client)

    def command(args, *, installation):
        assert installation is client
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
    monkeypatch.setattr(cli, "_discover", lambda **kw: pytest.fail("premature discovery"))
    monkeypatch.setattr(cli, "_command", lambda *_: pytest.fail("unsafe dispatch"))
    with pytest.raises(cli.JlcCliError):
        cli.inspect_session(*args)


def _source(page="page", stamp=1):
    head = {"docType": "SCH_PAGE", "uuid": page, "updateTime": stamp}
    return "\n".join(['{"type":"DOCHEAD"}||' + json.dumps(head) + "|",
                      '{"type":"COMPONENT"}||{"text":"private"}|',
                      '{"type":"PRIVATE_UNKNOWN"}||{}|',
                      '{"type":"WIRE"}||{}'])


def _encoded(source):
    return base64.b64encode(source.encode()).decode('ascii')


def _inspection():
    return {"project": {"id": "project", "name": "Demo"}, "active_document_id": "page",
            "schematics": [{"id": "schema", "name": "Demo", "pages": [{"id": "page", "name": "P1"}]}],
            "source_base64": _encoded(_source())}


def _reply(command, **window):
    if command == "doctor":
        value = dict(connected=True, versionMatch=True)
    elif command == "session":
        row = dict(sessionId="s1", status="alive", origin="user", headless=False)
        value = [{**row, **window}]
    else:
        assert command == "invoke"
        value = _inspection()
    return dict(ok=True, value=value)


@pytest.mark.parametrize("change", [
    dict(headless=True), dict(status="closed"), dict(origin="cli"), dict(sessionId="s2"),
    "mismatch", "disconnected", "duplicate",
])
def test_fresh_window_checks_discard_evidence_after_invoke(monkeypatch, change):
    calls = []

    def run(program, args, *rest, **kw):
        calls.append(args[0])
        if "invoke" in calls:
            if args[0] == "doctor" and change in ("mismatch", "disconnected"):
                return dict(ok=True, value=dict(connected=change != "disconnected", versionMatch=False))
            if args[0] == "session":
                if change == "duplicate":
                    return dict(ok=True, value=_reply("session")["value"] * 2)
                return _reply("session", **change)
        return _reply(args[0])

    monkeypatch.setattr(cli, "_discover", lambda **kw: cli._Installation(Path("signed"), "4.1.128"))
    monkeypatch.setattr(cli, "_run", run)
    with pytest.raises(cli.JlcCliError) as exc:
        cli.inspect_session("s1", "project", "page")
    assert exc.value.code == ("ambiguous_session" if change == "duplicate" else "window_not_visible")
    assert calls == ["doctor", "session", "invoke", "doctor"] + (
        [] if change in ("mismatch", "disconnected") else ["session"])


@pytest.fixture
def signed_client(monkeypatch, tmp_path):
    if os.name != "nt":
        pytest.skip("Windows installation pinning")
    exe = tmp_path / "lceda-pro.exe"
    exe.write_bytes(b"synthetic")
    locations = ["first"]
    probe = dict(path=str(exe), version="4.1.128", sha256=hashlib.sha256(exe.read_bytes()).hexdigest())
    calls = []

    def run(program, args, *rest, **kw):
        if program.name == "powershell.exe":
            assert "Get-AuthenticodeSignature" in args[-1]
            calls.append("pin" if args[-1].startswith("$pin = $true") else "discover")
            return probe.copy()
        assert program == exe
        calls.append(args[0])
        return _reply(args[0])

    monkeypatch.setattr(cli, "_install_locations", lambda: tuple(locations))
    monkeypatch.setattr(cli, "_run", run)
    return exe, locations, probe, calls


def test_verification_is_per_inspection_and_never_cached(signed_client):
    exe, _, probe, calls = signed_client
    assert cli.inspect_session("s1")["state"] == "ready"
    assert cli.inspect_session("s1", "project", "page")["evidence"]["records"] == 4
    assert cli.list_sessions()["alive"] == 1
    probe.update(reason="signature_invalid")
    with pytest.raises(cli.JlcCliError) as exc:
        cli.inspect_session("s1")
    assert exc.value.code == "signature_invalid"
    assert calls == ["pin", "doctor", "session", "invoke", "doctor", "session"] * 2 + [
        "discover", "doctor", "session", "pin"]
    exe.unlink()


@pytest.mark.parametrize("digest,reason", [
    (None, "discovery_failed"), ("bad", "discovery_failed"), ("0" * 64, "installation_changed"),
])
def test_probe_to_handle_change_refuses_first_launch(signed_client, digest, reason):
    exe, _, probe, calls = signed_client
    probe.update(sha256=digest)
    with pytest.raises(cli.JlcCliError) as exc:
        cli.inspect_session("s1")
    assert exc.value.code == reason and str(exe) not in str(exc.value)
    assert calls == ["pin"]
    exe.unlink()


@pytest.mark.parametrize("step", [1, 2, 3, 4, 5])
def test_changed_registration_stops_without_retry_and_releases_pin(monkeypatch, signed_client, step):
    exe, locations, _, calls = signed_client
    run = cli._run

    def change(program, *args, **kw):
        reply = run(program, *args, **kw)
        if len(calls) == step + 1:
            with pytest.raises(PermissionError):
                exe.write_bytes(b"replaced")
            locations[0] = "updated"
        return reply

    monkeypatch.setattr(cli, "_run", change)
    with pytest.raises(cli.JlcCliError) as exc:
        cli.inspect_session("s1", "project", "page")
    assert exc.value.code == "installation_changed"
    assert calls == ["pin", "doctor", "session", "invoke", "doctor", "session"][:step + 1]
    exe.unlink()


def test_same_size_and_time_replacement_and_expired_scope_refuse_launch(signed_client):
    exe, _, _, calls = signed_client
    with ExitStack() as scope:
        client = cli._discover(scope=scope)
        before = exe.stat()
        # Model a redirected parent directory without modifying the locked file.
        other = exe.with_name("other.exe")
        other.write_bytes(exe.read_bytes())
        os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
        with pytest.raises(cli.JlcCliError) as exc:
            cli._command(["doctor"], installation=replace(client, path=other))
        assert exc.value.code == "installation_changed"
    with pytest.raises(cli.JlcCliError) as exc:
        cli._command(["doctor"], installation=client)
    assert exc.value.code == "installation_changed" and calls == ["pin"]


@pytest.mark.parametrize("code", ["timeout", "cancelled", "command_failed"])
def test_failed_invoke_releases_pin_without_replay(monkeypatch, signed_client, code):
    exe, _, _, calls = signed_client
    run = cli._run

    def fail(program, args, *rest, **kw):
        reply = run(program, args, *rest, **kw)
        if args[0] == "invoke":
            raise cli.JlcCliError("failed", code)
        return reply

    monkeypatch.setattr(cli, "_run", fail)
    with pytest.raises(cli.JlcCliError) as exc:
        cli.inspect_session("s1")
    assert exc.value.code == code and calls == ["pin", "doctor", "session", "invoke"]
    exe.unlink()


def test_query_is_fixed_and_only_scoped_read_returns_evidence(monkeypatch):
    monkeypatch.setattr(cli, "_discover", lambda **kw: cli._Installation(Path("signed"), "4.1.126"))
    monkeypatch.setattr(cli, "_list_sessions", lambda installation: dict(sessions=[dict(
        session_id="s1", status="alive", headless=False, origin="user")]))
    data = _inspection()
    calls = []

    def command(args, *, installation):
        assert args == ["invoke", "--session", "s1", "--code", cli._INSPECT, "--args", args[6],
                        "--timeout", "12000"]
        calls.append(json.loads(args[6]))
        return "4.1.126", data

    monkeypatch.setattr(cli, "_command", command)
    for unsafe in ("openDocument", "activateDocument", "getNetlist", "save", "eval("):
        assert unsafe not in cli._INSPECT
    listing = cli.inspect_session("s1")
    assert not {"source", "source_base64", "evidence"}.intersection(listing)
    assert listing["schematics"] == data["schematics"]
    evidence = cli.inspect_session("s1", "project", "page")["evidence"]
    assert evidence["record_types"] == {"COMPONENT": 1, "WIRE": 1}
    assert evidence["records"] == 4
    assert evidence["sha256"] == hashlib.sha256(_source().encode()).hexdigest()
    assert "private" not in json.dumps(evidence).lower()
    assert calls == [{"project_id": None, "document_id": None}, {"project_id": "project", "document_id": "page"}]
    data["source_base64"] = _encoded(_source(stamp=2))
    next_read = cli.inspect_session("s1", "project", "page")["evidence"]
    assert evidence["body_sha256"] == next_read["body_sha256"]
    assert evidence["sha256"] != next_read["sha256"]
    text = _source().replace('private', '顶部 🧰' * 20000)
    data['source_base64'] = _encoded(text)
    assert cli.inspect_session('s1', 'project', 'page')['evidence']['sha256'] == hashlib.sha256(text.encode()).hexdigest()


@pytest.mark.parametrize("patch", [
    {"active_document_id": "other"}, {"project": None}, {"project": {"id": "other"}}, {"schematics": []},
    {"source_base64": None}, {"source_base64": _encoded(_source("other"))},
    {"source_base64": _encoded(_source().replace("SCH_PAGE", "PCB"))},
    {"source_base64": _encoded(_source() + "|\n" + _source())}, {"source_base64": _encoded("private malformed source")},
    {"source_base64": "@"}, {"source_base64": "wA=="},
])
def test_focus_or_source_mismatch_is_an_error(monkeypatch, patch):
    monkeypatch.setattr(cli, "_discover", lambda **kw: cli._Installation(Path("signed"), "4.1.126"))
    monkeypatch.setattr(cli, "_list_sessions", lambda installation: dict(sessions=[dict(
        session_id="s1", status="alive", headless=False, origin="user")]))
    monkeypatch.setattr(cli, "_command", lambda args, **kw: ("4.1.126", {**_inspection(), **patch}))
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
