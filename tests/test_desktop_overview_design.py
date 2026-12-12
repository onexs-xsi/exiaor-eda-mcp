"""Check desktop layout and preview selection without contacting the EDA host."""
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from test_desktop import app, ui, load
from exiaor_eda_mcp import __version__
from exiaor_eda_mcp.desktop_widgets import document_parameters


def test_drawing_preview_does_not_activate_an_editor(ui, app):
    window, service = ui
    service.state['service']['version'] = __version__
    load(window)
    window.document_search.setText('no match')
    window.session_filter.setCurrentIndex(2)
    target = service.state['documents'][1]
    assert target['id'] == service.state['documents'][0]['id']
    calls = list(service.calls)
    table = window.overview_files
    for row in range(table.rowCount()):
        cell = table.item(row, 0)
        if cell.data(Qt.ItemDataRole.UserRole)['project_id'] == target['project_id']:
            table.scrollToItem(cell)
            app.processEvents()
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton,
                             pos=table.visualItemRect(cell).center())
            break
    assert window.pages.currentIndex() == 1
    assert document_parameters(window._selected_document()) == document_parameters(target)
    assert list(service.calls) == calls


def test_overview_adapts_and_preserves_full_names(ui, app):
    window, service = ui
    project = '宽度检查 <a href="test">设计图</a> ' * 15
    service.state['sessions'][0]['project_name'] = project
    load(window)
    for width, height in ((1040, 720), (1440, 900), (1780, 1070), (1040, 720)):
        window.resize(width, height)
        app.processEvents()
        assert window.pages.currentWidget().horizontalScrollBar().maximum() == 0
        assert window.hero_title.toolTip() == project
        assert window.hero_title.text() != project
        assert window.hero_title.textFormat() == Qt.TextFormat.PlainText
        assert window.inventory_card.isVisible() == (height >= 840)
        assert window.inventory_ring.accessibleName() == '共 3 张图纸'
        assert window.sync_status.isVisible() == (width > 1040)
    window.toggle_sidebar(True)
    app.processEvents()
    assert window.navigation[0].accessibleName() == '工作概览'
    assert window.overview_files.rowCount() == 3


def test_overview_switches_between_live_empty_and_stopped(ui, app):
    window, service = ui
    load(window)
    assert not window.activity_empty.isVisible()
    for key in ('sessions', 'operations', 'clients', 'documents'):
        service.state[key] = []
    load(window)
    assert window.activity_empty.isVisible() and window.sessions_empty.isVisible()
    assert not window.overview_documents.isVisible()
    assert window.overview_setup.isVisible()
    assert window.overview_setup.objectName() == 'heroAction'
    service.state['service']['state'] = 'stopped'
    load(window)
    assert window.hero_title.text() == '后台已停止'
    assert not window.inventory_card.isVisible()
