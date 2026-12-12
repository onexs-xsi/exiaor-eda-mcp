"""Exercise manual incident consent and delivery in a temporary, offline profile."""
import json
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import QImage, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QMessageBox, QScrollArea

from test_desktop import app, ui, load
from exiaor_eda_mcp import incident_reporting as reports, usage_identity, usage_reporting


@pytest.fixture
def workbench(ui, monkeypatch):
    window, service = ui
    monkeypatch.setenv('EXIAOR_TELEMETRY', '0')
    monkeypatch.setattr(usage_identity, '_seed', lambda directory: '1' * 32)
    monkeypatch.setattr(reports, '_send', Mock(side_effect=AssertionError('network must remain disabled')))
    usage_reporting.consent(window.settings.directory, True)
    service.state['sessions'] = service.state['sessions'][:1]
    service.state['sessions'][0].update(
        project_name='private-project', runtime_version='1.2.3', shell_version='1.2.0')
    load(window)
    yield window
    if window._incident_dialog:
        window._incident_dialog.close()
    reports._send.assert_not_called()


def _open(window):
    window.feedback_button.click()
    QApplication.processEvents()
    return window._incident_dialog


def _confirm(dialog):
    QTest.qWait(QApplication.doubleClickInterval() + 100)
    assert dialog.primary.isEnabled()
    dialog.primary.click()


def _write_feedback(dialog):
    dialog.editor.set_content([{'text': '切换图纸后出现异常', 'style': 1}])
    edit = dialog.editor.edit
    edit.moveCursor(QTextCursor.MoveOperation.End)
    image = QImage(720, 360, QImage.Format.Format_RGB32)
    image.fill(0xFF008877)
    mime = QMimeData()
    mime.setImageData(image)
    edit.insertFromMimeData(mime)
    edit.insertPlainText('报错 token=demo-synthetic-private\n邮箱 test@example.test')
    return dialog.editor.content()


def test_sidebar_works_collapsed_and_all_dialog_views_fit(workbench):
    window = workbench
    for collapsed in (True, False):
        window.toggle_sidebar(collapsed)
        QApplication.processEvents()
        assert window.feedback_button.isVisible()
        assert window.feedback_button.accessibleName() == '问题反馈'
        assert window.feedback_button.text() == ('' if collapsed else '问题反馈')
        assert not window.feedback_button.icon().isNull()
    dialog = _open(window)
    assert dialog.editor.edit.isVisible() and dialog.editor.edit.hasFocus()
    assert not dialog.details_screen.isVisible() and not dialog.details_toggle.isChecked()
    assert all(not combo.isEditable() for combo in dialog.findChildren(QComboBox))
    draft = _write_feedback(dialog)
    scroll = dialog.findChild(QScrollArea, 'dialogScroll')
    for size in ((360, 420), (720, 500), (850, 670)):
        dialog.resize(*size)
        for action in (dialog.details_toggle, dialog.details_toggle, dialog.manage, dialog.back,
                       dialog.primary, dialog.back):
            action.click()
            QApplication.processEvents()
            assert scroll.widget().width() <= scroll.viewport().width()
            assert dialog.primary.isVisible() and dialog.back.isVisible()
        assert dialog.editor.content() == draft
    dialog.reject()
    assert reports.status(dialog.directory)['pending'] == 0


def test_banner_prefills_only_categories_and_preview_is_exactly_what_is_queued(workbench, monkeypatch):
    window = workbench
    window._show_banner('正常提示')
    assert not window.feedback_error_button.isVisible()
    window._request_error('documents.activate', 'private-error /secret/private-path.txt')
    assert window.feedback_error_button.isVisible()
    window.feedback_error_button.click()
    dialog = window._incident_dialog
    assert not dialog.details_screen.isVisible() and not dialog.editor.content()
    assert '工程与图纸' in dialog.summary.text() and '打开' in dialog.summary.text()
    assert dialog.include_log.isChecked()
    dialog.include_log.click()
    assert not dialog.include_log.isChecked()
    dialog.details_toggle.click()
    assert dialog.details_screen.isVisible() and dialog.details_toggle.isChecked()
    for action in ('launch', 'connect', 'refresh', 'open'):
        dialog.step_action.setCurrentIndex(dialog.step_action.findData(action))
        dialog.add_step.click()
    dialog.up.click()
    dialog.remove.click()
    dialog.fields['impact'].setCurrentIndex(dialog.fields['impact'].findData('blocker'))
    dialog.fields['frequency'].setCurrentIndex(dialog.fields['frequency'].findData('always'))
    dialog.primary.click()
    assert dialog.preview.isReadOnly()
    raw = dialog.preview.toPlainText()
    assert not any(word in raw for word in ('private-', 'secret', 'documents.activate', 'sheet-1', 'eda-A'))
    payload = json.loads(raw)
    assert payload['schema'] == 1 and 'content' not in payload
    assert not dialog.content_preview.isVisible()
    assert payload['kind'] == 'failure' and payload['operation'] == 'open'
    assert payload['area'] == 'documents' and payload['component'] == 'desktop'
    assert payload['runtime'] == '1.2.3' and payload['shell'] == '1.2.0' and payload['connected']
    assert payload['impact'] == 'blocker' and payload['frequency'] == 'always'
    assert payload['steps'] == ['launch', 'connect', 'refresh']
    assert not payload['frames'] and payload['source'] == 'manual'
    dialog.primary.click()  # The second press of a double click is ignored.
    assert reports.status(dialog.directory)['pending'] == 0
    submit = Mock(wraps=reports.submit)
    monkeypatch.setattr(reports, 'submit', submit)
    _confirm(dialog)
    submit.assert_called_once_with(dialog.directory, payload)
    state = reports.status(dialog.directory)
    assert state['pending'] == 1 and not state['auto']
    assert state['last_id'] == payload['report_id'] == dialog.receipt.text()
    assert '服务器已接收' not in dialog.delivery.text()
    dialog.copy.click()
    assert QApplication.clipboard().text() == payload['report_id']
    dialog.primary.click()
    assert submit.call_count == 1


def test_back_edit_cancel_and_revocation_never_enqueue(workbench):
    dialog = _open(workbench)
    dialog.details_toggle.click()
    for _ in range(9):
        dialog.add_step.click()
    assert dialog.step_list.count() == 8 and not dialog.add_step.isEnabled()
    dialog.primary.click()
    previous = json.loads(dialog.preview.toPlainText())
    dialog.back.click()
    dialog.remove.click()
    dialog.primary.click()
    edited = json.loads(dialog.preview.toPlainText())
    assert edited['report_id'] != previous['report_id'] and len(edited['steps']) == 7
    usage_reporting.consent(dialog.directory, False)
    _confirm(dialog)
    assert dialog.message.isVisible() and dialog.message.objectName() == 'dialogError'
    assert not dialog.primary.isEnabled()
    assert reports.status(dialog.directory)['pending'] == 0


def test_rich_preview_masks_text_keeps_inline_image_and_queues_only_after_confirmation(workbench, monkeypatch):
    dialog = _open(workbench)
    draft = _write_feedback(dialog)
    dialog.primary.click()
    assert dialog.content_preview.isVisible() and dialog.content_preview.edit.isReadOnly()
    assert '遮盖部分敏感文字' in dialog.review_notice.text() and '截图不会自动脱敏' in dialog.review_notice.text()
    metadata = json.loads(dialog.preview.toPlainText())
    assert metadata['schema'] == 2 and 'content' not in metadata
    content = dialog.content_preview.content()
    assert content[:2] == draft[:2] and content[1]['image'] not in dialog.preview.toPlainText()
    assert '报错' in dialog.content_preview.edit.toPlainText()
    assert 'demo-synthetic-private' not in str(content) and 'test@example.test' not in str(content)
    assert dialog.payload == {**metadata, 'content': content}
    assert reports.status(dialog.directory)['pending'] == 0

    dialog.back.click()
    assert dialog.editor.content() == draft and dialog.payload is None
    dialog.editor.edit.moveCursor(QTextCursor.MoveOperation.End)
    dialog.editor.edit.insertPlainText('\n再次打开后恢复。')
    dialog.primary.click()
    edited = json.loads(dialog.preview.toPlainText())
    assert edited['report_id'] != metadata['report_id']
    assert dialog.content_preview.edit.toPlainText().endswith('再次打开后恢复。')
    reviewed = {**edited, 'content': dialog.content_preview.content()}
    submit = Mock(wraps=reports.submit)
    monkeypatch.setattr(reports, 'submit', submit)
    dialog.primary.click()
    submit.assert_not_called()
    _confirm(dialog)
    submit.assert_called_once_with(dialog.directory, reviewed)
    assert reports.status(dialog.directory)['pending'] == 1 and not dialog.auto.isChecked()
    dialog.back.click()
    assert not dialog.editor.content() and not dialog.content_preview.content()
    assert not dialog.editor.edit.document().isUndoAvailable()


def test_only_explicit_paste_reads_clipboard_and_removed_image_is_not_reviewed_again(workbench, app):
    if app.platformName() != 'offscreen':
        pytest.skip('Leave the system clipboard untouched.')
    reads = []

    class ClipboardImage(QMimeData):
        def retrieveData(self, mime_type, preferred_type):
            reads.append(mime_type)
            return super().retrieveData(mime_type, preferred_type)

    image = QImage(48, 48, QImage.Format.Format_RGB32)
    image.fill(0xFF008877)
    mime = ClipboardImage()
    mime.setImageData(image)
    app.clipboard().setMimeData(mime)
    try:
        dialog = _open(workbench)
        assert not reads and not dialog.editor.content()
        QTest.keyClick(app.focusWidget(), Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        assert reads and 'image' in dialog.editor.content()[0]
        reads.clear()
        dialog.primary.click()
        assert dialog.content_preview.isVisible() and dialog.content_preview.content() == dialog.editor.content()
        dialog.back.click()
        dialog.editor.edit.clear()
        dialog.primary.click()
        assert dialog.payload['schema'] == 1 and 'content' not in dialog.payload
        assert not dialog.content_preview.isVisible() and not dialog.content_preview.content()
        assert not reads and reports.status(dialog.directory)['pending'] == 0
    finally:
        app.clipboard().clear()


def test_invalid_editor_content_does_not_fall_back_to_a_report_without_content(workbench, monkeypatch):
    dialog = _open(workbench)
    dialog.editor.edit.insertPlainText('原始草稿')
    preview = Mock()
    monkeypatch.setattr(reports, 'preview', preview)
    monkeypatch.setattr(dialog.editor, 'content', Mock(side_effect=ValueError('请缩短正文。')))
    dialog.primary.click()
    preview.assert_not_called()
    assert dialog.editor.isVisible() and dialog.editor.edit.toPlainText() == '原始草稿'
    assert dialog.message.isVisible() and dialog.message.text() == '请缩短正文。'
    assert dialog.primary.isEnabled() and dialog.payload is None


@pytest.mark.parametrize('change', ['content', 'consent'])
def test_rich_preview_tampering_or_revocation_blocks_submission(workbench, monkeypatch, change):
    dialog = _open(workbench)
    draft = _write_feedback(dialog)
    dialog.primary.click()
    if change == 'content':
        dialog.content_preview.edit.setPlainText('预览被修改')
        submit = Mock()
        monkeypatch.setattr(reports, 'submit', submit)
    else:
        usage_reporting.consent(dialog.directory, False)
    _confirm(dialog)
    if change == 'content':
        submit.assert_not_called()
    assert dialog.message.isVisible() and not dialog.primary.isEnabled()
    assert reports.status(dialog.directory)['pending'] == 0
    dialog.back.click()
    assert dialog.editor.content() == draft


def test_optional_reporting_queue_and_clear_confirmation(workbench, monkeypatch):
    dialog = _open(workbench)
    dialog.primary.click()
    _confirm(dialog)
    assert dialog.auto.isVisible() and not dialog.auto.isChecked()
    dialog.auto.click()
    assert reports.status(dialog.directory)['auto']
    dialog.auto.click()
    state = reports.status(dialog.directory)
    assert state['pending'] == 1 and not state['auto']
    retry = Mock()
    monkeypatch.setattr(reports, 'retry', retry)
    dialog.retry.click()
    retry.assert_called_once_with(dialog.directory, force=True)
    monkeypatch.setattr(QMessageBox, 'exec', lambda box: None)
    dialog.clear.click()
    assert reports.status(dialog.directory)['pending'] == 1
    monkeypatch.setattr(QMessageBox, 'clickedButton', lambda box: next(
        b for b in box.buttons() if box.buttonRole(b) == QMessageBox.ButtonRole.DestructiveRole))
    dialog.clear.click()
    assert reports.status(dialog.directory)['pending'] == 0
    assert not dialog.clear.isEnabled() and not dialog.retry.isEnabled()


def test_receipt_appears_only_after_server_acknowledges(workbench, monkeypatch):
    dialog = _open(workbench)
    dialog.manage.click()
    state = dict(auto=False, pending=1, last_id='a' * 32, last_state='pending')
    monkeypatch.setattr(reports, 'status', lambda directory, **kwargs: state.copy())
    dialog._sync()
    assert dialog.copy.text() == '复制编号' and dialog.poll.isActive()
    state.update(last_state='sent', pending=0)
    dialog._sync()
    assert dialog.copy.text() == '复制回执' and not dialog.poll.isActive()
    assert '服务器已接收' in dialog.delivery.text()
    dialog.copy.click()
    assert QApplication.clipboard().text() == state['last_id']


def test_editing_payload_after_preview_blocks_submission(workbench, monkeypatch):
    dialog = _open(workbench)
    dialog.primary.click()
    dialog.preview.setPlainText('{}')
    submit = Mock()
    monkeypatch.setattr(reports, 'submit', submit)
    _confirm(dialog)
    submit.assert_not_called()
    assert not dialog.primary.isEnabled()
    dialog.back.click()
    assert dialog.primary.isEnabled()


def test_manual_record_stays_pinned_when_a_later_report_is_queued(workbench):
    dialog = _open(workbench)
    dialog.primary.click()
    _confirm(dialog)
    own = dialog.receipt.text()
    another = reports.preview(dialog.directory, 'desktop', 'other')
    reports.submit(dialog.directory, another)
    dialog._sync()
    assert dialog.receipt.text() == own != another['report_id']
    assert dialog.pending.text() == '2 条待发'


def test_manual_error_log_from_selected_trace_is_reviewed_and_optional(workbench):
    from exiaor_eda_mcp import incident_payload
    window = workbench
    panel = window.log_panel
    window.state['sessions'][0]['eda_version'] = '4.1.126'
    panel.show_details({'operation': 'documents.close', 'state': 'failed', 'project_id': 'private-project',
                        'error': 'exclusive_editor_control=True token=abcde C:\\Users\\demo\\private.txt'})
    assert '暂停手动编辑' in panel.error_summary.text()
    panel.report_error.click()
    dialog = window._incident_dialog
    assert dialog.include_log.isChecked()
    assert dialog.log_bar.isEnabled() and dialog.include_log.x() > dialog.log_hint.x()
    assert dialog.back.x() > dialog.width() / 2
    dialog.primary.click()
    p = dialog.payload
    assert p['schema'] == 3 and p['source'] == 'manual' and p['content'] == []
    assert p['code'] == 'conflict' and p['operation'] == 'close'
    assert incident_payload.valid(window.settings.directory, p)
    assert p['diagnostic'] in dialog.preview.toPlainText()
    for expected in ('4.1.126', '1.2.0', '1.2.3', '本机后台', '工作台', 'documents.close'):
        assert expected in p['diagnostic']
    for private in ('private-project', 'abcde', 'demo', 'private.txt'):
        assert private not in p['diagnostic']
    assert not incident_payload.valid(window.settings.directory, {**p, 'source': 'auto'})
    dialog._back()
    dialog.include_log.click()
    dialog.primary.click()
    assert 'diagnostic' not in dialog.payload
    assert dialog.payload['schema'] == 1
    dialog.reject()
    panel.show_details({'state':'completed', 'warning_messages':['仅列出前 50 个项目']})
    assert panel.report_error.isHidden()
    assert panel.error_summary.objectName() == 'warningMessage'


def test_report_banner_error_and_switch_back(workbench):
    w = workbench
    w._request_error('documents.close', 'RequestError: exclusive_editor_control=True')
    assert '占用' in w.banner.text()
    w.feedback_error_button.click()
    dialog = w._incident_dialog
    dialog.primary.click()
    assert 'exclusive_editor_control' in dialog.payload['diagnostic']
    _confirm(dialog)
    assert reports.status(w.settings.directory)['last_state'] in {'pending', 'disabled'}
    assert not dialog.include_log.isChecked()


def test_diagnosis_and_whole_trace(tmp_path):
    import sqlite3
    from exiaor_eda_mcp.incident_diagnostics import diagnose, snapshot, render_log
    assert diagnose('github.check','getaddrinfo failed').code == 'network'
    assert diagnose('dashboard.state','ConnectionRefusedError').code == 'unavailable'
    assert diagnose('eda.run','unsupported host version','4.1.126').code == 'dependency'
    assert diagnose('documents.activate','EDA session is no longer connected').component == 'plugin'
    assert diagnose('documents.close','timeout').code == 'timeout'
    with sqlite3.connect(tmp_path/'state.sqlite3') as db:
        db.execute('CREATE TABLE timings(trace_id,started,value,state)')
        db.executemany('INSERT INTO timings VALUES(?,?,?,?)', [
            ('a',i,json.dumps({'stage':f'phase-{i}', 'arguments':{'password':'hidden'}}),'failed')
            for i in range(233)])
        db.execute('INSERT INTO timings VALUES(?,?,?,?)', ('b',0,json.dumps({'stage':'unrelated'}),'failed'))
    log = render_log(tmp_path,snapshot('documents.list','timeout',{},trace_id='a'))
    assert 'phase-0' in log and 'phase-232' in log and 'hidden' not in log and 'unrelated' not in log


def test_reviewable_reproduction_and_disabled_empty_bar(workbench):
    from exiaor_eda_mcp.incident_diagnostics import snapshot, reproduction_context, render_log
    window = workbench
    empty = _open(window)
    assert not empty.log_bar.isEnabled() and not empty.include_log.isEnabled()
    empty.close()
    context = reproduction_context({'document':{'id':'private-id','type':3}},
        {'document_id':'private-id','exclusive_editor_control':True, 'args':['sensitive-payload']}, connections=2)
    event = snapshot('documents.close', 'failed', window.state, row={'stage':'request',
        'reproduction':context, 'operation':'documents.close','state':'failed', 'finished':'11:00:02'},
        diagnostics={'items':[{'stage':'host','state':'failed','finished':'11:00:01'}]})
    log = render_log(window.settings.directory, event)
    for part in ('复现参考','目标 当前图纸','活动页 PCB','独占编辑确认开启','最早记录到失败的阶段  host'):
        assert part in log
    assert 'sensitive-payload' not in log and 'private-id' not in log
