"""Offscreen layout checks with synthetic profiles, releases and plugin sessions."""
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QLabel, QScrollArea, QWidget

from exiaor_eda_mcp import update_center
from exiaor_eda_mcp.desktop_features import ExperimentalFeaturesDialog
from exiaor_eda_mcp.desktop_theme import STYLE
from exiaor_eda_mcp.usage_choice import UsageChoice


@pytest.fixture
def owner(qapp, tmp_path, monkeypatch):
    window = QWidget()
    window.setStyleSheet(STYLE)
    window.settings = SimpleNamespace(directory=tmp_path)
    window._busy = set()
    window._available_update = dict(available=True, version='9.1.0')
    window._github = dict(available=True, version='9.1.0', message='GitHub 有新版本 v9.1.0')
    window.state = {'service': {'version': '0.0.1'}}
    window.loaded = True
    monkeypatch.setattr(update_center, 'identity', lambda _: 'a' * 32)
    monkeypatch.setattr(update_center, 'display_code', lambda _: '0123456789ABCDEF')
    yield window
    window.close()


def test_component_status_and_copy_feedback(qapp, owner, monkeypatch):
    copied = []
    clipboard = SimpleNamespace(setText=copied.append)
    monkeypatch.setattr(update_center, 'QApplication', SimpleNamespace(clipboard=lambda: clipboard))
    dialog = update_center.UpdateCenter(owner)
    dialog.result('update.status', {'editor': {'state': 'no_windows'}})
    dialog.show()
    qapp.processEvents()
    assert dialog.rows['GitHub 正式版'].text() == 'v9.1.0'
    assert dialog.badges['本机工作台'].text() == '可升级'
    assert dialog.badges['运行中后台'].text() == '待切换'
    assert dialog.badges['官方 CLI'].text() == '等待窗口'
    assert len({button.x() for button in (dialog.check, dialog.upgrade, dialog.switch, dialog.inspect_cli)}) == 1
    dialog.copy.click()
    assert copied == ['0123456789ABCDEF']
    assert dialog.copy.text() == '已复制'
    dialog.result('update.status', {'editor': {'state': 'ready'}})
    assert dialog.badges['官方 CLI'].text() == '已就绪'
    dialog.close()


@pytest.mark.parametrize('kind', ['update', 'usage', 'experimental'])
def test_short_dialog_scrolls_without_clipping_long_status(qapp, owner, kind):
    error = '校验失败。' + 'W' * 120
    if kind == 'update':
        dialog = update_center.UpdateCenter(owner)
        dialog.result('update.status', {'editor': {'state': 'unavailable', 'reason': error}})
        assert dialog.badges['官方 CLI'].objectName() == 'statusTagError'
        bottom = dialog.metrics
    elif kind == 'usage':
        dialog = UsageChoice()
        bottom = dialog.confirm
    else:
        dialog = ExperimentalFeaturesDialog({}, owner)
        dialog.set_status(error, error=True)
        bottom = dialog.close_button
    try:
        dialog.show()
        dialog.resize(380, 290)
        for _ in range(3):
            qapp.processEvents()
        scroll = dialog.findChild(QScrollArea)
        assert scroll.widget().width() <= scroll.viewport().width()
        assert scroll.verticalScrollBar().maximum() > 0
        scroll.ensureWidgetVisible(bottom, 0, 0)
        qapp.processEvents()
        assert scroll.viewport().rect().contains(bottom.mapTo(scroll.viewport(), bottom.rect().center()))
        for item in dialog.findChildren(QLabel):
            if item.isVisible() and item.wordWrap():
                assert item.height() >= item.heightForWidth(item.width()) - 1, item.text()
    finally:
        dialog.close()
