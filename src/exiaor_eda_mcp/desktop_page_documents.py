"""Projects & documents tree page construction, rendering and actions."""
from __future__ import annotations

from copy import deepcopy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLineEdit,
    QMessageBox, QSizePolicy, QStyle, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .desktop_theme import glyph as theme_glyph, ink
from .desktop_chrome import ModePicker
from .desktop_interaction import BACKEND_ACTIONS, action_state, conflicts
from .desktop_widgets import (
    button, card, document_kind, document_parameters, duration, first, label, native_icon, page_container, rows,
)


class _SessionPicker(ModePicker):
    def initStyleOption(self, option):
        super().initStyleOption(option)
        field = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, self)
        option.currentText = self.fontMetrics().elidedText(
            option.currentText, Qt.TextElideMode.ElideMiddle, max(0, field.width() - 6))


def build_documents_page(window):
    page, layout = page_container()
    frame, inside = card()
    toolbar = QHBoxLayout()
    toolbar.setSpacing(10)
    toolbar.addWidget(label('工程目录', 'cardTitle'))
    window.document_counts = label('0 个工程 · 0 张图纸', 'muted')
    toolbar.addWidget(window.document_counts)
    toolbar.addSpacing(6)
    window.document_search = QLineEdit()
    window.document_search.setPlaceholderText('搜索工程、图纸或 ID')
    window.document_search.setClearButtonEnabled(True)
    window.document_search.setAccessibleName('搜索工程与图纸')
    window.document_search.textChanged.connect(window._render_documents)
    toolbar.addWidget(window.document_search, 1)
    window.session_filter = _SessionPicker()
    window.session_filter.addItem('全部 EDA 实例', '')
    window.session_filter.setAccessibleName('筛选 EDA 实例')
    window.session_filter.setSizeAdjustPolicy(ModePicker.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    window.session_filter.setFixedWidth(162)
    window.session_filter.setStyleSheet('QComboBox { padding-right: 24px; }')
    window.session_filter.currentTextChanged.connect(window.session_filter.setToolTip)
    window.session_filter.currentIndexChanged.connect(window._render_documents)
    toolbar.addWidget(window.session_filter)
    from .desktop_project_check import ProjectCheckDialog
    window.project_check = button('工程检查', lambda: ProjectCheckDialog(window).exec())
    window.project_check.setToolTip('读取本地 .eprj3 工程，或通过官方 CLI 查看工程与图页')
    toolbar.addWidget(window.project_check)
    window.workspace_refresh = button('重新发现工程', lambda: window.perform('documents.list', {'refresh': True}))
    theme_glyph(window.workspace_refresh, 'refresh', 'accent')
    toolbar.addWidget(window.workspace_refresh)
    inside.addLayout(toolbar)

    window.workspace_warning = label('', 'infoMessage', True)
    window.workspace_warning.hide()
    notice = QHBoxLayout()
    notice.setSpacing(6)
    notice.addWidget(window.workspace_warning, 1)
    window.workspace_more = button('加载更多', lambda: window.perform('documents.list', {
        'refresh': True, 'load_more': True, 'session': window.session_filter.currentData() or '',
    }))
    window.workspace_more.setToolTip('继续读取下一批工程，每个实例最多 50 个')
    window.workspace_more.hide()
    notice.addWidget(window.workspace_more)
    inside.addLayout(notice)
    window.documents_placeholder = QWidget()
    placeholder = QVBoxLayout(window.documents_placeholder)
    placeholder.setSpacing(8)
    placeholder.addStretch()
    glyph = label('')
    theme_glyph(glyph, 'schematic', 'accent', 36)
    placeholder.addWidget(glyph, 0, Qt.AlignmentFlag.AlignHCenter)
    window.documents_empty_title = label('尚未读取到工程图纸', 'cardTitle')
    placeholder.addWidget(window.documents_empty_title, 0, Qt.AlignmentFlag.AlignHCenter)
    window.documents_empty = label('在嘉立创 EDA 专业版打开工程，然后点击「重新发现工程」。', 'muted', True)
    window.documents_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
    placeholder.addWidget(window.documents_empty)
    placeholder.addStretch()
    inside.addWidget(window.documents_placeholder, 1)
    window.documents_tree = QTreeWidget()
    window.documents_tree.setHeaderLabels(['工程 / 图纸', '类型', 'EDA 实例', '状态', '占用者'])
    window.documents_tree.setAccessibleName('工程与图纸列表')
    header = window.documents_tree.header()
    header.setStretchLastSection(False)
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
    window.documents_tree.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    def fit_name_column():
        available = window.documents_tree.viewport().width() - sum(header.sectionSize(i) for i in range(1, 5))
        header.resizeSection(0, max(260, available))
    header.geometriesChanged.connect(fit_name_column)
    header.sectionResized.connect(lambda i, *_: fit_name_column() if i else None)
    for column, width in enumerate((84, 146, 100, 140), start=1):
        window.documents_tree.setColumnWidth(column, width)
    window.documents_tree.setIndentation(18)
    window.documents_tree.setMinimumHeight(190)
    window.documents_tree.setAlternatingRowColors(True)
    window.documents_tree.setUniformRowHeights(True)
    window.documents_tree.setIndentation(19)
    window.documents_tree.setMinimumWidth(0)
    window.documents_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    window.documents_tree.itemSelectionChanged.connect(window._document_selected)
    window.documents_tree.hide()
    inside.addWidget(window.documents_tree, 1)
    layout.addWidget(frame, 1)

    selected_card, selected = card()
    title_row = QHBoxLayout()
    window.selected_title = label('选择图纸', 'cardTitle', True)
    window.selected_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    title_row.addWidget(window.selected_title, 1)
    window.selected_lease = label('未选择', 'statusTagMuted')
    title_row.addWidget(window.selected_lease, 0, Qt.AlignmentFlag.AlignVCenter)
    selected.addLayout(title_row)
    window.selected_detail = label('选择图纸后可切换图页、运行检查或管理占用。', 'muted', True)
    window.selected_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    selected.addWidget(window.selected_detail)

    divider = QFrame()
    divider.setObjectName('divider')
    selected.addWidget(divider)
    window.activate_button = button('在 EDA 中激活', lambda: window._document_action('documents.activate'), True)
    window.close_button = button('关闭已打开图页', lambda: window._document_action('documents.close'))
    window.close_button.setToolTip('若此图页有未保存内容，会先保存；不会删除工程中的图页。')
    window.claim_button = button('占用此图纸', lambda: window._document_action('document.claim'))
    window.renew_button = button('续期 2 分钟', lambda: window._document_action('document.renew'))
    window.release_button = button('释放我的占用', lambda: window._document_action('document.release'))
    window.review_button = button('读取检查报告', window._submit_review)
    window.native_check_button = button('原生检查', window._submit_native_check)

    actions = QHBoxLayout()
    actions.setSpacing(8)
    actions.addWidget(label('图页', 'infoKey'))
    actions.addWidget(window.activate_button)
    actions.addWidget(window.close_button)
    actions.addStretch()
    actions.addWidget(label('检查', 'infoKey'))
    actions.addWidget(window.review_button)
    actions.addWidget(window.native_check_button)
    selected.addLayout(actions)
    leases = QHBoxLayout()
    leases.setSpacing(8)
    leases.addWidget(label('协作', 'infoKey'))
    leases.addWidget(window.claim_button)
    leases.addWidget(window.renew_button)
    leases.addWidget(window.release_button)
    leases.addStretch()
    leases.addWidget(label('检查报告可在「协作与任务」中查看', 'tiny'))
    selected.addLayout(leases)
    for widget in (window.activate_button, window.close_button, window.claim_button, window.renew_button,
                   window.release_button, window.review_button, window.native_check_button):
        widget.setEnabled(False)

    window._native_schematic_result = None
    window.native_check_result = label('', 'muted', True)
    window.native_check_result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    window.native_check_result.hide()
    selected.addWidget(window.native_check_result)
    layout.addWidget(selected_card)
    return page


def sync_session_filter(window, sessions: list[dict]) -> None:
    choices = [('全部 EDA 实例', '')] + [
        (str(first(item, 'name', 'label', default=first(item, 'id', 'session', 'session_id'))),
         str(first(item, 'session', 'id', 'session_id', default='')))
        for item in sessions
    ]
    if choices != [(window.session_filter.itemText(i), window.session_filter.itemData(i)) for i in range(window.session_filter.count())]:
        current_filter = window.session_filter.currentData()
        window.session_filter.blockSignals(True)
        window.session_filter.clear()
        for title, sid in choices:
            window.session_filter.addItem(title, sid)
        window.session_filter.setCurrentIndex(max(0, window.session_filter.findData(current_filter)))
        window.session_filter.blockSignals(False)
        window.session_filter.setToolTip(window.session_filter.currentText())


def enqueue_session_discovery(window, sessions: list[dict]) -> None:
    scopes = {s['id']: (s.get('instance_id'), bool(s.get('active_page_only')),
                         (s.get('document') or {}).get('tab_id') if s.get('active_page_only') else None)
              for s in sessions if s.get('id')}
    previous = getattr(window, '_inventory_scopes', {})
    for sid, scope in previous.items():
        if scopes.get(sid) != scope:
            window._discovered_sessions.discard(sid)
    window._inventory_scopes = scopes
    for session in sessions:
        sid = str(first(session, 'id', 'session', 'session_id', default=''))
        try:
            supports_inventory = tuple(int(part) for part in str(session.get('version', '')).split('.')) >= (0, 1, 14)
        except ValueError:
            supports_inventory = False
        if sid and sid not in window._discovered_sessions and not session.get('inventory_loaded') and supports_inventory:
            window._discovered_sessions.add(sid)
            window._discovery_queue.append(sid)
    discover_next_session(window)


def discover_next_session(window) -> None:
    if window._closed or not window.loaded or window._busy & BACKEND_ACTIONS or 'documents.list' in window._busy or not window._discovery_queue:
        return
    session = window._discovery_queue.popleft()
    window._auto_discovering_session = session
    window._submit('documents.list', {'session': session, 'refresh': True})


def selected_document(window) -> dict | None:
    selected = window.documents_tree.currentItem()
    return selected.data(0, Qt.ItemDataRole.UserRole) if selected else None


def _ancestors(item):
    # IDs are scoped to their parent. Some older extension builds only expose names.
    for field, kind in (('board', '板'), ('schematic', '原理图')):
        if field == 'schematic' and document_kind(item) != 'sch':
            continue
        name, uid = item.get(field + '_name'), item.get(field + '_id')
        if name or uid:
            yield field, str(uid or name), str(name or uid), kind


def _remember_branches(parent, expanded):
    for index in range(parent.childCount()):
        node = parent.child(index)
        key = node.data(0, Qt.ItemDataRole.UserRole + 1)
        if key:
            expanded[tuple(key)] = node.isExpanded()
            _remember_branches(node, expanded)


def _path(node):
    labels = []
    while node:
        labels.append(node.text(0))
        node = node.parent()
    return '  ›  '.join(reversed(labels))


def render_documents(window) -> None:
    selected = selected_document(window)
    selected_key = document_parameters(selected) if selected else None
    query = window.document_search.text().strip().lower()
    selected_session = window.session_filter.currentData()
    def has_more(session):
        page = session.get('project_page') or {}
        return ((not selected_session or first(session, 'id', 'session', 'session_id') == selected_session)
                and page.get('anchor') and page.get('end', 0) < page.get('total', 0))
    window.workspace_more.setVisible(any(has_more(s) for s in rows(window.state.get('sessions'))))
    readonly_sessions = {s.get('id') for s in rows(window.state.get('sessions')) if s.get('document_read_only')}
    pending = (window.state.get('editor') or {}).get('unconfirmed_windows')
    signature = (window._documents, window.state.get('projects'), query, selected_session, readonly_sessions, pending)
    if getattr(window, '_document_render_signature', None) == signature:
        document_selected(window)
        return
    window._document_render_signature = deepcopy(signature)
    vertical = window.documents_tree.verticalScrollBar().value()
    horizontal = window.documents_tree.horizontalScrollBar().value()
    expanded = getattr(window, '_document_expansions', {})
    if not getattr(window, '_document_filtering', False):
        _remember_branches(window.documents_tree.invisibleRootItem(), expanded)
    window._document_expansions = expanded
    window._document_filtering = bool(query)
    count = 0
    projects = {}
    for project in rows(window.state.get('projects')):
        key = (str(first(project, 'session_id', 'session', default='')),
               str(first(project, 'id', 'project_id', 'uuid', default='')))
        projects[key] = project
    grouped_documents = {}
    for document in window._documents:
        target = document_parameters(document)
        key = (target['session'], target['project_id'])
        grouped_documents.setdefault(key, []).append(document)
        if key not in projects:
            projects[key] = {'id': target['project_id'], 'session_id': target['session'],
                             'name': first(document, 'project_name', 'project_title', 'project_id', default='未提供工程名称')}
    window.documents_tree.blockSignals(True)
    window.documents_tree.clear()
    groups = {}
    icons = {
        'project': native_icon('grid', '#738fa9'),
        'sch': native_icon('schematic', '#1b9989'),
        'pcb': native_icon('chip', '#578bd1'),
    }
    for key, project in sorted(projects.items(), key=lambda item: not item[1].get('current', False)):
        session = key[0]
        if selected_session and selected_session != session:
            continue
        name = str(first(project, 'name', 'project_name', 'id'))
        project_matches = not query or query in f'{name} {key[1]}'.lower()
        documents = [
            item for item in grouped_documents.get(key, [])
            if project_matches or query in ' '.join(
                str(item.get(field, '')) for field in ('name', 'title', 'document_name', 'uuid', 'id', 'document_id',
                                                       'board_name', 'board_id', 'schematic_name', 'schematic_id')
            ).lower()
        ]
        if not project_matches and not documents:
            continue
        has_documents = bool(grouped_documents.get(key))
        hint = '' if has_documents else '尚未发现图纸，请刷新工程' if project.get('current') else '请先在 EDA 中打开工程'
        group = QTreeWidgetItem([name, '工程', session, '当前工程' if project.get('current') else '未打开' if not has_documents else '', hint])
        group.setFlags(group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        group.setData(0, Qt.ItemDataRole.UserRole + 1, key)
        group.setToolTip(0, name + ('\n' + hint if hint else ''))
        group.setToolTip(2, session)
        group.setToolTip(4, hint)
        group.setIcon(0, icons['project'])
        font = group.font(0)
        font.setBold(True)
        group.setFont(0, font)
        window.documents_tree.addTopLevelItem(group)
        groups[key] = group
        branches = {}
        count += len(documents)
        for item in documents:
            parent, branch_key = group, key
            for field, uid, title, category in _ancestors(item):
                branch_key += (field, uid)
                if branch_key not in branches:
                    branch = QTreeWidgetItem([title, category])
                    branch.setFlags(branch.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                    branch.setData(0, Qt.ItemDataRole.UserRole + 1, branch_key)
                    branch.setIcon(0, icons['pcb' if field == 'board' else 'sch'])
                    parent.addChild(branch)
                    branch.setToolTip(0, _path(branch))
                    branch.setExpanded(bool(query) or expanded.get(branch_key, True))
                    branches[branch_key] = branch
                parent = branches[branch_key]
            lease = item.get('lease') or item.get('claim') or {}
            owner = first(lease, 'owner_name', 'owner', 'client_name', 'client_id', default='可用') if isinstance(lease, dict) else str(lease)
            if session in readonly_sessions and not lease:
                owner = '只读'
            kind = document_kind(item)
            doc_type = {'sch': '原理图', 'pcb': 'PCB'}.get(kind, str(first(item, 'type', 'document_type', default='图纸')))
            child = QTreeWidgetItem([
                str(first(item, 'name', 'title', 'document_name', 'document_id', 'uuid', 'id')),
                doc_type, session, '当前激活' if item.get('active', item.get('is_active', False)) else '可打开', str(owner),
            ])
            child.setData(0, Qt.ItemDataRole.UserRole, item)
            if kind == 'sch' and item.get('page_index') and parent is not group:
                child.setText(0, f"{item['page_index']}. {child.text(0)}")
                child.setText(1, '图页')
            child.setToolTip(2, session)
            child.setToolTip(4, str(owner))
            if kind in icons:
                child.setIcon(0, icons[kind])
            if item.get('active', item.get('is_active', False)):
                ink(child, 'accent', 3)
            parent.addChild(child)
            child.setToolTip(0, _path(child) + '\n图纸 ID ' + document_parameters(item)['document_id'])
            if selected_key == document_parameters(item):
                window.documents_tree.setCurrentItem(child)
        group.setExpanded(bool(query) or expanded.get(key, bool(project.get('current') or any(item.get('active') for item in documents))))
    window.documents_tree.blockSignals(False)
    window.documents_tree.resizeColumnToContents(2)
    window.documents_tree.verticalScrollBar().setValue(vertical)
    window.documents_tree.horizontalScrollBar().setValue(horizontal)
    window.document_counts.setText(f'{len(groups)} 个工程 · {count} 张图纸')
    window.documents_placeholder.setVisible(not groups)
    window.documents_tree.setVisible(bool(groups))
    filtered = bool(query or selected_session)
    window.documents_empty_title.setText('没有匹配的工程或图纸' if filtered else '尚未读取到工程图纸')
    window.documents_empty.setText(
        '请清除搜索或更换 EDA 实例。' if filtered else
        '已发现 EDA 窗口，正在等待确认当前图页。' if pending
        else '在嘉立创 EDA 专业版打开工程，然后点击「重新发现工程」。'
    )
    document_selected(window)


def document_selected(window) -> None:
    selected = selected_document(window)
    target = {}
    if selected:
        target = document_parameters(selected)
        lease = selected.get('lease') or {}
        node = window.documents_tree.currentItem()
        path = _path(node)
        window.selected_title.setTextFormat(Qt.TextFormat.PlainText)
        window.selected_title.setText(path if node.parent() and node.parent().parent() else node.text(0))
        window.selected_title.setToolTip(path)
        owner = str(first(lease, 'owner_name', 'owner', 'client_name', 'client_id', default='占用中'))
        remaining = duration(first(lease, 'expires_in_seconds', default=None))
        lease_text = f'{owner} · 剩余 {remaining}' if lease else '无人占用'
        window.selected_lease.setText(window.selected_lease.fontMetrics().elidedText(
            lease_text, Qt.TextElideMode.ElideMiddle, 275))
        window.selected_lease.setToolTip(lease_text)
        window.selected_detail.setText(f'EDA 实例  {target["session"]}       图纸 ID  {target["document_id"]}')
    else:
        window.selected_title.setText('选择图纸')
        window.selected_title.setToolTip('')
        window.selected_lease.setText('未选择')
        window.selected_lease.setToolTip('')
        window.selected_detail.setText('选择图纸后可切换图页、运行检查或管理占用。')
    valid = bool(selected and all(document_parameters(selected).values()) and window.loaded and not window._busy & BACKEND_ACTIONS)
    readonly = any(s.get('id') == target.get('session') and s.get('document_read_only')
                   for s in rows(window.state.get('sessions')))
    if readonly:
        window.selected_detail.setText('当前窗口只读，暂不可切换、关闭或编辑图纸。')
    lease = (selected or {}).get('lease') or {}
    mine = lease.get('client_id') == window.client['id'] and bool(lease.get('lease_id'))
    for widget, operation, available, reason in (
        (window.activate_button, 'documents.activate', valid, '请选择已连接实例中的图纸。'),
        (window.close_button, 'documents.close', valid and bool((selected or {}).get('opened') or (selected or {}).get('active')), '请选择已打开的图页。'),
        (window.claim_button, 'document.claim', valid and not lease, '图纸已被占用，或尚未选择有效图纸。'),
        (window.renew_button, 'document.renew', valid and mine, '仅可延长本工作台持有的图纸占用。'),
        (window.release_button, 'document.release', valid and mine and not lease.get('busy'), '仅可释放本工作台持有且空闲的图纸占用。'),
    ):
        if readonly and operation in ('documents.activate', 'documents.close', 'document.claim'):
            available, reason = False, '当前窗口只读，等待原生焦点恢复。'
        action_state(widget, available=available, busy=conflicts(operation, window._busy), reason=reason)
    window.review_button.setEnabled(valid and bool(document_kind(selected)) and 'job.submit' not in window._busy)
    window.review_button.setToolTip(
        '读取所选原理图或 PCB 的检查报告。' if selected and document_kind(selected) else '请选择原理图或 PCB 文档。'
    )
    active_schematic = valid and document_kind(selected) == 'sch' and bool(selected.get('active', selected.get('is_active')))
    action_state(
        window.native_check_button,
        available=active_schematic and not readonly,
        busy=conflicts('schematic.native_check', window._busy),
        reason='只读窗口暂不支持原生检查。' if readonly else '请选择 EDA 中已激活的原理图。',
    )
    report = window._native_schematic_result
    if active_schematic and report and all(report[0].get(key) == value for key, value in target.items()):
        result = report[1]
        canvas = {'ready': '已同步', 'timeout': '等待超时'}.get(result['canvas']['state'], '未确认')
        persistence = {'non_folder': '非文件夹工程', 'idle': '队列已清空', 'pending': '仍有待落盘内容'}.get(
            result['persistence']['state'], '未确认'
        )
        overlap = result['overlaps']
        coverage = (
            f'已查 {overlap["checked"]} 个 · 疑似重叠 {overlap["count"]} 对 · 未覆盖 {overlap["unchecked"]} 个'
            if 'checked' in overlap else '未检查'
        )
        window.native_check_result.setText(f'画布：{canvas}　落盘：{persistence}\n器件重叠：{coverage}')
        window.native_check_result.show()
    else:
        window.native_check_result.hide()


def document_action(window, operation: str) -> None:
    document = selected_document(window)
    if document:
        if operation in {'document.renew', 'document.release'}:
            parameters = {'lease_id': (document.get('lease') or {}).get('lease_id')}
        else:
            parameters = document_parameters(document)
        if operation == 'documents.close':
            lease = document.get('lease') or {}
            if not lease.get('lease_id') or lease.get('client_id') != window.client['id'] or lease.get('busy'):
                window._show_banner('关闭前请先点击「占用此图纸」。若图纸正被占用，请等待释放后再操作。', warning=True)
                return
            if QMessageBox.question(
                window, '确认关闭图页',
                '请先保存所需修改。确认从现在到关闭完成，所有人都暂停手动编辑此图页。\n'
                '图纸占用不能阻止在 EDA 中手动操作。确认继续关闭吗？',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
            current = selected_document(window)
            if (not current or document_parameters(current) != parameters
                    or (current.get('lease') or {}).get('lease_id') != lease['lease_id']):
                window._show_banner('当前图页或占用已变化，请重新选择。', warning=True)
                return
            parameters['exclusive_editor_control'] = True
        if operation in {'document.claim', 'document.renew'}:
            parameters['ttl_seconds'] = 120
        window.perform(operation, parameters)


def submit_review(window) -> None:
    document = selected_document(window)
    if document and document_kind(document):
        window.perform('job.submit', {'operation': 'review', 'parameters': {
            **document_parameters(document), 'kind': document_kind(document), 'include_drc': True,
        }})


def submit_native_check(window) -> None:
    document = selected_document(window)
    if document and window.native_check_button.isEnabled():
        window._native_schematic_result = None
        window.native_check_result.hide()
        window.perform('schematic.native_check', document_parameters(document))
