"""User-facing fit, follow-latest and diagnostics regression coverage."""
from datetime import datetime, timezone

import pytest
from PySide6.QtCore import Qt, QPoint, QRect
from PySide6.QtTest import QTest

from test_desktop import app, ui, settle
from test_desktop_logs import log_ui
from exiaor_eda_mcp.store import Store


@pytest.mark.parametrize('width,height', [(1040,720),(1280,800)])
def test_connection_controls_fit_without_page_scrolling(ui,width,height):
    window,service=ui
    window.resize(width,height);window.navigate(3);settle(window)
    scroll=window.pages.widget(3)
    assert scroll.verticalScrollBar().maximum()==0
    assert window.service_details.height()>=window.service_details.heightForWidth(window.service_details.width())
    assert scroll.viewport().rect().contains(window.open_distribution.mapTo(scroll.viewport(),QPoint(0,window.open_distribution.height())))
    service.state['sessions']=[]
    window.refresh();settle(window)
    assert window.steps_container.isVisible()
    assert scroll.verticalScrollBar().maximum()==0


def test_connection_page_dynamic_controls_and_dismissible_banner(ui, app):
    from exiaor_eda_mcp import __version__
    window, service = ui
    service.state['service']['version'] = __version__
    window.navigate(3)
    window.refresh()
    settle(window)
    assert window.eda_badge.isVisible() and '2' in window.eda_badge.text()
    assert not window.steps_container.isVisible()
    assert window.steps_toggle_button.isVisible()
    window.steps_toggle_button.click()
    assert window.steps_container.isVisible()
    assert not window.start_backend_button.isVisible()
    assert not window.switch_backend_button.isVisible()
    assert window.restart_backend_button.isVisible()
    assert window.stop_backend_button.isVisible()
    assert not window.pair_countdown.isVisible()
    assert not window.pair_copy_button.isVisible()
    assert not window.pair_close_button.isVisible()
    window.pair_open_button.click()
    settle(window)
    assert window.pair_countdown.isVisible()
    assert window.pair_copy_button.isVisible()
    assert window.pair_close_button.isVisible()
    assert window.banner.isVisible() and window._banner_timer.isActive()
    window.banner_close.click()
    assert not window.banner.isVisible()
    window.copy_endpoint_button.click()
    assert app.clipboard().text() == f'127.0.0.1:{window.settings.port}'
    service.state['service']['version'] = '0.2.0'
    window.refresh()
    settle(window)
    assert window.switch_backend_button.isVisible()
    assert not window.restart_backend_button.isVisible()
    window._show_banner('连接异常', error=True)
    assert window.banner.isVisible() and not window._banner_timer.isActive()
    window._request_result('desktop.check_update', {'available': True, 'version': '0.2.999'}, {})
    assert window.update_button.property('updateAvailable') is True


def test_default_window_size_is_multiple_of_10_and_sidebar_collapses(ui):
    window, service = ui
    assert window.width() % 10 == 0 and window.height() % 10 == 0
    assert window.width() >= 1040 and window.height() >= 720
    initial_size = window.size()
    assert window.minimumSize() == initial_size
    window.resize(initial_size.width() - 100, initial_size.height() - 100)
    assert window.size() == initial_size
    assert window.sidebar.width() == 196
    assert len(window.navigation) == 7
    assert '个人元件库' not in [btn.text() for btn in window.navigation]
    assert not window.navigation[6].isVisible()
    assert window.experimental_button.isVisible()
    window._apply_feature_flags({'board_lab': True})
    assert window.navigation[6].isVisible()
    assert window.navigation[6].text() == '绘板实验室'
    window.sidebar_toggle_button.click()
    assert window.sidebar.width() == 64
    assert window.navigation[6].text() == ''
    assert window.navigation[6].toolTip() == '绘板实验室'
    window.sidebar_toggle_button.click()
    assert window.sidebar.width() == 196
    assert window.navigation[6].text() == '绘板实验室'


def test_board_lab_inspector_fits_all_tabs_and_grows_without_clipping(ui, app):
    window, _ = ui
    window._apply_feature_flags({'board_lab': True})
    window.navigate(6)
    page = window.board_lab_page
    splitter = page.studio.splitter
    tabs = page.studio.old_tabs
    tab_bar = tabs.tabBar()
    labels = ['覆盖', '规则', '实验', '核验', '迭代']
    title = '统一过孔 0.405/0.305 · 候选名称可以很长'
    page.sandbox.branches({'mirror_id': 'fixture', 'items': [
        {'branch_id': 'candidate', 'operation': 'route', 'retained_name': title},
    ]}, 'candidate')

    measured = []
    for width, height in ((1040, 720), (1780, 1070), (2110, 1260), (2560, 1392), (1780, 1070)):
        window.resize(width, height)
        app.processEvents()
        assert not tab_bar.usesScrollButtons()
        assert [tabs.tabText(index) for index in range(tabs.count())] == labels
        for index in range(tabs.count()):
            rect = tab_bar.tabRect(index)
            assert tab_bar.rect().contains(rect)
            QTest.mouseClick(tab_bar, Qt.MouseButton.LeftButton, pos=rect.center())
            assert tabs.currentIndex() == index
        assert page.routing.manage_history.geometry().bottom() < page.routing.height()
        tabs.setCurrentIndex(2)
        app.processEvents()
        editor = tabs.currentWidget()
        assert editor.widget().width() == editor.viewport().width()
        assert page.sandbox.undo.geometry().right() < editor.viewport().width()
        assert page.sandbox.branch_list.toolTip().endswith(title)
        rows = []
        for field in (page.sandbox.x, page.sandbox.y, page.sandbox.turn, page.sandbox.grid, page.sandbox.move):
            rows.append(QRect(field.mapTo(editor.widget(), QPoint()), field.size()))
        assert all(upper.bottom() < lower.top() for upper, lower in zip(rows, rows[1:]))
        for field in (page.sandbox.x, page.sandbox.y, page.sandbox.turn, page.sandbox.grid):
            digits = field.lineEdit()
            assert digits.height() >= digits.fontMetrics().height()
        measured.append(splitter.sizes()[2])

    assert measured[0] <= measured[1] < measured[2] <= measured[3] <= 460
    assert measured[1] == measured[4]
    tab_bar.setFocus()
    QTest.keyClick(tab_bar, Qt.Key.Key_Right)
    assert tabs.currentIndex() == 3


def test_outside_click_deselects_and_follows_latest_while_details_remain_usable(log_ui):
    window,backend=log_ui;panel=window.log_panel
    panel.auto.setChecked(True);settle(window)
    panel.table.setCurrentCell(2,0);settle(window)
    selected=panel.selected['id']
    assert not panel.auto.isChecked()
    panel.details.setCurrentIndex(1)
    QTest.mouseClick(panel.metadata.viewport(),Qt.MouseButton.LeftButton,pos=QPoint(25,25))
    assert panel.selected['id']==selected
    store=Store(backend.path)
    store.timing({'id':'latest','trace_id':'latest','stage':'tool','tool_name':'new_call','operation':'new_call',
                  'started':datetime.now(timezone.utc).isoformat(),'state':'completed'})
    store.db.close()
    QTest.mouseClick(window.page_title,Qt.MouseButton.LeftButton)
    settle(window)
    assert panel.selected is None and not panel.table.selectedItems()
    assert panel.auto.isChecked() and panel.offset==0
    assert panel.records[0]['id']=='latest'
    assert not panel.metadata.toPlainText()


def test_error_is_visible_in_list_and_details_without_reading_raw_json(log_ui):
    window,backend=log_ui;panel=window.log_panel
    store=Store(backend.path)
    store.timing({'id':'bad-call','trace_id':'bad-trace','stage':'tool','tool_name':'eda_api_call','operation':'api.call',
                  'started':datetime.now(timezone.utc).isoformat(),'state':'failed','error_message':'原生 API 拒绝此对象',
                  'error_type':'RequestError','error_code':'INVALID_PRIMITIVE','document_id':'page-123'})
    store.timing({'id':'bad-child','trace_id':'bad-trace','parent_id':'bad-call','stage':'host','operation':'api.call',
                  'started':datetime.now(timezone.utc).isoformat(),'state':'failed','api_path':'sch_PrimitiveAttribute.modify',
                  'error_message':'目标属性不存在'})
    store.db.close();panel.reset();settle(window)
    assert '原生 API 拒绝此对象' in panel.table.item(0,6).text()
    panel.table.setCurrentCell(0,0);settle(window)
    text=panel.metadata.toPlainText()
    assert '原生 API 拒绝此对象' in text and 'INVALID_PRIMITIVE' in text and 'page-123' in text
    assert '目标属性不存在' in text and 'sch_PrimitiveAttribute.modify' in text
    assert panel.error_summary.isVisible()


def test_click_empty_list_space_resumes_following(log_ui):
    window,backend=log_ui;panel=window.log_panel
    panel.search.setText('component_search');QTest.qWait(300);settle(window)
    panel.table.setCurrentCell(0,0);settle(window)
    QTest.mouseClick(panel.table.viewport(),Qt.MouseButton.LeftButton,pos=QPoint(20,panel.table.viewport().height()-4))
    settle(window)
    assert panel.selected is None and panel.auto.isChecked()


def test_follow_checkbox_resumes_on_first_mouse_click(log_ui):
    window,backend=log_ui;panel=window.log_panel
    panel.table.setCurrentCell(0,0);settle(window)
    assert panel.selected and not panel.auto.isChecked()
    QTest.mouseClick(panel.auto,Qt.MouseButton.LeftButton,pos=QPoint(8,panel.auto.height()//2));settle(window)
    assert panel.auto.isChecked() and panel.selected is None and panel.offset==0


def test_paging_selected_record_preserves_snapshot_and_pauses_following(log_ui):
    window,backend=log_ui;panel=window.log_panel
    snapshot=panel.snapshot
    panel.table.setCurrentCell(0,0);settle(window)
    QTest.mouseClick(panel.next,Qt.MouseButton.LeftButton);settle(window)
    assert panel.offset==50 and panel.snapshot==snapshot
    assert panel.selected is None and not panel.auto.isChecked()
    QTest.mouseClick(panel.auto,Qt.MouseButton.LeftButton,pos=QPoint(8,panel.auto.height()//2));settle(window)
    assert panel.offset==0 and panel.auto.isChecked()
