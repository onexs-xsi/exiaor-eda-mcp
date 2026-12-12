"""Window, restart, size and contrast checks with a private desktop profile."""
import pytest
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QLabel, QScrollArea

from exiaor_eda_mcp import desktop_theme as theme
from exiaor_eda_mcp.desktop import DesktopWindow
from exiaor_eda_mcp.update_center import UpdateCenter
from test_desktop import FakeService, app, load, ui


@pytest.fixture(autouse=True)
def restore_palette(app):
    yield
    theme.apply_palette(False)


def test_switch_in_place_also_updates_populated_views_and_open_dialogs(ui, app):
    w, transport = ui
    load(w)
    w.navigate(5)
    button = w.theme_button
    assert not button.text() and not button.icon().isNull()
    assert button.geometry().center().x() == w.sidebar_toggle_button.geometry().center().x()
    assert abs(button.geometry().center().y() - w.brand_title.geometry().center().y()) < 3
    before = button.icon().cacheKey()
    snippet = w.mcp_config_page.snippet_text
    original = snippet.toPlainText()
    assert original
    dialog = UpdateCenter(w)
    dialog.show()
    w._open_incident()
    editor = w._incident_dialog.editor.edit
    editor.setPlainText('draft $accent')
    app.processEvents()
    calls = list(transport.calls)
    button.click()
    app.processEvents()
    assert not button.text() and button.icon().cacheKey() != before
    assert '普通模式' in button.accessibleName()
    assert w.dark_mode and theme.saved_dark(w.settings.directory)
    assert w.pages.currentIndex() == 5 and snippet.toPlainText() == original
    assert editor.toPlainText() == 'draft $accent'
    assert theme.color('entry') in w._incident_dialog.editor.styleSheet()
    assert theme.color('panel') in dialog.styleSheet()
    assert theme.color('inset') in snippet.styleSheet()
    assert w.sessions_table.item(0, 3).foreground().color().name() == theme.color('accent')
    assert w.documents_tree.topLevelItem(0).child(0).foreground(3).color().name() == theme.color('accent')
    assert transport.calls == calls
    w.toggle_sidebar(True)
    app.processEvents()
    assert button.isVisible() and w.sidebar.rect().contains(button.geometry())
    button.click()
    assert not w.dark_mode and '黑夜模式' in button.toolTip()
    assert editor.toPlainText() == 'draft $accent'
    assert not theme.saved_dark(w.settings.directory)
    dialog.close()


def test_profile_survives_restart_and_different_install_folder(ui, tmp_path, monkeypatch):
    w, _ = ui
    w.theme_button.click()
    w.close()
    monkeypatch.chdir(tmp_path.parent)
    theme.apply_palette(False)
    second = DesktopWindow(w.settings, request_fn=FakeService(), autorefresh=False)
    try:
        assert second.dark_mode and '普通模式' in second.theme_button.toolTip()
        assert theme.color('canvas') in second.styleSheet()
        assert not theme.saved_dark(tmp_path / 'unrelated')
        second.theme_button.click()
        assert (tmp_path / 'workbench-theme').read_text() == 'light'
    finally:
        second.close()


def test_invalid_profile_falls_back_and_read_only_profile_warns(ui, monkeypatch):
    w, _ = ui
    (w.settings.directory / 'workbench-theme').write_bytes(b'not-a-theme')
    assert not theme.saved_dark(w.settings.directory)
    def deny(*args):
        raise PermissionError()
    from exiaor_eda_mcp import desktop_chrome
    monkeypatch.setattr(desktop_chrome, 'save_dark', deny)
    messages = []
    monkeypatch.setattr(w, '_show_banner', lambda text, **kw: messages.append((text, kw)))
    w.theme_button.click()
    assert w.dark_mode and messages[0][1]['warning'] and '未能保存' in messages[0][0]


def test_default_update_center_fits_all_normal_content(ui, app):
    w, _ = ui
    load(w)
    dialog = UpdateCenter(w)
    dialog.result('update.status', {'sessions':[dict(version='0.3.99', shell_version='0.3.99', update_status='current')]})
    dialog.show()
    app.processEvents()
    area = dialog.findChild(QScrollArea)
    available = dialog.screen().availableGeometry()
    assert dialog.width() <= available.width() and dialog.height() <= available.height()
    if available.height() >= 800 and available.width() >= 800:
        assert dialog.width() > 710 and dialog.height() > 592
        assert area.verticalScrollBar().maximum() == 0
        link = next(item for item in dialog.findChildren(QLabel) if '查看源代码' in item.text())
        assert area.viewport().rect().contains(link.mapTo(area.viewport(), link.rect().bottomRight()))
    dialog.close()


def test_text_contrast_in_both_themes():
    def luminance(value):
        rgb = QColor(value).getRgbF()[:3]
        return sum((c/12.92 if c <= .04045 else ((c+.055)/1.055)**2.4) * k
                   for c, k in zip(rgb, (.2126, .7152, .0722)))
    for colors in theme._THEMES:
        for text, surface in [('heading','canvas'),('body','panel'),('muted','panel'),
                              ('accent','accentSoft'),('warning','warnSoft'),('error','errorSoft'),
                              ('info','infoSoft'),('onAction','action'),('onSelection','selection')]:
            lo, hi = sorted([luminance(colors[text]), luminance(colors[surface])])
            assert (hi+.05)/(lo+.05) >= 4.5, (text, surface, colors[text])
