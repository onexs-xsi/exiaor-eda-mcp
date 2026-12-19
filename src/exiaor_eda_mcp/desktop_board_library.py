"""PCB picker lists and the local mirror library."""

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QTabBar, QVBoxLayout,
)

from .desktop_interaction import action_state
from .desktop_logs import local_time


class BoardChoiceList(QListWidget):
    """Keep the selected identity and scroll position when the backend refreshes."""

    def __init__(self, name):
        super().__init__()
        self.setAccessibleName(name)
        self.setWordWrap(True)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._entries = None
        self._empty = ''

    def selected(self):
        item = self.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def select_id(self, identity):
        for index in range(self.count()):
            if self.item(index).data(Qt.ItemDataRole.UserRole) == identity:
                self.setCurrentRow(index)
                break

    def replace(self, entries, empty, *, preferred=None):
        if entries == self._entries and empty == self._empty:
            if preferred is not None:
                self.select_id(preferred)
            return
        selected = preferred if preferred is not None else self.selected()
        position = self.verticalScrollBar().value()
        self._entries, self._empty = entries, empty
        with QSignalBlocker(self):
            self.clear()
            for title, identity, details in entries:
                item = QListWidgetItem(title, self)
                item.setData(Qt.ItemDataRole.UserRole, identity)
                item.setToolTip(details or title)
            if not entries:
                item = QListWidgetItem(empty, self)
                item.setFlags(Qt.ItemFlag.NoItemFlags)
            elif selected is None:
                self.setCurrentRow(0)
            else:
                self.select_id(selected)
            self.verticalScrollBar().setValue(position)


def design_version(row):
    head = row.get('latest_candidate')
    if not head:
        return '原板基准'
    from .desktop_board_sandbox import _ACTIONS
    return head.get('name') or _ACTIONS.get(head.get('operation'), '最新方案')


def mirror_list_entry(row, *, in_library=False, baseline=False):
    identity = row['mirror_id']
    original = row.get('board_name') or identity
    title = row.get('alias') or original
    when = local_time(row.get('captured_at'), pattern='%Y-%m-%d %H:%M')
    head = row.get('latest_candidate') if not baseline else None
    version = design_version(row) if head else '原板基准'
    updated = (head or {}).get('created_at') or row.get('design_created_at') or row.get('captured_at')
    caption = f"{version} · {local_time(updated, pattern='%m-%d %H:%M')}"
    if in_library and row.get('favorite'):
        title = '★ ' + title
    details = [title, f'原板读取于 {when}', f'设计 {identity[:7]}']
    if head:
        details.append(f"打开最新方案 · {version} · {head['branch_id'][:7]}")
    if row.get('alias'):
        details.append(original)
    if row.get('source_fingerprint'):
        details.append(row['source_fingerprint'])
    if row.get('deleted_at'):
        details.append('移入回收站 ' + local_time(row['deleted_at'], pattern='%Y-%m-%d %H:%M'))
    if row.get('note'):
        details.append(row['note'])
    return f'{title}\n{caption}', identity, '\n'.join(details)


class MirrorLibrary(QDialog):
    PAGE_SIZE = 30

    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.setWindowTitle('PCB 设计库')
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(720, 530)
        self.serial = 0
        self.offset = 0
        self.next_offset = None
        self.rows = {}
        self.loaded_scope = None
        self.preferred = None
        self.loading = False
        self.mutation = None
        self.editor_key = None

        layout = QVBoxLayout(self)
        self.views = QTabBar()
        self.views.setAccessibleName('设计库分区')
        self.views.setExpanding(False)
        for title, mode in (('已保存', 'saved'), ('已归档', 'archived'), ('回收站', 'trashed')):
            self.views.setTabData(self.views.addTab(title), mode)
        layout.addWidget(self.views)
        filters = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText('搜索设计名、板名、标签或备注')
        self.query.setAccessibleName('搜索设计库')
        self.query.setClearButtonEnabled(True)
        filters.addWidget(self.query, 1)
        self.favorite = QCheckBox('只看收藏')
        self.refresh = QPushButton('刷新')
        filters.addWidget(self.favorite)
        filters.addWidget(self.refresh)
        layout.addLayout(filters)

        body = QHBoxLayout()
        results = QVBoxLayout()
        self.list = BoardChoiceList('PCB 设计列表')
        self.list.replace([], '等待读取设计')
        self.list.currentItemChanged.connect(self.selection)
        self.list.itemActivated.connect(self.open_selected)
        results.addWidget(self.list, 1)
        pager = QHBoxLayout()
        self.count = QLabel()
        pager.addWidget(self.count, 1)
        self.back = QPushButton('上一页')
        self.next = QPushButton('下一页')
        self.back.clicked.connect(lambda: self.search(max(0, self.offset - self.PAGE_SIZE)))
        self.next.clicked.connect(lambda: self.search(self.next_offset) if self.next_offset is not None else None)
        pager.addWidget(self.back)
        pager.addWidget(self.next)
        results.addLayout(pager)
        body.addLayout(results, 3)

        details = QVBoxLayout()
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        self.alias = QLineEdit()
        self.tags = QLineEdit()
        self.note = QLineEdit()
        self.star = QCheckBox('收藏此设计')
        self.alias.setMaxLength(100)
        self.note.setMaxLength(2000)
        form.addRow('设计名称', self.alias)
        form.addRow('标签（逗号分隔）', self.tags)
        form.addRow('备注', self.note)
        form.addRow(self.star)
        details.addLayout(form)
        self.save = QPushButton('保存信息')
        self.compare_button = QPushButton('设为对比基线')
        self.compare_button.setToolTip('比较同一项目、同一 PCB 的原板基准')
        details.addWidget(self.save)
        details.addWidget(self.compare_button)
        details.addStretch()
        body.addLayout(details, 2)
        layout.addLayout(body, 1)

        self.status = QLabel()
        self.status.setAccessibleName('设计库操作结果')
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(26)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.delete = QPushButton('删除…')
        self.archive = QPushButton('归档设计')
        actions.addWidget(self.delete)
        actions.addWidget(self.archive)
        actions.addStretch()
        self.open_button = QPushButton('打开设计')
        close = QPushButton('关闭')
        actions.addWidget(self.open_button)
        actions.addWidget(close)
        layout.addLayout(actions)

        self.debounce = QTimer(self)
        self.debounce.setInterval(250)
        self.debounce.setSingleShot(True)
        self.debounce.timeout.connect(self.reset)
        self.query.textChanged.connect(self._query_changed)
        self.query.returnPressed.connect(self.reset)
        self.views.currentChanged.connect(self.reset)
        self.favorite.toggled.connect(self.reset)
        self.refresh.clicked.connect(lambda: self.search(self.offset))
        self.save.clicked.connect(self.update_label)
        self.archive.clicked.connect(self.archive_or_restore)
        self.delete.clicked.connect(self.confirm_delete)
        self.compare_button.clicked.connect(self.pick_baseline)
        self.open_button.clicked.connect(self.open_selected)
        close.clicked.connect(self.reject)
        self.selection()

    def _mode(self):
        return self.views.tabData(self.views.currentIndex())

    def _scope(self):
        return self._mode(), self.query.text(), self.favorite.isChecked(), self.offset

    def _query_changed(self):
        self.serial += 1
        self.loading = True
        self.update_actions()
        self.debounce.start()

    def reset(self, *_, preferred=None):
        self.preferred = preferred
        self.search(0)

    def search(self, offset):
        self.debounce.stop()
        self.serial += 1
        self.offset = offset
        self.loading = True
        self.count.setText('正在读取设计…')
        self.update_actions()
        mode, query, favorites, _ = self._scope()
        self.page.request.emit('board_lab.summaries', dict(
            studio_action='library', serial=self.serial, query=query, offset=offset, limit=self.PAGE_SIZE,
            archived=mode == 'archived', trashed=mode == 'trashed', favorites=favorites,
        ))

    def response(self, data, parameters):
        if parameters.get('serial') != self.serial:
            return
        if self.offset and self.offset >= data['total']:
            self.search(max(0, (data['total'] - 1) // self.PAGE_SIZE) * self.PAGE_SIZE)
            return
        self.rows = {row['mirror_id']: row for row in data['items']}
        empty = '没有匹配的设计' if self.query.text() or self.favorite.isChecked() else {
            'saved': '暂无已保存的设计', 'archived': '暂无归档设计', 'trashed': '回收站为空',
        }[self._mode()]
        self.list.replace([mirror_list_entry(row, in_library=True) for row in self.rows.values()],
                          empty, preferred=self.preferred)
        self.preferred = None
        self.next_offset = data['next_offset']
        self.count.setText(f"共 {data['total']} 个设计 · 本页 {len(self.rows)}")
        self.loaded_scope = self._scope()
        self.loading = False
        self.selection()

    def current(self):
        return self.list.selected()

    def selection(self, *_):
        key = self.current()
        if key != self.editor_key:
            self.editor_key = key
            row = self.rows.get(key, {})
            self.alias.setText(row.get('alias', ''))
            self.tags.setText(', '.join(row.get('tags', [])))
            self.note.setText(row.get('note', ''))
            self.star.setChecked(bool(row.get('favorite')))
        self.update_actions()

    def _ready(self):
        return (self.page.connected and not self.loading and self.mutation is None
                and self.loaded_scope == self._scope() and self.current() in self.rows)

    def update_actions(self):
        ready = self._ready()
        trashed = self._mode() == 'trashed'
        page_idle = not (self.page._pending or self.page._local_pending)
        editable = ready and not trashed
        for control in (self.alias, self.tags, self.note, self.star):
            control.setEnabled(editable)
        compatible = editable and bool(self.page._header) and all(
            self.rows[self.current()].get(field) == self.page._header.get(field)
            for field in ('project_id', 'document_id')
        )
        self.archive.setText('恢复设计' if self._mode() != 'saved' else '归档设计')
        self.delete.setVisible(not trashed)
        for control, available in ((self.save, editable), (self.delete, editable and page_idle),
                                   (self.archive, ready), (self.compare_button, compatible),
                                   (self.open_button, editable and page_idle)):
            action_state(control, available=available, busy=self.mutation is not None)
        may_page = self.page.connected and not self.loading and self.loaded_scope == self._scope()
        self.back.setEnabled(may_page and self.offset > 0)
        self.next.setEnabled(may_page and self.next_offset is not None)
        self.refresh.setEnabled(self.page.connected and not self.loading)

    def _mutate(self, operation, **values):
        if not self._ready():
            return
        target = self.current()
        self.mutation = (operation, target)
        self.status.setText('正在更新设计…')
        self.update_actions()
        self.page.request.emit(operation, dict(
            mirror_id=target, studio_action='mirror_mutation', **values, **self.page._submit_scope(),
        ))

    def update_label(self):
        tags = [word.strip() for word in self.tags.text().replace('，', ',').split(',') if word.strip()]
        self._mutate('board_lab.label', alias=self.alias.text(), tags=tags,
                     note=self.note.text(), favorite=self.star.isChecked())

    def archive_or_restore(self):
        if self._mode() == 'trashed':
            self._mutate('board_lab.mirror_lifecycle', action='restore')
        else:
            self._mutate('board_lab.label', archived=self._mode() == 'saved')

    def confirm_delete(self):
        if not self.delete.isEnabled():
            return
        target = self.current()
        row = self.rows[target]
        title = row.get('alias') or row.get('board_name') or target
        confirm = QMessageBox(self)
        confirm.setWindowTitle('删除本地设计')
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        confirm.setText(f'将「{title}」移到回收站？')
        confirm.setInformativeText('恢复时会带回关联的本地候选与迭代记录。')
        remove = confirm.addButton('移到回收站', QMessageBox.ButtonRole.DestructiveRole)
        cancel = confirm.addButton('取消', QMessageBox.ButtonRole.RejectRole)
        confirm.setDefaultButton(cancel)
        confirm.setEscapeButton(cancel)
        confirm.exec()
        if confirm.clickedButton() is remove and target == self.current():
            self._mutate('board_lab.mirror_lifecycle', action='trash')

    def mutation_result(self, operation, data, parameters):
        if self.mutation != (operation, parameters.get('mirror_id')):
            return
        self.mutation = None
        if data.get('accepted') is False:
            self.status.setText('协同状态已变化，刷新后可重试。')
            self.update_actions()
            return
        message = {'trashed': '已移到回收站。', 'restored': '设计已恢复。'}.get(data['state'])
        if message is None:
            message = '设计信息已保存。'
            if 'archived' in parameters:
                message = '设计已归档。' if parameters['archived'] else '设计已恢复。'
        self.status.setText(message)
        self.editor_key = None
        self.search(self.offset)
        self.page.mirror_changed(data, message)

    def failure(self, operation, message, parameters):
        if parameters.get('studio_action') == 'library':
            if parameters.get('serial') != self.serial:
                return
            self.loading = False
            self.count.setText('列表读取失败')
        elif self.mutation != (operation, parameters.get('mirror_id')):
            return
        else:
            self.mutation = None
        self.status.setText(message)
        self.update_actions()

    def pick_baseline(self):
        if self.compare_button.isEnabled():
            self.page.studio.use_baseline(self.rows[self.current()])
            self.accept()

    def open_selected(self, *_):
        if self.open_button.isEnabled():
            self.page.open_design(self.rows[self.current()])
            self.accept()
