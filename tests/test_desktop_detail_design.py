"""Exercise compact workbench pages with an isolated, synthetic service."""
from test_desktop import app, ui, load, settle

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication

from exiaor_eda_mcp import __version__


def _fits(window, *controls):
    settle(window)
    QApplication.processEvents()
    scroll = window.pages.currentWidget()
    viewport = scroll.viewport()
    assert scroll.widget().width() <= viewport.width()
    assert scroll.verticalScrollBar().maximum() == 0
    for control in controls:
        assert control.isVisible()
        assert viewport.rect().contains(QRect(control.mapTo(viewport, QPoint()), control.size()))


def test_project_filters_and_long_names_fit_without_losing_target(ui):
    window, service = ui
    window.resize(1040, 720)
    service.state['service']['version'] = __version__
    name = '传感器采集板与接口控制电路' * 4
    service.state['documents'][0].update(name=name, id='1234abcd' * 4)
    service.state['sessions'][0]['name'] = '共享实例' * 12
    load(window)
    window.navigate(1)
    window.session_filter.setCurrentIndex(1)
    assert window.session_filter.toolTip() == service.state['sessions'][0]['name']
    window.documents_tree.setCurrentItem(window.documents_tree.topLevelItem(0).child(0))
    _fits(window, window.documents_tree, window.workspace_refresh, window.release_button, window.native_check_button)
    assert window.selected_title.text() == name
    assert '1234abcd' * 4 in window.selected_detail.text()
    assert window.document_counts.text() == '2 个工程 · 2 张图纸'
    window.document_search.setText('no-such-document')
    _fits(window, window.documents_empty)
    assert not window.activate_button.isEnabled()
    window.document_search.clear()
    assert window.documents_tree.isVisible()


def test_task_tables_scroll_independently_and_preserve_action_area(ui):
    window, service = ui
    window.resize(1040, 720)
    service.state['service']['version'] = __version__
    service.state['jobs'] = [dict(service.state['jobs'][0], id=str(i)) for i in range(105)]
    service.state['operations'] *= 55
    load(window)
    window.navigate(2)
    window.jobs_table.selectRow(0)
    _fits(window, window.clients_table, window.operations_table, window.jobs_table,
          window.job_details_button, window.cancel_button)
    assert window.clients_table.verticalScrollBar().maximum() == 0
    for view in (window.operations_table, window.jobs_table):
        assert view.rowCount() == 100
        assert view.verticalScrollBar().maximum() > 0
    service.state.update(clients=[], jobs=[], operations=[])
    load(window)
    _fits(window, window.clients_empty, window.operations_empty, window.jobs_empty)
    assert not window.cancel_button.isEnabled()


def test_pairing_and_version_warning_fit_compact_and_wide_windows(ui):
    window, service = ui
    service.state['pairing'] = {'enabled': True, 'code': '123456', 'expires_in': 120}
    service.state['service']['version'] = '0.1.0'
    load(window)
    window.navigate(3)
    for size in ((1040, 720), (1440, 900)):
        window.resize(*size)
        _fits(window, window.pair_countdown, window.pair_copy_button, window.pair_close_button,
              window.connected_eda_box, window.backend_warning, window.switch_backend_button, window.open_distribution)
        assert window.pair_countdown.height() < window.pair_code_box.height()
    window.resize(1040, 720)
    service.state['sessions'] = []
    load(window)
    _fits(window, window.steps_container, window.open_distribution)


def test_task_labels_show_readable_progress_but_keep_filtered_tooltips(ui):
    window, service = ui
    service.state['jobs'][0]['progress'].update(
        completed_steps=1, total_steps=3, token='do-not-display')
    load(window)
    window.navigate(2)
    name = window.jobs_table.item(0, 0)
    assert name.text() == 'PCB 布线规划'
    assert name.toolTip() == 'pcb.routing_plan'
    progress = window.jobs_table.item(1, 3)
    assert progress.text() == '读取图纸 · 步骤 1/3'
    assert 'completed_steps' in progress.toolTip()
    assert 'do-not-display' not in progress.toolTip()
    load(window)
    assert window.jobs_table.item(1, 3) is progress
