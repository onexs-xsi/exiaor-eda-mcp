"""A live overview of the connected editors and the drawings available for selection."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHeaderView, QHBoxLayout, QLabel, QSizePolicy,
    QVBoxLayout, QWidget,
)

from .desktop_theme import glyph as theme_glyph, ink, local_style
from .desktop_artwork import DiagramRing
from .desktop_page_connection import EditorStatus
from .desktop_widgets import (
    ACTION_NAMES, ACTIVE_STATES, CircuitMark, STATUS, button, card, document_kind,
    document_parameters, first, label, native_icon, page_container, populate_table, table,
)


class _ShortText(QLabel):
    """Keep untrusted names plain, and keep the full name available on hover."""
    def __init__(self, style):
        super().__init__()
        self.setObjectName(style)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._full = ''

    def assign(self, name):
        self._full = str(name).replace('\n', ' ')
        self.setToolTip(self._full)
        self.setAccessibleName(self._full)
        self._fit()

    def _fit(self):
        self.setText(self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, self.width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


def _icon(kind, color, size=18, background=None):
    icon = QLabel()
    icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
    theme_glyph(icon, kind, color, size)
    if background:
        icon.setFixedSize(size + 16, size + 16)
        local_style(icon, f'background: ${background}; border-radius: 10px;')
    return icon


def _heading(layout, title, action, callback):
    row = QHBoxLayout()
    row.setSpacing(8)
    row.addWidget(label(title, 'cardTitle'))
    row.addStretch()
    more = button(action, callback, name='linkAction')
    theme_glyph(more, 'arrow', 'accent')
    more.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    row.addWidget(more)
    layout.addLayout(row)


def _compact_table(headers, fixed_columns):
    grid = table(headers)
    grid.setAccessibleName('、'.join(headers))
    grid.setMinimumHeight(75)
    grid.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
    grid.setAlternatingRowColors(False)
    grid.verticalHeader().setDefaultSectionSize(39)
    header = grid.horizontalHeader()
    for column, width in fixed_columns.items():
        header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
        grid.setColumnWidth(column, width)
    return grid


def _hero(window, layout):
    hero = CircuitMark()
    hero.setObjectName('projectBanner')
    body = QHBoxLayout(hero)
    body.setContentsMargins(25, 18, 20, 18)
    copy = QVBoxLayout()
    copy.setSpacing(6)
    window.hero_kicker = label('工作空间', 'heroKicker')
    window.hero_title = _ShortText('heroTitle')
    window.hero_title.assign('正在读取本机状态')
    window.hero_text = _ShortText('heroText')
    for widget in (window.hero_kicker, window.hero_title, window.hero_text):
        copy.addWidget(widget)
    copy.addSpacing(4)
    actions = QHBoxLayout()
    actions.setSpacing(10)
    window.overview_documents = button('查看工程图纸', lambda: window.navigate(1), name='heroAction')
    window.overview_setup = button('连接设置', lambda: window.navigate(3), name='heroAlt')
    for btn, glyph, hue in ((window.overview_documents, 'folder', '#123e48'),
                            (window.overview_setup, 'link', '#f2fcff')):
        btn.setIcon(native_icon(glyph, hue))
        btn.setIconSize(QSize(17, 17))
        actions.addWidget(btn)
    actions.addStretch()
    copy.addLayout(actions)
    body.addLayout(copy, 3)
    body.addStretch(2)
    layout.addWidget(hero)


def _metrics(window, layout):
    row = QHBoxLayout()
    row.setSpacing(12)
    window.metrics, window.metric_details = {}, {}
    for key, title, glyph, hue, surface in (
        ('sessions', '可见 EDA 窗口', 'monitor', 'iconGreen', 'metricGreen'),
        ('documents', '工程图纸', 'schematic', 'iconBlue', 'metricBlue'),
        ('clients', '调用程序', 'people', 'iconPurple', 'metricPurple'),
        ('active', '进行中的操作', 'pulse', 'iconOrange', 'metricOrange'),
    ):
        frame, inside = card()
        inside.setContentsMargins(16, 12, 14, 11)
        inside.setSpacing(2)
        line = QHBoxLayout()
        line.setSpacing(4)
        numbers = QVBoxLayout()
        numbers.setSpacing(0)
        numbers.addWidget(label(title, 'metricLabel'))
        window.metrics[key] = label('—', 'metricValue')
        numbers.addWidget(window.metrics[key])
        line.addLayout(numbers, 1)
        line.addWidget(_icon(glyph, hue, 21, surface), 0, Qt.AlignmentFlag.AlignTop)
        inside.addLayout(line)
        window.metric_details[key] = _ShortText('tiny')
        window.metric_details[key].assign('等待同步')
        inside.addWidget(window.metric_details[key])
        row.addWidget(frame, 1)
    layout.addLayout(row)


def _inventory(window, right):
    frame, box = card()
    box.setContentsMargins(16, 11, 16, 12)
    box.setSpacing(5)
    box.addWidget(label('图纸分布', 'cardTitle'))
    line = QHBoxLayout()
    line.setSpacing(15)
    frame.setFixedHeight(149)
    window.inventory_card = frame
    window.inventory_ring = DiagramRing()
    line.addWidget(window.inventory_ring)
    legend = QVBoxLayout()
    legend.setSpacing(2)
    window.inventory_numbers = []
    for name, color in zip(('原理图', 'PCB', '其他'), DiagramRing.palette_colors):
        entry = QHBoxLayout()
        entry.setSpacing(9)
        marker = QLabel()
        marker.setFixedSize(9, 9)
        marker.setStyleSheet(f'background: {color}; border-radius: 4px;')
        entry.addWidget(marker)
        entry.addWidget(label(name, 'muted'))
        entry.addStretch()
        value = label('0', 'infoValue')
        window.inventory_numbers.append(value)
        entry.addWidget(value)
        legend.addLayout(entry)
    line.addLayout(legend, 1)
    box.addLayout(line)
    frame.hide()
    right.addWidget(frame)


def _activity(window, row):
    frame, box = card()
    box.setContentsMargins(16, 11, 16, 12)
    _heading(box, '最近动态', '协作与任务', lambda: window.navigate(2))
    window.activity_empty = QWidget()
    empty = QVBoxLayout(window.activity_empty)
    empty.setContentsMargins(6, 12, 6, 18)
    empty.setSpacing(9)
    empty.addStretch()
    empty.addWidget(_icon('pulse', 'icon', 30, 'metricMuted'), 0, Qt.AlignmentFlag.AlignCenter)
    empty.addWidget(label('暂无操作记录', 'emptyTitle'), 0, Qt.AlignmentFlag.AlignCenter)
    window.recent_activity = label('调用程序发起操作后，进度会显示在这里。', 'muted', True)
    window.recent_activity.setAlignment(Qt.AlignmentFlag.AlignCenter)
    empty.addWidget(window.recent_activity)
    empty.addStretch()
    box.addWidget(window.activity_empty, 1)
    window.activity_list = QWidget()
    events = QVBoxLayout(window.activity_list)
    events.setContentsMargins(0, 0, 0, 0)
    events.setSpacing(5)
    window.activity_rows = []
    for _ in range(4):
        line = QFrame()
        content = QHBoxLayout(line)
        content.setContentsMargins(0, 5, 0, 5)
        text = QVBoxLayout()
        text.setSpacing(3)
        title, meta, tag = _ShortText('activityTitle'), _ShortText('tiny'), label('', 'statusTagMuted')
        text.addWidget(title)
        text.addWidget(meta)
        content.addLayout(text, 1)
        content.addWidget(tag, 0, Qt.AlignmentFlag.AlignVCenter)
        window.activity_rows.append((line, title, meta, tag))
        events.addWidget(line)
    events.addStretch()
    box.addWidget(window.activity_list, 1)
    window.activity_list.hide()
    row.addWidget(frame, 1)


def build_overview_page(window):
    page, layout = page_container()
    _hero(window, layout)
    _metrics(window, layout)
    row = QHBoxLayout()
    row.setSpacing(12)
    left = QVBoxLayout()
    left.setSpacing(12)
    sessions, box = card()
    box.setContentsMargins(16, 11, 16, 12)
    _heading(box, '连接的 EDA 实例', '管理连接', lambda: window.navigate(3))
    window.sessions_empty = label('暂无可见窗口，请打开嘉立创 EDA 专业版和工程。', 'muted', True)
    window.sessions_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
    window.sessions_empty.setMinimumHeight(62)
    box.addWidget(window.sessions_empty, 1)
    window.sessions_table = _compact_table(['实例', '工程 / 图纸', '运行版本', '状态'], {0: 113, 2: 86, 3: 92})
    window.sessions_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    window.sessions_table.hide()
    box.addWidget(window.sessions_table, 1)
    window.overview_sessions = sessions
    left.addWidget(sessions, 2)
    drawings, box = card()
    box.setContentsMargins(16, 11, 16, 12)
    _heading(box, '图纸预览', '查看全部', lambda: window.navigate(1))
    window.overview_files = _compact_table(['图纸名称', '工程', '类型', '状态'], {2: 79, 3: 92})
    window.overview_files.setAccessibleName('工程图纸预览，选择图纸查看详情')
    window.overview_files.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
    for signal in (window.overview_files.cellClicked, window.overview_files.cellActivated):
        signal.connect(lambda index, column: _show_drawing(window, index))
    window.overview_files.hide()
    window.files_empty = label('连接 EDA 后，可在这里查看工程中的图纸。', 'muted', True)
    window.files_empty.setMinimumHeight(68)
    window.files_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
    box.addWidget(window.files_empty, 1)
    box.addWidget(window.overview_files, 1)
    left.addWidget(drawings, 3)
    row.addLayout(left, 7)
    right = QVBoxLayout()
    right.setSpacing(12)
    _inventory(window, right)
    _activity(window, right)
    row.addLayout(right, 4)
    layout.addLayout(row, 1)
    return page


def _show_drawing(window, row):
    """Navigate to a precise tree item, without activating anything in the EDA host."""
    cell = window.overview_files.item(row, 0)
    if cell is None:
        return
    target = document_parameters(cell.data(Qt.ItemDataRole.UserRole))
    window.navigate(1)
    window.document_search.clear()
    window.session_filter.setCurrentIndex(0)
    tree = window.documents_tree
    for i in range(tree.topLevelItemCount()):
        group = tree.topLevelItem(i)
        for n in range(group.childCount()):
            child = group.child(n)
            data = child.data(0, Qt.ItemDataRole.UserRole)
            if data and document_parameters(data) == target:
                group.setExpanded(True)
                tree.setCurrentItem(child)
                tree.scrollToItem(child)
                return
    window._show_banner('图纸列表已变化，请重新选择。')


def _render_activity(window, operations):
    window.activity_empty.setVisible(not operations)
    window.activity_list.setVisible(bool(operations))
    for i, (line, title, meta, tag) in enumerate(window.activity_rows):
        line.setVisible(i < len(operations))
        if i >= len(operations):
            continue
        op = operations[-i-1]
        state = str(first(op, 'status', 'state'))
        name = str(first(op, 'operation', 'name'))
        title.assign(ACTION_NAMES.get(name, name))
        title.setToolTip(name)
        who = first(op, 'client_name', 'client_id', default='本机程序')
        when = window._activity_time(first(op, 'started_at', 'created_at', 'timestamp', default=None))
        meta.assign(f'{who}  ·  {when}' if when != '—' else who)
        tag.setText(STATUS.get(state, '其他'))
        tag.setToolTip(state)
        style = ('statusTagError' if state == 'failed' else 'statusTagWarn' if state in ACTIVE_STATES
                 else 'statusTagOk' if state in ('finished', 'completed', 'succeeded') else 'statusTagMuted')
        if tag.objectName() != style:
            tag.setObjectName(style)
            tag.style().unpolish(tag)
            tag.style().polish(tag)


def render_overview(window, *, stopped: bool, sessions: list[dict], online: list[dict], clients: list[dict], operations: list[dict]) -> None:
    docs = window._documents
    active = sum(str(first(item, 'status', 'state', default='')) in ACTIVE_STATES for item in operations)
    queued = sum(first(op, 'status', 'state') in ('waiting', 'queued') for op in operations)
    info = EditorStatus(window.state)
    counts = {'sessions': info.visible, 'documents': len(docs), 'clients': len(clients), 'active': active}
    schematics = sum(document_kind(d) == 'sch' for d in docs)
    pcbs = sum(document_kind(d) == 'pcb' for d in docs)
    alerts = sum(bool(s.get('update_error')) for s in online)
    kinds = (schematics, pcbs, len(docs) - schematics - pcbs)
    window.inventory_ring.set_counts(kinds)
    for widget, count in zip(window.inventory_numbers, kinds):
        widget.setText(f'{count} 张' if count else '0')
    window.inventory_card.setVisible(bool(docs) and window.height() >= 840)
    window.overview_sessions.setMaximumHeight(149 if len(sessions) <= 1 else 236)
    projects = {document_parameters(d)['project_id'] for d in docs} - {''}
    running = {o.get('client_id') for o in operations if o.get('client_id') and first(o, 'status', 'state') in ACTIVE_STATES}
    detail = {'sessions': f'{alerts} 个更新异常' if alerts else f'共发现 {len(sessions)} 个实例',
              'documents': f'来自 {len(projects)} 个工程' if projects else '暂无工程图纸',
              'clients': f'{len(running)} 个有进行中操作' if running else '暂无进行中的调用',
              'active': f'{queued} 项等待执行' if active else '当前无排队任务'}
    if info.limited:
        detail['sessions'] = f'{info.readonly} 个只读 · {info.pending} 个待确认'
    for key, count in counts.items():
        window.metrics[key].setText(str(count))
        window.metric_details[key].assign(detail[key])
    if stopped:
        kicker, title, text = '本机服务', '后台已停止', '打开连接设置，启动后台以恢复服务。'
    elif online:
        current = next((s for s in online if s.get('project_name')), online[0])
        title = current.get('project_name') or 'EDA 已连接'
        kicker = '当前工程' if len(online) == 1 else f'多实例工作区   /   {len(online)} 个在线'
        text = current.get('document_name') or '选择工程与图纸，查看文档详情。'
        if current.get('document_read_only'):
            text += ' · 仅当前页只读' if current.get('active_page_only') else ' · 只读'
    elif info.pending:
        kicker, title, text = '官方 CLI 已连接', '已发现 EDA 窗口', '当前图页待确认，后台将自动复查。'
    else:
        kicker, title, text = '本机服务已就绪', '连接嘉立创 EDA', '打开工程和图页，在连接设置中检查官方 CLI 状态。'
    window.hero_kicker.setText(kicker)
    window.hero_title.assign(title)
    window.hero_text.assign(text)
    window.overview_documents.setVisible(bool(online or docs))
    window.overview_setup.setText('连接设置' if online else '打开连接设置')
    role = 'heroAlt' if online else 'heroAction'
    if window.overview_setup.objectName() != role:
        window.overview_setup.setObjectName(role)
        window.overview_setup.setIcon(native_icon('link', '#f2fcff' if online else '#123e48'))
        window.overview_setup.style().unpolish(window.overview_setup)
        window.overview_setup.style().polish(window.overview_setup)
    window.sessions_empty.setText(f'已发现 {info.pending} 个窗口，暂时无法确认当前图页。' if info.pending
                                  else '暂无可见窗口，请打开嘉立创 EDA 专业版和工程。')
    window.sessions_empty.setVisible(not sessions)
    window.sessions_table.setVisible(bool(sessions))
    populate_table(window.sessions_table, [[
        first(item, 'name', 'label', 'id', 'session'),
        ' / '.join(str(value) for value in [item.get('project_name'), item.get('document_name')] if value) or '尚未读取图纸',
        first(item, 'eda_version', default='—'),
        '已断开' if not item.get('connected', True) else '只读' if item.get('document_read_only') else '已连接',
    ] for item in sessions])
    for i in range(len(sessions)):
        state = window.sessions_table.item(i, 3)
        ink(state, 'accent' if state.text() == '已连接' else 'error' if state.text() == '更新失败' else 'warning')

    preview = sorted(docs, key=lambda d: not d.get('active'))[:8]
    window.files_empty.setText('尚未读取到图纸，请在工程与图纸中重新发现工程。' if online
                               else '当前图页尚未确认，暂时无法预览。' if info.pending
                               else '连接 EDA 后，可在这里查看工程中的图纸。')
    window.files_empty.setVisible(not preview)
    window.overview_files.setVisible(bool(preview))
    populate_table(window.overview_files, [[
        first(d, 'name', 'title', 'document_name'), first(d, 'project_name', 'project'),
        {'sch': '原理图', 'pcb': 'PCB'}.get(document_kind(d), '其他'),
        '当前激活' if d.get('active') else '已打开' if d.get('open') else '可查看',
    ] for d in preview], preview)
    for i, doc in enumerate(preview):
        window.overview_files.item(i, 0).setIcon(native_icon('chip' if document_kind(doc) == 'pcb' else 'schematic', '#488bab'))
        if doc.get('active'):
            ink(window.overview_files.item(i, 3), 'accent')
    _render_activity(window, operations)
