"""The sidebar wordmark stays native text in both rail widths."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QLabel

from test_desktop import app, ui


def test_brand_colors_and_product_hierarchy_across_sidebar_sizes(ui, app):
    window, _ = ui
    window.setMinimumSize(1040, 610)
    window.navigation[-1].show()  # Reserve the optional page's space without changing settings.
    for width, height, collapsed in (
        (1280, 800, False), (1040, 610, False), (1040, 610, True), (1040, 720, False),
    ):
        window.resize(width, height)
        window.toggle_sidebar(collapsed)
        app.processEvents()
        mark = window.brand_sub if collapsed else window.brand_icon
        assert window.windowTitle() == 'EXIAOR EDA 工作台 · by onexs'
        assert window.sidebar_version.text().splitlines()[0].endswith('·  by onexs')
        assert window.sidebar_version.isVisible() == (not collapsed)
        assert mark.toolTip() == window.windowTitle()
        assert mark.isVisible() and mark.accessibleName() == 'EXIAOR'
        assert window.brand_icon.isVisible() != window.brand_sub.isVisible()
        assert window.brand_title.text() == 'EDA 工作台'
        assert window.brand_title.isVisible() == (not collapsed)
        prefix, suffix = mark.findChildren(QLabel)
        for text, value, color in ((prefix, 'EXIA', '#81b6e3'), (suffix, 'OR', '#e19984')):
            assert text.textFormat() == Qt.TextFormat.PlainText and text.text() == value
            assert text.palette().color(QPalette.ColorRole.WindowText).name() == color
            assert text.width() >= text.minimumSizeHint().width()
            assert mark.rect().contains(text.geometry())
        assert prefix.geometry().right() + 1 == suffix.x()
        assert not mark.geometry().intersects(window.sidebar_toggle_button.geometry())
        assert window.sidebar.rect().contains(window.feedback_button.geometry())


def test_workbench_pages_titles_and_tooltips_use_current_name(ui, app):
    window, _ = ui
    window._show_job_result({'id': 'fixture', 'state': 'finished'})
    assert window._result_dialogs[-1].windowTitle() == '任务详情 · EXIAOR EDA'
    from PySide6.QtWidgets import QWidget
    for widget in [window, *window.findChildren(QWidget)]:
        for text in (widget.windowTitle(), widget.toolTip(), widget.accessibleName()):
            assert 'OTool ' not in text and 'OTool ·' not in text
    assert any('官方 CLI' in label.text() for label in window.findChildren(QLabel))
    assert not any('配对' in label.text() for label in window.findChildren(QLabel))
    window._result_dialogs[-1].close()
