"""Exercise all three read-only entry points without an editor or service."""
import json
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from exiaor_eda_mcp import connection, jlc_cli as cli, usage_reporting
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server
from exiaor_eda_mcp.project_commands import project_command


@pytest.mark.parametrize("connected,match,alive,expected", [
    (False, None, False, "bridge_disconnected"),
    (True, False, False, "bridge_mismatch"),
    (True, True, False, "no_windows"),
    (True, True, True, "ready"),
])
def test_separate_health_and_explicit_window(monkeypatch, connected, match, alive, expected):
    called = []

    def command(args, *, installation):
        called.append(args)
        if args == ["doctor"]:
            return "4.1.128", {"connected": connected, "versionMatch": match, "endpoint": "private"}
        return "4.1.128", [dict(sessionId=i, headless=False, origin="user",
                                title="same" if i != 3 else "C:/private/test.esch2",
                                status="alive" if alive and i != 3 else "closed") for i in (1, 2, 3)]

    async def status(*args, **kwargs):
        pytest.fail('Standalone CLI inspection must not contact the desktop service')

    monkeypatch.setattr(connection, "connected_request", status)
    monkeypatch.setattr(cli, "_discover", lambda: cli._Installation(Path("signed"), "4.1.128"))
    monkeypatch.setattr(cli, "_command", command)
    data = cli.session_report(None)
    assert data["state"] == expected and data["alive"] == (2 if alive else 0)
    assert data["transport"] == "official-cli" and "plugin" not in data
    assert "private" not in json.dumps(data)
    if match:
        assert [x["session_id"] for x in data["sessions"]] == (["1", "2"] if alive else [])
        assert data["excluded"] == (1 if alive else 3)
        full = cli.session_report(include_inactive=True)
        assert [x["session_id"] for x in full["sessions"]] == ["1", "2", "3"]
    else:
        assert called == [["doctor"]]


def test_ambiguous_ids_are_not_selectable(monkeypatch):
    def fake(args, **kw):
        return ("4.1.128", {"connected": True, "versionMatch": True} if args[0] == "doctor" else
                [{"sessionId": i, "headless": False} for i in ("3", 3)])
    monkeypatch.setattr(cli, "_discover", lambda: cli._Installation(Path("signed"), "4.1.128"))
    monkeypatch.setattr(cli, "_command", fake)
    with pytest.raises(cli.JlcCliError, match="重复"):
        cli.list_sessions()


@pytest.mark.skipif(cli.os.name != 'nt', reason="Windows signature probe")
@pytest.mark.parametrize("code", ["signature_invalid", "not_installed"])
def test_untrusted_client_never_launched(monkeypatch, code, tmp_path, capsys):
    calls = []

    def ps(program, *args, **kwargs):
        calls.append(program.name)
        return {"reason": code}

    async def disconnected(*args, **kwargs):
        raise OSError("private")

    monkeypatch.setenv("EXIAOR_EDA_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "_run", ps)
    monkeypatch.setattr(connection, "connected_request", disconnected)
    monkeypatch.setattr(usage_reporting, "identity", lambda _: "test")
    assert project_command(["jlc-sessions"], tmp_path) == 2
    data = json.loads(capsys.readouterr().out)
    assert "plugin" not in data and data["reason"] == code
    assert "private" not in str(data) and calls == ["powershell.exe"]


@pytest.mark.parametrize("change,expected", [
    ({"project": None, "schematics": [], "active_document_id": None}, "no_project"),
    ({"active_document_id": None}, "no_active_page"),
    ({"read_error": "focus_changed"}, "focus_changed"),
    ({"project": {"id": "other"}}, "project_mismatch"),
    ({"active_document_id": "other"}, "page_mismatch"),
])
async def test_mcp_explicit_error_not_generic(monkeypatch, tmp_path, change, expected):
    data = {"project": {"id": "proj"}, "active_document_id": "page",
            "schematics": [{"id": "group", "pages": [{"id": "page"}]}], **change}
    monkeypatch.setattr(cli, "_discover", lambda **kw: cli._Installation(Path("signed"), "4.1.128"))
    monkeypatch.setattr(cli, "_list_sessions", lambda installation: dict(sessions=[dict(
        session_id="1", status="alive", headless=False, origin="user")]))
    monkeypatch.setattr(cli, "_command", lambda args, **kw: ("4.1.128", data))
    server = create_server(Settings(tmp_path, 18767, "offline"))
    if expected.startswith("no_"):
        info = cli.inspect_session("1")
        assert info["state"] == expected and "evidence" not in info
    with pytest.raises(ToolError, match=expected):
        await server.call_tool("jlceda_cli_inspect", dict(session_id="1", project_id="proj", document_id="page"))


def test_dialog_distinguishes_activity(tmp_path, monkeypatch, qapp):
    from PySide6.QtWidgets import QWidget
    from exiaor_eda_mcp import desktop_project_check as ui

    monkeypatch.setattr(ui, "identity", lambda _: "test")
    parent = QWidget()
    parent.settings = Settings(tmp_path, 18767, "test")
    dlg = ui.ProjectCheckDialog(parent)
    dlg._finish("list", dict(state="ready", version="4.1.128", message="OK",
                             sessions=[dict(title="demo", status="alive", session_id=x, headless=False)
                                       for x in ["a", "b"]]), "")
    assert dlg.sessions.currentIndex() == -1 and not dlg.inspect.isEnabled()
    assert "2 个可见窗口" in dlg.health.text()
    dlg.sessions.setCurrentIndex(1)
    assert dlg.sessions.currentData() == "b"
    dlg._finish("live", dict(state="ready", session_id="b", project={"name": "demo"}, message="OK",
                             active_document_id="two", schematics=[dict(name="sch", id="1", pages=[
                                 dict(id="one", name="P1"), dict(id="two", name="P2")])]), "")
    assert "【活动页】P2" in dlg.preview.toPlainText()
    dlg.reject()
    assert dlg.cancel.is_set()
    parent.close()


async def test_initial_guidance_routes_schematic_reads_without_connecting(tmp_path, monkeypatch):
    from exiaor_eda_mcp import mcp_server

    async def unexpected(*args, **kwargs):
        pytest.fail("Reading route guidance must not call the backend")

    monkeypatch.setattr(mcp_server, 'transport_request', unexpected)
    server = mcp_server.create_server(Settings(tmp_path, 18767, 'offline'))
    intro = server.instructions
    catalog = {t.name: t for t in await server.list_tools()}
    routes = ('eprj3_check', 'eprj3_review', 'eprj3_edit', 'eprj3_verify', 'eprj3_diff', 'jlceda_cli_sessions', 'jlceda_cli_inspect')
    assert all(tool in catalog and tool in intro for tool in routes)
    assert intro.index('jlceda_cli_sessions') < intro.index('eda_sessions') < intro.index('eprj3_check')
    assert 'Prefer online' in intro and 'half-offline' in intro
    assert 'eda_documents' in intro and 'Never replay uncertain writes' in intro
    result = await server.call_tool('exiaor_eda_mcp_guidance', {'topic': 'cli'})
    guide = result.structured_content['guidance']
    assert all(tool in guide for tool in (*routes, 'eda_sessions', 'eda_documents'))
    assert all(key in guide for key in ('unsaved', 'visible', 'report_dir', 'another channel'))
    full = await server.call_tool('exiaor_eda_mcp_guidance', {'topic': 'all'})
    assert full.structured_content['guidance'].count(guide) == 1



@pytest.mark.parametrize('bad', [
    dict(headless=True), dict(origin='cli'), dict(status='closed'), dict(origin='unknown'),
])
def test_non_user_session_never_inspected(monkeypatch, bad):
    row = dict(session_id='42', status='alive', headless=False, origin='user', title='sensitive')
    row.update(bad)
    monkeypatch.setattr(cli, '_discover', lambda **kw: cli._Installation(Path("signed"), "4.1.128"))
    monkeypatch.setattr(cli, '_list_sessions', lambda installation: dict(sessions=[row], state='ready', alive=1))
    monkeypatch.setattr(cli, '_command', lambda *_: pytest.fail('unexpected invoke'))
    report = cli.session_report()
    assert report['sessions'] == [] and report['alive'] == 0 and 'sensitive' not in str(report)
    with pytest.raises(cli.JlcCliError, match='可见窗口'):
        cli.inspect_session('42')


async def test_inactive_diagnostic_is_not_an_mcp_escape(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'list_sessions', lambda: pytest.fail('unexpected list'))
    server = create_server(Settings(tmp_path, 18767, 'offline'))
    with pytest.raises(ToolError, match='可见窗口'):
        await server.call_tool('jlceda_cli_sessions', {'include_inactive':True})
