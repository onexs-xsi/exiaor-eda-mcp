"""Offline layout checks. Fixtures contain no client credentials or real project data."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path

from PySide6.QtWidgets import QBoxLayout, QScrollArea
from exiaor_eda_mcp.desktop_logs import LogPanel
from exiaor_eda_mcp.desktop_mcp import McpConfigPage
from exiaor_eda_mcp.desktop_theme import STYLE
from test_desktop import app


def show_page(app, page, width, height):
    page.setObjectName('canvas')
    page.setStyleSheet(STYLE + page.styleSheet())
    page.resize(width, height)
    page.show()
    app.processEvents()


def capture(app, page, name):
    app.processEvents()
    if target := os.getenv('EXIAOR_EDA_MCP_DESIGN_SCREENSHOTS'):
        assert page.grab().save(str(Path(target) / (name + '.png')))


def test_log_layout_and_empty_hints(app):
    panel = LogPanel()
    panel.timer.stop()
    try:
        show_page(app, panel, 1180, 750)
        panel.render({'items': [], 'total': 0})
        assert panel.empty_records.isVisible() and panel.empty_trace.isVisible()
        assert not panel.prev.isEnabled() and not panel.next.isEnabled()
        capture(app, panel, 'logs-empty')
        start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(minutes=5)
        tools = ['eda_sessions', 'component_search', 'eda_documents', 'schematic_review',
                 'library_plan', 'component_place', 'schematic_review_compare', 'eda_coordination']
        rows = [dict(id=str(i), trace_id='trace-' + str(i), stage='tool', state='completed',
                     tool_name=name, started=(start-timedelta(seconds=i*5)).isoformat(), elapsed_ms=32+i*19,
                     raw_response_bytes=2428+i*1784, response_bytes=518+i*324,
                     client_name='电路助手', result_state='完成') for i, name in enumerate(tools)]
        rows[1].update(state='failed', error_message='找不到指定的元件，请检查型号。', result_state='failed')
        rows[0].update(state='running', result_state='读取中')
        panel.render({'items': rows, 'total': len(rows),
                      'summary': {'average_ms': 98.5, 'max_ms': 165, 'failed': 1, 'needs_attention': 0}})
        panel.table.setCurrentCell(3, 0)
        record = rows[3]
        stages = [record] + [dict(record, id='step-' + str(i), parent_id=record['id'],
                                   tool_name='', operation=operation, stage='step', elapsed_ms=duration,
                                   started=(start+timedelta(milliseconds=offset, seconds=-15)).isoformat())
                             for i, (operation, offset, duration) in enumerate(
                                 [('读取图纸', 0, 14), ('检查网络连接', 15, 52), ('汇总检查结果', 70, 19)])]
        panel.render_trace({'items': stages, 'total': len(stages)})
        assert not panel.empty_records.isVisible() and not panel.empty_trace.isVisible()
        assert panel.trace_tree.topLevelItem(0).childCount() == 3
        assert '执行与响应' in panel.metadata.toPlainText()
        capture(app, panel, 'logs')
        panel.table.setCurrentCell(1, 0)
        panel.details.setCurrentIndex(1)
        assert panel.error_summary.isVisible()
        capture(app, panel, 'logs-detail')
        panel.resize(810, 605)
        panel.period.setCurrentIndex(panel.period.findData(-1))
        app.processEvents()
        assert panel.table.isColumnHidden(2) and panel.table.isColumnHidden(5)
        assert panel.since.isVisible() and panel.until.isVisible()
        assert panel.width() == 810 and panel.height() == 605
        assert panel.heightForWidth(810) <= 605
        capture(app, panel, 'logs-compact')
    finally:
        panel.stop()
        panel.close()


def test_config_preview_reflows_without_changing_payload(app):
    config = dict(command=r'C:\Apps\exiaor-eda-mcp\exiaor-eda-mcp-cli.exe', args=['serve'], cwd=r'C:\Apps\exiaor-eda-mcp',
                  env={'EXIAOR_EDA_MCP_PORT':'18767', 'EXIAOR_EDA_MCP_DATA_DIR':r'C:\Data\EXIAOR'},
                  startup_timeout_sec=30, tool_timeout_sec=120)
    page = McpConfigPage(lambda: None, launch_provider=lambda _: config)
    try:
        show_page(app, page, 1180, 750)
        text = page.snippet_text.toPlainText()
        assert json.loads(text)['mcpServers']['exiaor-eda-mcp']['command'] == config['command']
        assert page.panels.direction() == QBoxLayout.Direction.LeftToRight
        capture(app, page, 'mcp')
        page.resize(775, 545)
        app.processEvents()
        assert page.panels.direction() == QBoxLayout.Direction.TopToBottom
        assert page.snippet_text.toPlainText() == text
        scroll = page.findChild(QScrollArea)
        assert scroll.horizontalScrollBar().maximum() == 0
        capture(app, page, 'mcp-compact')
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        capture(app, page, 'mcp-compact-end')
    finally:
        page.close()
