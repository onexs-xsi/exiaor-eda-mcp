"""Exercise the desktop entry point with isolated old and new user profiles."""
import json
import socket
import sqlite3
import sys

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest

from exiaor_eda_mcp import cli, config, usage_choice, usage_reporting
from exiaor_eda_mcp.desktop_profile import MigrationDialog


@pytest.fixture
def legacy(tmp_path, monkeypatch, unused_tcp_port):
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setenv('EXIAOR_EDA_MCP_PORT', str(unused_tcp_port))
    monkeypatch.delenv('EXIAOR_EDA_MCP_DATA_DIR', raising=False)
    source = tmp_path / '.otool' / 'jlceda'
    source.mkdir(parents=True)
    (source / 'token').write_text('fixture-only')
    monkeypatch.setattr(sys, 'argv', ['exiaor-eda-mcp.exe'])
    return source


def respond(monkeypatch, action):
    execute = MigrationDialog.exec

    def show(dialog):
        QTimer.singleShot(0, lambda: action(dialog))
        timeout = QTimer(dialog)
        timeout.timeout.connect(dialog.reject)
        timeout.start(5000)
        return execute(dialog)

    monkeypatch.setattr(MigrationDialog, 'exec', show)


@pytest.mark.parametrize('action', ['close', 'cancel', 'escape', 'return'])
def test_no_implicit_migration(qapp, legacy, monkeypatch, tmp_path, action):
    receipt = tmp_path / 'handoff.json'
    sys.argv.extend(['ui', '--upgrade-receipt', str(receipt)])
    monkeypatch.setattr(usage_choice, 'authorized_window', lambda *_: pytest.fail('unexpected authorization'))
    respond(monkeypatch, {
        'close': lambda d: d.close(),
        'cancel': lambda d: d.cancel.click(),
        'escape': lambda d: QTest.keyClick(d, Qt.Key.Key_Escape),
        'return': lambda d: QTest.keyClick(d, Qt.Key.Key_Return),
    }[action])
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 1
    assert json.loads(receipt.read_text('utf-8'))['state'] == 'failed'
    assert not config.default_directory().parent.exists()
    assert [p.name for p in legacy.iterdir()] == ['token']


@pytest.mark.parametrize('origin', ['shared', 'appdata'])
def test_migrate_then_resume_authorization(qapp, legacy, monkeypatch, origin):
    if origin == 'appdata':
        other = legacy.parents[1] / 'local' / 'OTool' / 'JLCEDA'
        other.parent.mkdir(parents=True)
        legacy.rename(other)
        legacy = other
    with sqlite3.connect(legacy / 'state.sqlite3') as db:
        db.execute('CREATE TABLE items AS SELECT 42 AS value')
    db.close()
    reached = []
    monkeypatch.setattr(usage_choice, 'authorized_window', lambda _, profile, receipt: reached.append(profile))
    respond(monkeypatch, lambda d: d.confirm.click())
    with pytest.raises(SystemExit):
        cli.main()
    target = config.default_directory()
    assert len(reached) == 1 and reached[0].directory == target
    assert reached[0].token == (legacy / 'token').read_text() == 'fixture-only'
    assert not (target / usage_reporting.CONSENT).exists()
    assert not usage_reporting.identity(target)
    assert len(list((target.parent / 'profile-backups').glob('*/legacy/token'))) == 1
    with sqlite3.connect(target / 'state.sqlite3') as db:
        assert db.execute('SELECT value FROM items').fetchone() == (42,)
    db.close()
    monkeypatch.setattr(MigrationDialog, 'exec', lambda _: pytest.fail('asked twice'))
    with pytest.raises(SystemExit):
        cli.main()
    assert len(reached) == 2


def test_busy_service_retry_and_window_close_during_copy(qapp, legacy, monkeypatch):
    messages = []
    with socket.socket() as server:
        server.bind(('127.0.0.1', 0))
        server.listen()
        monkeypatch.setenv('EXIAOR_EDA_MCP_PORT', str(server.getsockname()[1]))

        def start(dialog):
            def retry():
                if not messages:
                    messages.append(dialog.status.text())
                    server.close()
                    dialog.confirm.click()
                    dialog.close()
            dialog.worker.finished.connect(retry)
            dialog.confirm.click()

        respond(monkeypatch, start)
        reached = []
        monkeypatch.setattr(usage_choice, 'authorized_window', lambda *_: reached.append(True))
        with pytest.raises(SystemExit):
            cli.main()
    assert 'stop' in messages[0]
    assert reached == [True]
    assert config.settings().token == 'fixture-only'


@pytest.mark.parametrize('failure', ['existing', 'corrupt'])
def test_conflicts_and_errors_leave_data_intact(qapp, legacy, monkeypatch, failure):
    target = config.default_directory()
    if failure == 'existing':
        target.mkdir(parents=True)
        (target / 'keep').write_text('other')
    else:
        (legacy / 'state.sqlite3').write_bytes(b'not-a-database')
    messages = []

    def start(dialog):
        def finish():
            messages.append(dialog.status.text())
            dialog.cancel.click()
        dialog.worker.finished.connect(finish)
        dialog.confirm.click()

    monkeypatch.setattr(usage_choice, 'authorized_window', lambda *_: pytest.fail('unexpected authorization'))
    respond(monkeypatch, start)
    with pytest.raises(SystemExit):
        cli.main()
    assert ('已存在' if failure == 'existing' else '数据库') in messages[0]
    assert 'fixture-only' not in messages[0]
    assert (legacy / 'token').read_text() == 'fixture-only'
    assert not (target / 'token').exists()
    if failure == 'existing':
        assert (target / 'keep').read_text() == 'other'


@pytest.mark.parametrize('command', ['serve', 'service', 'doctor', 'restart', 'telemetry'])
def test_headless_migration_notice_stays_on_stderr(legacy, command, monkeypatch, capsys):
    monkeypatch.setattr(MigrationDialog, 'exec', lambda _: pytest.fail('headless dialog'))
    sys.argv.append(command)
    with pytest.raises(SystemExit) as result:
        cli.main()
    captured = capsys.readouterr()
    assert result.value.code == 2
    assert not captured.out and 'migrate-profile' in captured.err
    assert 'Traceback' not in captured.err and 'fixture-only' not in captured.err
    assert not config.default_directory().exists()


def test_custom_directory_is_independent(legacy, tmp_path, monkeypatch):
    custom = tmp_path / 'custom'
    monkeypatch.setenv('EXIAOR_EDA_MCP_DATA_DIR', str(custom))
    assert config.settings().directory == custom
    assert not config.default_directory().exists()


@pytest.mark.parametrize('choice', ['off', 'a' * 32])
def test_explicit_cli_migration_keeps_authorization_choice(legacy, choice, capsys):
    (legacy / usage_reporting.CONSENT).write_text(choice)
    sys.argv.append('migrate-profile')
    cli.main()
    captured = capsys.readouterr()
    assert not captured.err and json.loads(captured.out)['state'] == 'migrated'
    assert (config.default_directory() / usage_reporting.CONSENT).read_text() == choice
    assert (legacy / usage_reporting.CONSENT).read_text() == choice


def test_invalid_profile_identity_does_not_crash_cli(legacy, capsys):
    (legacy / 'profile.json').write_text('[]')
    sys.argv.append('migrate-profile')
    with pytest.raises(SystemExit) as result:
        cli.main()
    captured = capsys.readouterr()
    assert result.value.code == 2 and '无法完成迁移' in captured.err
    assert not captured.out and 'Traceback' not in captured.err
    assert not config.default_directory().exists()
