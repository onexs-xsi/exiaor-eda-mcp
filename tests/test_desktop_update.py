import asyncio
import json
from pathlib import Path

import pytest

from exiaor_eda_mcp import __version__
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp import desktop_update
from test_desktop import app, ui, load, settle


def bundle(root, name, *, nested=True, complete=True, release_version=None):
    folder = root / name
    target = folder / 'exiaor-eda-mcp' if nested else folder
    target.mkdir(parents=True)
    for executable in ('exiaor-eda-mcp.exe', 'exiaor-eda-mcp-cli.exe'):
        (target / executable).write_bytes(b'fixture')
    (target / '_internal').mkdir()
    if complete:
        receipt = {'version': release_version or name.removesuffix('-staging'), 'handoff_protocol': 1, 'complete': True}
        (target / 'desktop-release.json').write_text(json.dumps(receipt), encoding='utf-8')
    return target / 'exiaor-eda-mcp.exe'


@pytest.mark.parametrize('nested', [False, True])
@pytest.mark.parametrize('current_name', ['0.1.9', '0.1.9-staging'])
def test_current_layout_can_find_highest_complete_formal_or_staged_version(tmp_path, nested, current_name):
    current = bundle(tmp_path, current_name, nested=nested)
    bundle(tmp_path, '0.1.8-staging')
    bundle(tmp_path, '0.1.10')
    bundle(tmp_path, '0.1.100', complete=False)
    bundle(tmp_path, '0.1.101-staging', release_version='0.1.100')
    latest = bundle(tmp_path, '0.1.11-staging', nested=not nested)
    result = desktop_update.available_update(current, '0.1.9')
    assert result['executable'] == str(latest)
    assert result['version'] == '0.1.11'
    assert '暂存版' in result['message']


def test_same_version_prefers_formal_over_staging(tmp_path):
    current = bundle(tmp_path, '0.1.9-staging')
    bundle(tmp_path, '0.1.10-staging', nested=False)
    formal = bundle(tmp_path, '0.1.10')
    assert desktop_update.available_update(current, '0.1.9')['executable'] == str(formal)
    (formal.parent / 'exiaor-eda-mcp-cli.exe').unlink()
    assert desktop_update.available_update(current, '0.1.9')['executable'] == str(
        tmp_path / '0.1.10-staging' / 'exiaor-eda-mcp.exe')


@pytest.mark.parametrize('receipt', [
    '[',
    '[]',
    '{"version":"0.1.11","handoff_protocol":2,"complete":true}',
    '{"version":"0.1.11","handoff_protocol":true,"complete":true}',
    '{"version":"0.1.11","handoff_protocol":1,"complete":false}',
    '{"version":"0.1.11","handoff_protocol":1,"complete":"true"}',
])
def test_scan_continues_when_a_newer_release_receipt_is_invalid(tmp_path, receipt):
    current = bundle(tmp_path, '0.1.9-staging')
    latest = bundle(tmp_path, '0.1.10-staging')
    invalid = bundle(tmp_path, '0.1.11-staging')
    (invalid.parent / 'desktop-release.json').write_text(receipt, encoding='utf-8')
    assert desktop_update.available_update(current, '0.1.9')['executable'] == str(latest)


def test_relocated_bundle_uses_manifest_to_find_adjacent_releases(tmp_path):
    current = bundle(tmp_path, 'Portable Workbench', nested=False, release_version='0.1.9')
    latest = bundle(tmp_path, '0.1.10-staging')
    assert desktop_update.available_update(current, '0.1.9')['executable'] == str(latest)
    (current.parent / 'desktop-release.json').unlink()
    assert '无法定位本机更新目录' in desktop_update.available_update(current, '0.1.9')['message']


def test_no_downgrade_or_source_runtime_scan(tmp_path):
    current = bundle(tmp_path, '0.1.10-staging')
    bundle(tmp_path, '0.1.9')
    bundle(tmp_path, '0.1.10')
    latest = desktop_update.available_update(current, '0.1.10')
    assert not latest['available']
    assert '已是本机最新' in latest['message']
    source = desktop_update.available_update(current.parent / 'python.exe')
    assert not source['available']
    assert '从源码运行' in source['message']


@pytest.mark.asyncio
async def test_handoff_rechecks_selected_candidate_version(tmp_path, monkeypatch):
    latest = {'available': True, 'version': '0.1.11', 'executable': 'fixture.exe'}
    monkeypatch.setattr(desktop_update, 'available_update', lambda *_: latest)
    monkeypatch.setattr(desktop_update, '_launch_workbench', lambda *_: pytest.fail('Stale candidate started'))
    with pytest.raises(RuntimeError, match='可用版本已变化'):
        await desktop_update.launch_update(Settings(tmp_path, 18767, 'token'), {**latest, 'version': '0.1.10'})


@pytest.mark.asyncio
@pytest.mark.parametrize('success', [True, False])
async def test_handoff_requires_verified_new_window_and_cleans_temporary_directory(tmp_path, monkeypatch, success):
    latest = {'available': True, 'version': __version__, 'executable': str(tmp_path / 'exiaor-eda-mcp.exe'), 'directory': str(tmp_path)}
    monkeypatch.setattr(desktop_update, 'available_update', lambda *_: latest)
    locations = []

    def spawn(command, environment, directory):
        assert command[1:3] == ['ui', '--upgrade-receipt']
        receipt = Path(command[3])
        locations.append(receipt.parent)
        assert environment['EXIAOR_EDA_MCP_DATA_DIR'] == str(tmp_path)
        desktop_update.write_handoff(receipt, error=None if success else '后台仍有任务，不能停止')
        return type('Process', (), {'poll': lambda self: None})()

    monkeypatch.setattr(desktop_update, '_launch_workbench', spawn)
    if success:
        assert (await desktop_update.launch_update(Settings(tmp_path, 18767, 'token'), latest))['state'] == 'ready'
    else:
        with pytest.raises(RuntimeError, match='后台仍有任务'):
            await desktop_update.launch_update(Settings(tmp_path, 18767, 'token'), latest)
    assert not locations[0].exists()


@pytest.mark.asyncio
async def test_handoff_timeout_does_not_kill_or_replay_new_process(tmp_path, monkeypatch):
    latest = {'available': True, 'version': __version__, 'executable': 'fixture.exe', 'directory': str(tmp_path)}
    monkeypatch.setattr(desktop_update, 'available_update', lambda *_: latest)
    calls = []
    def spawn(*args, **kwargs):
        calls.append(args)
        return type('Process', (), {'poll': lambda self: None})()
    monkeypatch.setattr(desktop_update, '_launch_workbench', spawn)
    with pytest.raises(RuntimeError, match='超时'):
        await desktop_update.launch_update(Settings(tmp_path, 18767, 'token'), latest, timeout=.02)
    assert len(calls) == 1


def test_update_control_is_available_during_poll_and_errors_keep_old_window(ui):
    window, service = ui
    load(window)
    window._request_result('desktop.check_update', {'available': True, 'version': '0.1.999', 'executable': 'fixture.exe'}, {})
    service.delay = .2
    window.refresh()
    assert window.update_button.isEnabled()
    assert '0.1.999' in window.update_button.text()
    window._request_error('desktop.update', '新版启动失败')
    assert not window._closed
    assert '新版启动失败' in window.banner.text()
    settle(window)
