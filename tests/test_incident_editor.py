"""Use only synthetic clipboard and image data on an isolated Qt platform."""
import base64

import pytest
from PySide6.QtCore import QMimeData, QPoint, Qt, QUrl
from PySide6.QtGui import QImage, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QFileDialog, QScrollArea, QToolButton

from exiaor_eda_mcp import incident_content, incident_editor
from exiaor_eda_mcp.incident_editor import IncidentEditor


@pytest.fixture
def editor(qapp, monkeypatch, tmp_path):
    monkeypatch.setenv('EXIAOR_EDA_MCP_DATA_DIR', str(tmp_path / 'data'))
    widget = IncidentEditor()
    widget.show()
    qapp.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()


def _button(editor, name):
    return next(item for item in editor.findChildren(QToolButton) if item.text() == name)


def _photo(width=640, height=360):
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    image.setText('Description', 'synthetic metadata')
    return image


def _mime(image):
    mime = QMimeData()
    mime.setImageData(image)
    return mime


def test_mixed_clipboard_paste_and_full_size_read_only_preview(editor, qapp, monkeypatch):
    if qapp.platformName() != 'offscreen':
        pytest.skip('Leave the system clipboard untouched.')
    edit = editor.edit
    edit.insertPlainText('👋第一步\n')
    qapp.clipboard().setImage(_photo(3840, 2160))
    try:
        QTest.keyClick(edit, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        edit.insertPlainText('下一步')
        _button(editor, '粘贴').click()
    finally:
        qapp.clipboard().clear()
    runs = editor.content()
    assert len(runs) == 4 and runs[0] == {'text': '👋第一步\n', 'style': 0}
    assert runs[2] == {'text': '下一步', 'style': 0} and runs[3] == runs[1]
    assert incident_content.sanitize(runs) == runs
    data = base64.b64decode(runs[1]['image'], validate=True)
    assert b'synthetic metadata' not in data
    image = QImage.fromData(data, 'JPEG')
    assert (image.width(), image.height()) == (1920, 1080)
    assert image.pixelColor(0, 0).name() == '#ffffff'

    preview = IncidentEditor(read_only=True)
    preview.set_content(runs)
    assert preview.content() == runs
    assert preview.edit.isReadOnly() and not preview.findChildren(QToolButton)
    preview.edit.insertFromMimeData(_mime(_photo()))
    assert preview.content() == runs
    preview.resize(250, 330)
    preview.show()
    qapp.processEvents()
    assert preview.edit.horizontalScrollBar().maximum() == 0
    sizes = []
    monkeypatch.setattr(QDialog, 'exec', lambda dialog: sizes.append(
        dialog.findChild(QScrollArea).widget().pixmap().size()))
    QTest.mouseDClick(preview.edit.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(55, 60))
    assert sizes == [image.size()]
    preview.set_content([])
    assert not preview.content() and not preview.edit.document().isUndoAvailable()
    preview.close()


def test_style_toggles_masked_text_newlines_and_undo(editor):
    edit = editor.edit
    assert not editor.content() and editor.minimumSizeHint().width() <= 256
    edit.insertPlainText('第一步\n\n第二步')
    edit.selectAll()
    for button in ('B', 'I', 'U', '</>'):
        _button(editor, button).click()
    assert editor.content() == [{'text': '第一步\n\n第二步', 'style': 15}]
    _button(editor, '撤销').click()
    assert editor.content() == [{'text': '第一步\n\n第二步', 'style': 7}]
    edit.moveCursor(QTextCursor.MoveOperation.End)
    _button(editor, '•').click()
    assert edit.toPlainText().endswith('• 第二步')
    expected = [{'text': '连接\n', 'style': 3}, {'text': '\n███\n', 'style': 3},
                {'text': '<img src="file:///never-load.png">', 'style': 0}]
    editor.set_content(expected)
    assert editor.content() == expected and not edit.document().isUndoAvailable()
    editor.set_content([])
    edit.undo()
    assert editor.content() == []


def test_image_limits_delete_replace_selection_and_undo(editor, monkeypatch):
    edit = editor.edit
    photo = _mime(_photo())
    for _ in range(4):
        edit.insertFromMimeData(photo)
    assert len(editor.content()) == 3 and '3 张' in editor.status.text()
    QTest.keyClick(edit, Qt.Key.Key_Backspace)
    assert len(editor.content()) == 2
    edit.undo()
    assert len(editor.content()) == 3
    cursor = edit.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.Start)
    cursor.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.KeepAnchor)
    edit.setTextCursor(cursor)
    edit.insertFromMimeData(_mime(_photo(120, 120)))
    runs = editor.content()
    assert len(runs) == 3 and runs[0] != runs[1]
    edit.selectAll()
    QTest.keyClick(edit, Qt.Key.Key_Delete)
    assert not editor.content()
    monkeypatch.setattr(incident_editor, 'MAX_TOTAL_IMAGE_BYTES', 100)
    edit.insertFromMimeData(photo)
    assert not editor.content() and '1.5' in editor.status.text()


def test_newline_after_repositioning_caret_does_not_duplicate_image(editor):
    edit = editor.edit
    edit.insertFromMimeData(_mime(_photo()))
    picture = editor.content()[0]
    edit.selectAll()
    assert edit.createMimeDataFromSelection().hasImage()
    edit.moveCursor(QTextCursor.MoveOperation.Start)
    edit.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClick(edit, Qt.Key.Key_Return)
    edit.insertPlainText('下一步')
    assert editor.content() == [picture, {'text': '\n下一步', 'style': 0}]


def test_urls_markup_invalid_and_oversize_pastes_are_not_loaded(editor):
    edit = editor.edit
    mime = QMimeData()
    mime.setUrls([QUrl('file:///private.png'), QUrl('https://example.invalid/pixel.png')])
    edit.insertFromMimeData(mime)
    mime.clear()
    mime.setHtml('<img src="file:///private.png"><b>忽略</b>')
    edit.insertFromMimeData(mime)
    assert not editor.content()
    mime.setText('纯文本')
    edit.insertFromMimeData(mime)
    assert editor.content() == [{'text': '纯文本', 'style': 0}]
    mime.clear()
    mime.setData('image/png', b'not a picture')
    edit.insertFromMimeData(mime)
    assert '无法读取' in editor.status.text()
    edit.insertFromMimeData(_mime(_photo(16500, 1)))
    assert '尺寸过大' in editor.status.text()
    mime.clear()
    mime.setText('x' * 4001)
    edit.insertFromMimeData(mime)
    assert '4000' in editor.status.text() and edit.toPlainText() == '纯文本'


def test_local_file_selection_limits_before_decode(editor, monkeypatch, tmp_path):
    path = tmp_path / 'synthetic.png'
    assert _photo().save(str(path))
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(path), ''))
    _button(editor, '图片').click()
    expected = editor.content()
    assert len(expected) == 1 and incident_content.sanitize(expected) == expected
    mime = QMimeData()
    mime.setData('image/png', path.read_bytes())
    editor.edit.insertFromMimeData(mime)
    assert editor.content() == expected * 2
    monkeypatch.setattr(incident_editor, '_INPUT_BYTES', 100)
    _button(editor, '图片').click()
    assert '16 MiB' in editor.status.text() and editor.content() == expected * 2
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: ('//invalid/share/test.png', ''))
    _button(editor, '图片').click()
    assert '本机' in editor.status.text() and editor.content() == expected * 2


def test_unicode_limits_and_fragment_validation(editor):
    editor.edit.setPlainText('😀' * 4000)
    assert editor.content() == [{'text': '😀' * 4000, 'style': 0}]
    editor.edit.insertPlainText('界')
    with pytest.raises(ValueError, match='4000'):
        editor.content()
    editor.set_content([{'text': 'a', 'style': index % 2} for index in range(257)])
    with pytest.raises(ValueError, match='256'):
        editor.content()
