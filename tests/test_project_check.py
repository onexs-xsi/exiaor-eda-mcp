import json
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp import project_check as check, usage_reporting
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server
from exiaor_eda_mcp.project_commands import project_command


@pytest.fixture
def demo(tmp_path):
    script = Path(__file__).resolve().parents[1] / 'examples' / 'create_demo_project.py'
    return runpy.run_path(str(script))['create_demo_project'](tmp_path / 'test')


def test_acceptance_and_offline_report(demo, tmp_path, monkeypatch):
    monkeypatch.setattr(check.jlc_cli, 'validate_schematic', lambda _: pytest.fail('offline'))
    data = check.analyze_project(demo, required_refs=['TP1', 'TP2'], required_nets=['DEMO_SIGNAL'])
    assert data['state'] == 'passed' and data['formats'] == []
    assert check.analyze_project(demo, min_pages=2)['state'] == 'failed'
    bad = check.analyze_project(demo, required_refs=['tp1'], required_nets=['</td><script>1</script>'])
    assert bad['state'] == 'failed'
    assert bad['fingerprint'] == data['fingerprint']
    folder = tmp_path / 'reports'
    check.export_report(bad, folder)
    text = (folder / 'report.html').read_text('utf8')
    assert '<script>' not in text and '&lt;script&gt;' in text and '未通过' in text
    with pytest.raises(FileExistsError):
        check.export_report(data, folder)
    assert json.loads((folder / 'report.json').read_bytes()) == bad


def test_cli_gate_and_exit_codes(demo, tmp_path, monkeypatch, capsys):
    args = ['eprj3-check', '--source', str(demo)]
    monkeypatch.setattr(usage_reporting, 'identity', lambda _: None)
    for argv in (args, ['jlc-sessions'], ['jlc-inspect', '--session', '10']):
        with pytest.raises(SystemExit) as stopped:
            project_command(argv, tmp_path)
        assert stopped.value.code == 2
    monkeypatch.setattr(usage_reporting, 'identity', lambda _: 'authorized')
    assert project_command(args, tmp_path) == 0
    assert json.loads(capsys.readouterr().out)['state'] == 'passed'
    assert project_command(args + ['--require-ref', 'Q2'], tmp_path) == 1
    assert project_command(args + ['--min-pages', '0'], tmp_path) == 2
    (demo.parent / 'sch/Demo/Signal.esch2').unlink()
    assert project_command(args, tmp_path) == 3


def test_format_failure_and_changed_snapshot(demo, monkeypatch):
    sha = check.analyze_project(demo)['pages'][0]['sha256']
    result = dict(sha256=sha, valid=False, problems=[])
    monkeypatch.setattr(check.jlc_cli, 'validate_schematic', lambda _: result)
    assert check.analyze_project(demo, validate=True)['state'] == 'failed'
    result.update(valid=True, sha256='0' * 64)
    with pytest.raises(ValueError, match='变更'):
        check.analyze_project(demo, validate=True)


async def test_tools_work_without_plugin(demo, tmp_path, monkeypatch):
    server = create_server(Settings(tmp_path, 18767, 'offline'))
    monkeypatch.setattr(check.jlc_cli, 'list_sessions', lambda: {'sessions': []})
    monkeypatch.setattr(check.jlc_cli, 'inspect_session', lambda s, p, d: {'session_id': s})
    for name, args, key, expected in (
        ('eprj3_check', {'local_files':'user_selected', 'source': str(demo), 'required_nets': ['DEMO_SIGNAL']}, 'state', 'passed'),
        ('jlceda_cli_sessions', {}, 'sessions', []),
        ('jlceda_cli_inspect', {'session_id': '18'}, 'session_id', '18'),
    ):
        tool = next(t for t in await server.list_tools() if t.name == name)
        assert tool.annotations.read_only_hint
        reply = await server.call_tool(name, args)
        assert reply.structured_content[key] == expected


def test_desktop_check_retry_and_export(demo, tmp_path, qapp, monkeypatch):
    from PySide6.QtWidgets import QWidget
    from PySide6.QtTest import QTest
    from exiaor_eda_mcp import desktop_project_check as ui
    monkeypatch.setattr(ui, 'identity', lambda _: 'enabled')
    monkeypatch.setattr(ui.QFileDialog, 'getExistingDirectory', lambda *_: str(tmp_path))
    window = QWidget()
    window.settings = SimpleNamespace(directory=tmp_path)
    dlg = ui.ProjectCheckDialog(window)
    dlg.show()
    for source, expected in [(demo.with_suffix('.bad'), False), (demo, True)]:
        dlg.source.setText(str(source))
        dlg.check.click()
        for _ in range(200):
            QTest.qWait(10)
            if dlg.check.isEnabled():
                break
        assert dlg.check.isEnabled() and dlg.export.isEnabled() == expected
    assert 'DEMO_SIGNAL' in dlg.preview.toPlainText()
    dlg.export.click()
    assert list(tmp_path.glob('EXIAOR-*/report.html'))
    dlg.nets.setText('MISSING')
    assert not dlg.export.isEnabled()
    dlg.reject()
    window.close()
