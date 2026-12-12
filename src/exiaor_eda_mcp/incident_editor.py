"""In-memory editor and preview for manually supplied feedback."""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QMimeData, QSize, Qt, QUrl
from PySide6.QtGui import (
    QFont, QImage, QImageReader, QPainter, QPixmap, QTextCharFormat, QTextCursor,
    QTextDocument, QTextFormat, QTextImageFormat, QTextLength,
)
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QScrollArea, QTextEdit, QToolButton,
    QVBoxLayout, QWidget,
)

from .desktop_theme import local_style
from .desktop_dialog_widgets import label, role
from .incident_content import (
    MAX_IMAGE_BYTES, MAX_IMAGE_SIDE, MAX_IMAGES, MAX_RUNS, MAX_TEXT, MAX_TOTAL_IMAGE_BYTES,
)


_INPUT_BYTES = 16 * 1024 * 1024
_RASTER = {'image/png': b'png', 'image/jpeg': b'jpeg', 'image/bmp': b'bmp'}
_JPEG = QTextFormat.Property.UserProperty
_RUN = _JPEG + 1
_ASPECT = Qt.AspectRatioMode.KeepAspectRatio
_STYLE = """
QTextEdit#incidentEdit {
    background: $entry; border: 1px solid $border; border-radius: 8px; padding: 8px;
    font-family: 'Segoe UI', 'Microsoft YaHei UI'; font-size: 14px; color: $heading;
}
QTextEdit#incidentEdit:focus { border-color: $focus; }
QToolButton { color: $value; background: transparent; border: none; border-radius: 5px;
    min-height: 23px; min-width: 16px; padding: 2px 4px; font-size: 13px; }
QToolButton:hover, QToolButton:focus { background: $header; }
QToolButton:checked { background: $accentSoft; color: $accent; }
QToolButton:disabled { color: $disabled; }
QToolButton#insert { font-weight: 600; color: $accent; }
QToolButton#bold { font-weight: 700; }
QToolButton#italic { font-style: italic; }
QToolButton#underline { text-decoration: underline; }
"""


def _check_size(size):
    if size.isEmpty() or max(size.width(), size.height()) > 16384 or size.width() * size.height() > 24_000_000:
        raise ValueError('图片无法读取或尺寸过大，请裁剪后重试（最多 2400 万像素）。')


def _decode(data, kind):
    if len(data) > _INPUT_BYTES:
        raise ValueError('原图不能超过 16 MiB，请压缩后重试。')
    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, kind)
    reader.setAutoDetectImageFormat(False)
    reader.setAutoTransform(True)
    _check_size(reader.size())
    return reader.read()


def _compress(image, limit):
    _check_size(image.size())
    size = image.size()
    if max(size.width(), size.height()) > MAX_IMAGE_SIDE:
        size = size.scaled(MAX_IMAGE_SIDE, MAX_IMAGE_SIDE, _ASPECT).expandedTo(QSize(1, 1))
    # Render only pixels onto fresh RGB storage. No source metadata or hidden alpha.
    flat = QImage(size, QImage.Format.Format_RGB32)
    flat.fill(Qt.GlobalColor.white)
    with QPainter(flat) as painter:
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(flat.rect(), image)
    for quality in (90, 78, 64, 48):
        result = QBuffer()
        result.open(QIODevice.OpenModeFlag.WriteOnly)
        if not flat.save(result, 'JPEG', quality):
            raise ValueError('无法转换图片，请换一张图片。')
        if result.size() <= limit:
            return bytes(result.data())
        if quality == 64 and max(flat.width(), flat.height()) > 1440:
            flat = flat.scaled(1440, 1440, _ASPECT, Qt.TransformationMode.SmoothTransformation)
    raise ValueError('压缩后单张图片最多 768 KiB，合计最多 1.5 MiB。请裁剪或移除图片。')


def _format(style, mask=15):
    fmt = QTextCharFormat()
    if mask & 1:
        fmt.setFontWeight(QFont.Weight.Bold if style & 1 else QFont.Weight.Normal)
    if mask & 2:
        fmt.setFontItalic(bool(style & 2))
    if mask & 4:
        fmt.setFontUnderline(bool(style & 4))
    if mask & 8:
        fmt.setFontFixedPitch(bool(style & 8))
        fmt.setFontFamilies(['Consolas', 'Microsoft YaHei UI'] if style & 8 else ['Segoe UI', 'Microsoft YaHei UI'])
    return fmt


def _style(fmt):
    return (int(fmt.fontWeight() >= QFont.Weight.Bold) | (fmt.fontItalic() << 1)
            | (fmt.fontUnderline() << 2) | (fmt.fontFixedPitch() << 3))


def _fragments(document):
    block = document.begin()
    while block.isValid():
        if block.position():
            # Enter just after an image can copy its format to the paragraph break.
            fmt = block.charFormat()
            yield '\n', QTextCharFormat() if fmt.isImageFormat() else fmt, block.position() - 1
        it = block.begin()
        while not it.atEnd():
            fragment = it.fragment()
            yield fragment.text(), fragment.charFormat(), fragment.position()
            it += 1
        block = block.next()


def _insert_jpeg(cursor, data):
    image = QImage.fromData(data, 'JPEG')
    if image.isNull() or max(image.width(), image.height()) > MAX_IMAGE_SIDE:
        raise ValueError('无法预览这张图片。')
    name = 'incident:' + hashlib.sha256(data).hexdigest()
    if image.width() > 420 or image.height() > 220:
        image = image.scaled(420, 220, _ASPECT, Qt.TransformationMode.SmoothTransformation)
    cursor.document().addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
    fmt = QTextImageFormat()
    fmt.setName(name)
    fmt.setMaximumWidth(QTextLength(QTextLength.Type.PercentageLength, 98))
    fmt.setProperty(_JPEG, QByteArray(data))
    style = _style(cursor.charFormat())
    cursor.insertImage(fmt)
    cursor.setCharFormat(_format(style))


class _TextEdit(QTextEdit):
    def createMimeDataFromSelection(self):
        cursor = self.textCursor()
        if cursor.selectedText() == '\ufffc' and cursor.charFormat().isImageFormat():
            # Qt normally copies just the object replacement character as plain text.
            mime = QMimeData()
            mime.setImageData(QImage.fromData(cursor.charFormat().property(_JPEG), 'JPEG'))
            return mime
        return super().createMimeDataFromSelection()

    def canInsertFromMimeData(self, source):
        return bool(source and not self.isReadOnly() and (
            source.hasImage() or any(source.hasFormat(t) for t in _RASTER)
            or (source.hasText() and not source.hasUrls())))

    def insertFromMimeData(self, source):
        if self.isReadOnly():
            return
        owner = self.parentWidget()
        try:
            if not self.canInsertFromMimeData(source):
                raise ValueError('请复制文字或截图，或用“图片”选择本机文件。')
            if source.hasImage():
                image = source.imageData()
                if isinstance(image, QPixmap):
                    image = image.toImage()
                if isinstance(image, QImage):
                    owner._add_image(image)
                    return
            for mime, kind in _RASTER.items():
                if source.hasFormat(mime):
                    owner._add_image(_decode(source.data(mime), kind))
                    return
            # Ignore HTML, URL lists and any embedded or linked resources.
            if source.hasUrls() or not source.hasText():
                raise ValueError('剪贴板中没有可用的文字或图片。')
            text = source.text().replace('\r\n', '\n').replace('\r', '\n')
            if '\ufffc' in text:
                raise ValueError('请分开复制文字与图片，或直接粘贴截图。')
            if len(text) > MAX_TEXT:
                raise ValueError(f'单次粘贴最多 {MAX_TEXT} 字，请精简后重试。')
            self.insertPlainText(text)
        except ValueError as error:
            owner._error(str(error))

    def mouseDoubleClickEvent(self, event):
        point = event.position()
        point.setX(point.x() + self.horizontalScrollBar().value())
        point.setY(point.y() + self.verticalScrollBar().value())
        fmt = self.document().documentLayout().formatAt(point)
        if not fmt.isImageFormat():
            return super().mouseDoubleClickEvent(event)
        photo = QPixmap()
        photo.loadFromData(fmt.property(_JPEG), 'JPEG')
        dialog = QDialog(self)
        dialog.setWindowTitle(f'发送图片预览 · {photo.width()} × {photo.height()} · 100%')
        scroll = QScrollArea()
        scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        view = QLabel()
        view.setPixmap(photo)
        scroll.setWidget(view)
        QVBoxLayout(dialog).addWidget(scroll)
        dialog.resize((photo.size() + QSize(48, 48)).boundedTo(dialog.screen().availableSize() * 0.85))
        dialog.exec()
        dialog.deleteLater()


class IncidentEditor(QWidget):
    def __init__(self, parent=None, *, read_only=False):
        super().__init__(parent)
        local_style(self, _STYLE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.edit = _TextEdit(self)
        self.edit.setObjectName('incidentEdit')
        self.edit.setAccessibleName('反馈预览' if read_only else '问题描述')
        self.edit.setReadOnly(read_only)
        self.edit.setAcceptRichText(False)
        self.edit.setAcceptDrops(False)
        self.edit.setTabChangesFocus(True)
        self.setFocusProxy(self.edit)
        if not read_only:
            self.edit.setPlaceholderText('你做了什么？哪里与预期不同？')
            self._toolbar(layout)
        layout.addWidget(self.edit)
        self.status = label('', 'dialogTip')
        layout.addWidget(self.status)
        self.edit.textChanged.connect(self._refresh)
        self._refresh()

    def _toolbar(self, layout):
        bar = QHBoxLayout()
        bar.setSpacing(1)
        layout.addLayout(bar)

        def tool(text, tip, action, name='', shortcut=''):
            item = QToolButton()
            item.setText(text)
            item.setObjectName(name)
            item.setToolTip(tip + (f' ({shortcut})' if shortcut else ''))
            item.setAccessibleName(tip)
            if shortcut:
                item.setShortcut(shortcut)
            item.clicked.connect(action)
            bar.addWidget(item)
            return item

        toggles = {}
        for flag, name, text, tip, key in (
                (1, 'bold', 'B', '加粗', 'Ctrl+B'), (2, 'italic', 'I', '斜体', 'Ctrl+I'),
                (4, 'underline', 'U', '下划线', 'Ctrl+U'), (8, 'code', '</>', '等宽代码', '')):
            item = tool(text, tip, lambda checked, bit=flag: self._toggle(bit, checked), name, key)
            item.setCheckable(True)
            toggles[flag] = item

        def sync(fmt):
            for bit, item in toggles.items():
                item.setChecked(bool(_style(fmt) & bit))

        self.edit.currentCharFormatChanged.connect(sync)
        tool('•', '插入项目符号', self._bullet)
        undo = tool('撤销', '撤销上一步 (Ctrl+Z)', self.edit.undo)
        undo.setEnabled(False)
        self.edit.undoAvailable.connect(undo.setEnabled)
        bar.addStretch()
        tool('图片', '选择本机图片', self._pick, 'insert')
        tool('粘贴', '粘贴截图或文字 (Ctrl+V)', self.edit.paste, 'insert')

    def _toggle(self, bit, checked):
        self.edit.mergeCurrentCharFormat(_format(bit if checked else 0, bit))
        self.edit.setFocus()

    def _bullet(self):
        cursor = self.edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
        cursor.insertText('• ')
        self.edit.setTextCursor(cursor)
        self.edit.setFocus()

    def _error(self, message):
        role(self.status, 'dialogError')
        self.status.setText(message)
        self.status.show()

    def _refresh(self):
        text = self.edit.toPlainText()
        images = text.count('\ufffc')
        length = len(text) - images
        if length > MAX_TEXT:
            self._error(f'已输入 {length} 字，请精简至 {MAX_TEXT} 字以内。')
            return
        role(self.status, 'dialogTip')
        hint = '双击图片查看原尺寸' if images else ''
        if self.edit.isReadOnly():
            self.status.setText(hint)
            self.status.setVisible(bool(images))
        else:
            counts = f'{length} / {MAX_TEXT} 字  ·  {images} / {MAX_IMAGES} 张图片'
            self.status.setText(counts + ('  ·  ' + hint if images else ''))
            self.status.setToolTip('图片自动转为 JPEG，单张最多 768 KiB，合计最多 1.5 MiB。')

    def _pick(self):
        name, _ = QFileDialog.getOpenFileName(self, '插入图片', '', '图片 (*.png *.jpg *.jpeg *.bmp)')
        if not name:
            return
        path = Path(name)
        try:
            if name.replace('\\', '/').startswith('//') or not path.is_absolute():
                raise ValueError('请从本机选择图片。')
            kind = path.suffix.lower().lstrip('.')
            if kind == 'jpg':
                kind = 'jpeg'
            if 'image/' + kind not in _RASTER:
                raise ValueError('请选择 PNG、JPEG 或 BMP 图片。')
            with path.open('rb') as stream:
                self._add_image(_decode(stream.read(_INPUT_BYTES + 1), _RASTER['image/' + kind]))
        except OSError:
            self._error('无法打开文件，请重新选择本机图片。')
        except ValueError as error:
            self._error(str(error))

    def _add_image(self, image):
        cursor = self.edit.textCursor()
        remaining = MAX_TOTAL_IMAGE_BYTES
        count = 0
        for text, fmt, pos in _fragments(self.edit.document()):
            if fmt.isImageFormat():
                for index in range(pos, pos + len(text)):
                    if not cursor.selectionStart() <= index < cursor.selectionEnd():
                        count += 1
                        remaining -= fmt.property(_JPEG).size()
        if count >= MAX_IMAGES:
            raise ValueError(f'最多插入 {MAX_IMAGES} 张图片。请先选中图片并按退格键删除。')
        data = _compress(image, min(remaining, MAX_IMAGE_BYTES))
        _insert_jpeg(cursor, data)
        self.edit.setTextCursor(cursor)
        self.edit.setFocus()

    def content(self) -> list[dict]:
        result = []
        length = images = total = 0
        previous = None
        for text, fmt, _ in _fragments(self.edit.document()):
            if fmt.isImageFormat():
                data = fmt.property(_JPEG)
                images += len(text)
                if images > MAX_IMAGES or not data or data.size() > MAX_IMAGE_BYTES:
                    raise ValueError('请检查图片数量和大小后重试。')
                total += data.size() * len(text)
                if total > MAX_TOTAL_IMAGE_BYTES:
                    raise ValueError('图片合计不能超过 1.5 MiB。')
                encoded = base64.b64encode(data).decode('ascii')
                result.extend({'image': encoded} for _ in text)
                previous = None
            else:
                text = text.replace('\u2028', '\n')
                length += len(text)
                if length > MAX_TEXT:
                    raise ValueError(f'描述最多 {MAX_TEXT} 字，请精简后重试。')
                if any(ord(c) < 32 and c not in '\t\n' for c in text):
                    raise ValueError('描述中有不可显示的控制字符，请删除后重试。')
                key = (_style(fmt), fmt.property(_RUN))
                if key == previous:
                    result[-1]['text'] += text
                else:
                    result.append({'text': text, 'style': key[0]})
                previous = key
            if len(result) > MAX_RUNS:
                raise ValueError(f'图文与格式片段最多 {MAX_RUNS} 个，请减少格式切换。')
        return result

    def set_content(self, content):
        """Render validated manual-report runs without interpreting any markup."""
        self.edit.setUndoRedoEnabled(False)
        self.edit.clear()
        cursor = self.edit.textCursor()
        cursor.beginEditBlock()
        try:
            for index, item in enumerate(content):
                if 'image' in item:
                    _insert_jpeg(cursor, base64.b64decode(item['image'], validate=True))
                else:
                    fmt = _format(item['style'])
                    fmt.setProperty(_RUN, index)
                    cursor.insertText(item['text'], fmt)
        finally:
            cursor.endEditBlock()
            self.edit.setUndoRedoEnabled(not self.edit.isReadOnly())
        self.edit.moveCursor(QTextCursor.MoveOperation.Start)
        self._refresh()
