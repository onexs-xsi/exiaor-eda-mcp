"""Exercise the update dialog against a recording owner without starting a service."""
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QScrollArea, QWidget

from exiaor_eda_mcp import update_center
from exiaor_eda_mcp.desktop_theme import STYLE
from test_desktop import app, load, settle, ui


@pytest.fixture
def center(app, tmp_path, monkeypatch):
    owner = QWidget()
    owner.setStyleSheet(STYLE)
    owner.settings = SimpleNamespace(directory=tmp_path)
    owner.loaded = True
    owner.state = {'service': {'version':'0.0.1'}}
    owner._busy = set()
    owner._github = dict(available=True, version='9.0.1')
    owner._available_update = dict(available=False)
    owner.calls = []
    def submit(op, data):
        owner.calls.append((op, data))
        owner._busy.add(op)
        return True
    owner._submit = submit
    owner._check_update = lambda: submit('desktop.check_update', {})
    monkeypatch.setattr(update_center, 'sys', SimpleNamespace(frozen=True))
    dialog = update_center.UpdateCenter(owner)
    dialog.show()
    dialog.render()
    app.processEvents()
    yield dialog
    dialog.close()
    owner.close()


@pytest.mark.parametrize('op', ['github.check', 'desktop.check_update', 'update.status'])
def test_retry_only_the_failed_read_after_other_checks_finish(center, op):
    w = center.owner
    center.result('update.status', {'sessions':[{'version':'0.2.1'}]})
    if op == 'update.status':
        center.failed(op, '连接未响应')
        assert not center.sync.isEnabled()
    else:
        center.result(op, {'state':'unavailable', 'message':'检查失败'})
    other = 'github.check' if op != 'github.check' else 'desktop.check_update'
    center.result(other, {'available':False})
    button = center.retry_buttons[op]
    assert button.isVisible() and button.isEnabled()
    button.click()
    assert not button.isEnabled()
    center.retry(op)
    assert w.calls == [(op, {})]
    w._busy.clear()
    center.result(op, {'available':False})
    assert button.isHidden()
    center.retry(op)
    assert len(w.calls) == 1


def test_user_retry_download_only_for_same_release_without_launch(center):
    w = center.owner
    center.upgrade.click()
    w._busy.clear()
    center.failed('github.download', '下载中断')
    button = center.retry_buttons['github.download']
    assert button.isEnabled()
    button.click()
    button.click()
    assert w.calls == [('github.download', {'version':'9.0.1'})] * 2
    w._busy.clear()
    center.result('github.download', {'message':'已校验'})
    assert w.calls[-1] == ('desktop.check_update', {})
    assert button.isHidden()
    assert not center.upgrade.isEnabled()
    assert not any(op == 'desktop.update' for op, _ in w.calls)


@pytest.mark.parametrize('change', ['local','remote','checking','writing','source'])
def test_stale_download_cannot_turn_into_an_upgrade(center, change):
    w = center.owner
    center.apply()
    w._busy.clear()
    center.failed('github.download', '校验不通过')
    if change == 'local':
        w._available_update.update(available=True, version='9.0.1')
    elif change == 'remote':
        w._github['version'] = '9.0.2'
    elif change == 'source':
        update_center.sys.frozen = False
    else:
        w._busy.add('update.status' if change == 'checking' else 'documents.activate')
    center.retry('github.download')
    center.render()
    assert not center.retry_buttons['github.download'].isEnabled()
    assert w.calls == [('github.download', {'version':'9.0.1'})]


@pytest.mark.parametrize('op', ['desktop.update','backend.switch','update.sync','update.shell.apply'])
def test_mutations_never_replayed_by_retry_or_status_refresh(center, op):
    center.failed(op, '结果待核对')
    center.retry(op)
    assert not center.owner.calls
    assert not any(button.isVisible() for button in center.retry_buttons.values())
    center.refresh()
    assert [name for name, _ in center.owner.calls] == ['desktop.check_update', 'github.check', 'update.status']
    if op != 'update.shell.apply':
        center.result('github.check', {'state':'unavailable','message':'网络错误'})
        assert '结果待核对' in center.hint.text()


def test_independent_failures_stay_accessible_in_compact_dialog(center, app):
    center.resize(380, 300)
    center.failed('update.status', '断开连接')
    center.failed('github.check', '读取失败 ' + 'Y'*120)
    center.owner.loaded = False
    center.render()
    for _ in range(3):
        app.processEvents()
    scroll = center.findChild(QScrollArea)
    assert scroll.widget().width() <= scroll.viewport().width()
    assert not center.retry_buttons['update.status'].isEnabled()
    for op in ('github.check', 'update.status'):
        button = center.retry_buttons[op]
        assert button.isVisible()
        scroll.ensureWidgetVisible(button, 0, 0)
        app.processEvents()
        assert scroll.viewport().rect().contains(button.mapTo(scroll.viewport(), button.rect().center()))
        text = center._failure_labels[op]
        assert text.height() >= text.heightForWidth(text.width()) - 1


def test_qt_workers_report_independent_failures_then_restore_buttons(ui, monkeypatch):
    window, fake = ui
    load(window)
    monkeypatch.setattr(update_center, 'sys', SimpleNamespace(frozen=True))
    calls = []
    checks = {'github.check', 'desktop.check_update', 'update.status'}
    failures = checks | {'github.download'}
    downloaded = False

    async def transport(settings, operation, params, *, client):
        nonlocal downloaded
        if operation not in checks | {'github.download'}:
            return await fake(settings, operation, params, client=client)
        calls.append((operation, params))
        if operation in failures:
            failures.remove(operation)
            if operation in ('github.check', 'desktop.check_update'):
                return {'state':'unavailable', 'available':False, 'message':'版本不可用'}
            raise OSError('连接中断')
        if operation == 'github.check':
            return {'state':'available', 'available':True, 'version':'9.0.1'}
        if operation == 'update.status':
            return {'sessions':[{'version':'9.0.0', 'shell_version':'0.2.53', 'update_status':'current'}]}
        if operation == 'github.download':
            downloaded = True
            return {'version':'9.0.1', 'message':'校验完成'}
        return {'available':downloaded, 'version':'9.0.1'}

    window.request_fn = transport
    window.update_button.click()
    settle(window)
    dialog = window._update_center
    assert dialog.isVisible() and not dialog.upgrade.isEnabled()
    assert {k for k, button in dialog.retry_buttons.items() if button.isVisible()} == checks
    for op in ('desktop.check_update', 'github.check', 'update.status'):
        before = len(calls)
        button = dialog.retry_buttons[op]
        assert button.isEnabled()
        button.click()
        assert not button.isEnabled()
        settle(window)
        assert calls[before:] == [(op, {})]
        assert button.isHidden()
    assert dialog.badges['GitHub 正式版'].text() == '有新版本'
    assert dialog.badges['本机工作台'].text() == '运行中'
    assert dialog.badges['EDA 插件'].text() == '已同步'
    assert dialog.check.isEnabled() and dialog.sync.isEnabled() and dialog.upgrade.isEnabled()
    dialog.upgrade.click()
    settle(window)
    retry = dialog.retry_buttons['github.download']
    assert retry.isVisible() and retry.isEnabled()
    retry.click()
    assert not retry.isEnabled()
    settle(window)
    assert retry.isHidden() and dialog.upgrade.isEnabled()
    assert dialog.badges['本机工作台'].text() == '可升级'
    assert calls[-2:] == [('github.download', {'version':'9.0.1'}), ('desktop.check_update', {})]
    assert not any(op in ('backend.switch', 'update.sync', 'desktop.update') for op, *_ in fake.calls)


def test_manual_shell_is_bound_to_package_and_session(center, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    peer = dict(id='editor', instance_id='native', version='1.1.1', shell_version='1.1.0', update_status='current')
    publication = dict(version='1.1.1', sha256='a'*64)
    value = dict(sessions=[peer], shell=dict(published=publication, hosts=[dict(instance_id='native',installer_protocol=1)]))
    center.result('update.status', value)
    assert center.sync_shell.isEnabled() and center.badges['插件外壳'].text() == '待同步'
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.StandardButton.Yes)
    center.sync_shell.click()
    assert center.owner.calls == [('update.shell.apply', {'session':'editor', 'expected_sha256':'a'*64})]
    center.owner._busy.clear()
    center.result('update.shell.apply', {'state':'preflight'})
    assert not center.sync_shell.isEnabled() and not center.update_all.isEnabled()
    peer['shell_version'] = '1.1.1'
    center.result('update.status', value)
    assert not center.sync_shell.isEnabled()
    center.update_all.click()
    assert center.owner.calls[-1] == ('desktop.update_all', {})


@pytest.mark.asyncio
async def test_one_click_stages_then_verifies_same_target(monkeypatch):
    from unittest.mock import Mock, AsyncMock
    from exiaor_eda_mcp import desktop_update, desktop_connection, github_updates
    import sys
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(github_updates, 'check', lambda: dict(available=True, version='2.0.1'))
    stage = Mock()
    monkeypatch.setattr(github_updates, 'stage', stage)
    monkeypatch.setattr(desktop_update, 'available_update', Mock(side_effect=[
        dict(available=False), dict(available=True, version='2.0.1', executable='verified')]))
    launch = AsyncMock(return_value={'state':'ready'})
    monkeypatch.setattr(desktop_update, 'launch_update', launch)
    settings = SimpleNamespace(directory='x', port=1, token='fixture')
    assert (await desktop_connection._update_all(settings, None))['handoff']
    stage.assert_called_once_with('2.0.1')
    assert launch.await_args.args[1]['version'] == '2.0.1'
    monkeypatch.setattr(github_updates, 'check', lambda: dict(state='unavailable'))
    with pytest.raises(RuntimeError):
        await desktop_connection._update_all(settings, None)
    assert launch.await_count == 1
