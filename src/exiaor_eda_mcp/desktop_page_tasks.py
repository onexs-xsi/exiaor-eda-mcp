"""Collaboration, tasks, job detail viewer and host-block recovery page."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QHeaderView, QMessageBox, QSizePolicy, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from .desktop_theme import ink
from . import PRODUCT
from .desktop_interaction import BACKEND_ACTIONS, RECOVERY_ACTIONS, conflicts
from .desktop_widgets import (
    ACTION_NAMES, ACTIVE_STATES, HOST_ACTIONS, HOST_STAGES, STATUS, button, card, first, label,
    page_container, populate_table, rows, safe_text, table,
)


_TASK_LABELS = {
    'pcb.placement_plan': 'PCB 布局规划', 'pcb.placement_optimize': 'PCB 布局优化',
    'pcb.routing_apply': '应用 PCB 布线', 'pcb.placement_apply': '应用 PCB 布局',
    'pcb.drc': 'PCB 规则检查', 'pcb.visual_review': 'PCB 视觉检查',
    'circuit.plan': '电路规划', 'circuit.apply': '应用电路方案', 'circuit.refine': '电路优化',
    'circuit.finalize': '整理电路', 'visual.review': '视觉检查', 'design.review': '设计检查',
    'schematic.native_check': '原理图原生检查', 'component.search': '搜索器件', 'component.place': '放置器件',
}
_STAGES = {
    'native_netlist': '读取原生网表', 'capture_project_pages': '读取工程图页',
    'parts': '处理器件', 'wires': '处理连线', 'network_ports': '处理网络端口',
    'pin_annotations': '标注引脚', 'workflow': '执行工作流', 'wire_names': '整理导线名称',
    'independent_rules': '检查设计规则', 'persist_report': '保存报告', 'refine': '调整布局',
    'library_metadata': '读取器件信息', 'board-lab:routing': '实验布线', 'board-lab:native-write': '写入图纸',
}


def _operation_title(name):
    return ACTION_NAMES.get(name, _TASK_LABELS.get(name, name))


def _progress_text(progress):
    stage = str(first(progress, 'stage', 'phase', default=''))
    parts = [_STAGES.get(stage, HOST_STAGES.get(stage, stage))] if stage else []
    for key, title in (('steps', '步骤'), ('components', '器件'), ('pages', '图页')):
        done, total = progress.get('completed_' + key), progress.get('total_' + key)
        if isinstance(done, int) and isinstance(total, int) and total > 0:
            parts.append(f'{title} {done}/{total}')
    if isinstance(percent := progress.get('percent'), (float, int)):
        parts.append(f'{percent:g}%')
    message = first(progress, 'message', 'summary', 'detail', 'title', default=None)
    if message and isinstance(message, str) and message not in parts:
        parts.append(message)
    if not parts:
        return safe_text(progress) if progress else '—'
    return ' · '.join(parts)


def _task_table(headers, status_column):
    result = table(headers)
    result.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
    result.setMinimumHeight(114)
    result.verticalHeader().setDefaultSectionSize(36)
    header = result.horizontalHeader()
    header.setSectionResizeMode(status_column, QHeaderView.ResizeMode.Interactive)
    result.setColumnWidth(status_column, 110)
    return result


def _fill_tasks(widget, values, column, metadata=None, *, show_operations=False):
    # Keep the shared table's selection and scroll restoration on refresh.
    previous = widget.item(0, 0)
    summaries = {}
    for row, cells in enumerate(values):
        if isinstance(cells[-1], dict):
            summaries[row] = _progress_text(cells[-1])
        cells[-1] = safe_text(cells[-1])
    populate_table(widget, values, metadata)
    if previous is widget.item(0, 0):
        return
    colors = {
        '执行中': 'accent', '活跃': 'accent', '已连接': 'accent', '已完成': 'accent',
        '排队中': 'warning', '等待中': 'warning', '等待占用释放': 'warning',
        '失败': 'error', '已中断': 'error', '离线': 'muted', '空闲': 'muted',
    }
    for row, cells in enumerate(values):
        # Display short captions while preserving the complete, filtered tooltips.
        if show_operations:
            widget.item(row, 0).setText(_operation_title(str(cells[0])))
        if row in summaries:
            widget.item(row, len(cells) - 1).setText(summaries[row])
        if color := colors.get(cells[column]):
            ink(widget.item(row, column), color)


def _section(title):
    frame, layout = card()
    layout.setContentsMargins(16, 10, 16, 10)
    layout.setSpacing(7)
    head = QHBoxLayout()
    head.addWidget(label(title, 'cardTitle'))
    layout.addLayout(head)
    return frame, layout, head


def _empty(text):
    empty = label(text, 'muted', True)
    empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
    empty.setMinimumHeight(52)
    return empty


def build_tasks_page(window):
    page, layout = page_container()
    window.blocks_card, blocks = card('工程需要核对', '有写入尚未确认完成。核对 EDA 图纸后，再恢复协作。')
    window.blocks_table = table(['工程', '图纸', '未确认操作', '状态', '发生时间'])
    window.blocks_table.setMinimumHeight(110)
    window.blocks_table.setMaximumHeight(225)
    window.blocks_table.itemSelectionChanged.connect(window._block_selected)
    blocks.addWidget(window.blocks_table)
    window.block_details = label('选择一项查看写入详情。', 'muted', True)
    window.block_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    blocks.addWidget(window.block_details)
    window.resolve_button = button('已核对图纸，解除阻塞', window._resolve_block, name='danger')
    window.resolve_button.setEnabled(False)
    blocks.addWidget(window.resolve_button, 0, Qt.AlignmentFlag.AlignRight)
    window.blocks_card.hide()
    layout.addWidget(window.blocks_card)

    clients_card, inside, clients_head = _section('协作者与调用程序')
    window.clients_summary = label('尚无调用者记录', 'muted')
    clients_head.addStretch()
    clients_head.addWidget(window.clients_summary)
    window.clients_empty = _empty('连接 MCP 客户端后，可在这里核对调用者及其最近活动。')
    inside.addWidget(window.clients_empty, 1)
    window.clients_table = _task_table(['调用者', 'ID', '状态', '最近活动'], 2)
    window.clients_table.hide()
    inside.addWidget(window.clients_table, 1)
    layout.addWidget(clients_card, 3)

    operations_card, operations, operations_head = _section('操作队列')
    window.operations_summary = label('', 'muted')
    operations_head.addStretch()
    operations_head.addWidget(window.operations_summary)
    window.operations_empty = _empty('暂无操作。发起图纸操作后，可查看执行状态和失败原因。')
    operations.addWidget(window.operations_empty, 1)
    window.operations_table = _task_table(['操作', '调用者', '目标图纸', '状态', '详情'], 3)
    window.operations_table.hide()
    operations.addWidget(window.operations_table, 1)
    layout.addWidget(operations_card, 4)

    jobs_card, jobs, jobs_head = _section('后台工程任务')
    window.jobs_summary = label('', 'muted')
    jobs_head.addWidget(window.jobs_summary)
    jobs_head.addStretch()
    window.job_details_button = button('查看任务详情', window._job_details)
    window.job_details_button.setEnabled(False)
    jobs_head.addWidget(window.job_details_button)
    window.cancel_button = button('取消选中任务', window._cancel_job, name='danger')
    window.cancel_button.setEnabled(False)
    jobs_head.addWidget(window.cancel_button)
    window.jobs_empty = _empty('暂无后台任务。在「工程与图纸」中读取检查报告后，可在这里查看结果。')
    jobs.addWidget(window.jobs_empty, 1)
    window.jobs_table = _task_table(['任务 / 操作', '目标图纸', '状态', '进度 / 结果'], 2)
    window.jobs_table.itemSelectionChanged.connect(window._job_selected)
    window.jobs_table.hide()
    jobs.addWidget(window.jobs_table, 1)
    layout.addWidget(jobs_card, 4)
    return page


def activity_time(value) -> str:
    try:
        return datetime.fromtimestamp(float(value)).strftime('%H:%M:%S')
    except (ValueError, TypeError, OverflowError, OSError):
        return str(value) if value else '—'


def block_time(value) -> str:
    try:
        return datetime.fromtimestamp(float(value)).strftime('%Y-%m-%d %H:%M:%S')
    except (ValueError, TypeError, OverflowError, OSError):
        return '时间未知'


def block_target(window, block: dict) -> tuple[str, str]:
    project_id, document_id = block.get('project_id'), block.get('document_id')
    project = next((item for item in rows(window.state.get('projects')) if item.get('id') == project_id), {})
    document = next((item for item in window._documents
                     if item.get('project_id') == project_id and item.get('id') == document_id), {})
    return (
        str(first(project, 'name', default=first(document, 'project_name', default=project_id or '未知工程'))),
        str(first(document, 'name', default=document_id or '未知图纸')),
    )


def block_action(block: dict) -> str:
    path = str(block.get('path') or block.get('action') or '未知写入操作')
    return HOST_ACTIONS.get(path, path)


def render_collaboration(window, clients: list[dict], operations: list[dict], jobs: list[dict]) -> None:
    window.clients_summary.setText(f'{len(clients)} 个调用者已登记' if clients else '暂无调用者')
    window.clients_empty.setVisible(not clients)
    window.clients_table.setVisible(bool(clients))
    _fill_tasks(window.clients_table, [[
        first(item, 'name', 'client_name', 'label', default='未命名调用者'),
        first(item, 'id', 'client_id'),
        STATUS.get(str(first(item, 'status', 'state', default='')), str(first(item, 'last_operation', default='已登记'))),
        activity_time(first(item, 'last_seen', 'last_activity', default=None)),
    ] for item in clients], 2)

    window.operations_summary.setText(f'最近 {min(100, len(operations))} 条操作' if operations else '')
    window.operations_empty.setVisible(not operations)
    window.operations_table.setVisible(bool(operations))
    _fill_tasks(window.operations_table, [[
        first(item, 'operation', 'name'),
        first(item, 'client_name', 'client_id', 'owner'),
        first(item, 'document_name', 'document_id', 'document_uuid'),
        STATUS.get(str(first(item, 'status', 'state')), str(first(item, 'status', 'state'))),
        first(item, 'error', 'message', 'detail', 'progress', default='—'),
    ] for item in operations[-100:][::-1]], 3, show_operations=True)

    window.jobs_empty.setVisible(not jobs)
    window.jobs_table.setVisible(bool(jobs))
    shown_jobs = jobs[-100:][::-1]
    window.jobs_summary.setText(f'最近 {len(shown_jobs)} 项' if jobs else '')
    _fill_tasks(window.jobs_table, [[
        first(item, 'operation', 'name', 'id'),
        first(item, 'document_name', 'document_id'),
        STATUS.get(str(first(item, 'status', 'state')), str(first(item, 'status', 'state'))),
        first(item, 'error', 'summary', 'progress', 'message', default='—'),
    ] for item in shown_jobs], 2, shown_jobs, show_operations=True)
    job_selected(window)

    blocks = rows(window.state.get('blocks'))
    window.blocks_card.setVisible(bool(blocks))
    populate_table(window.blocks_table, [[
        *block_target(window, item),
        block_action(item),
        '原连接仍在线' if item.get('connected') else '待人工核对',
        block_time(item.get('time')),
    ] for item in blocks], [{**item, 'id': first(item, 'request_id')} for item in blocks])
    for index, block in enumerate(blocks):
        window.blocks_table.item(index, 0).setToolTip(
            f'工程：{first(block, "project_id")}\n操作编号：{first(block, "request_id")}'
        )
    if blocks and window.blocks_table.currentRow() < 0:
        window.blocks_table.selectRow(0)
    block_selected(window)


def job_selected(window) -> None:
    selected = window.jobs_table.item(window.jobs_table.currentRow(), 0)
    job = selected.data(Qt.ItemDataRole.UserRole) if selected else None
    owned = bool(job and (not job.get('client_id') or job['client_id'] == window.client['id']))
    window.cancel_button.setToolTip('请求在安全操作边界生效。' if owned or not job else '此任务需由提交它的调用程序取消。')
    window.cancel_button.setEnabled(bool(
        window.loaded and job and owned and first(job, 'state', 'status') in ACTIVE_STATES and not conflicts('job.cancel', window._busy)
    ))
    window.job_details_button.setEnabled(bool(window.loaded and job and 'job.status' not in window._busy))


def cancel_job(window) -> None:
    selected = window.jobs_table.item(window.jobs_table.currentRow(), 0)
    job = selected.data(Qt.ItemDataRole.UserRole) if selected else None
    if job:
        window.perform('job.cancel', {'job_id': str(first(job, 'id', 'job_id', default=''))})


def job_details(window) -> None:
    selected = window.jobs_table.item(window.jobs_table.currentRow(), 0)
    job = selected.data(Qt.ItemDataRole.UserRole) if selected else None
    if job:
        window.perform('job.status', {'job_id': str(first(job, 'id', 'job_id', default=''))})


def show_job_result(window, result: dict) -> None:
    dialog = QDialog(window)
    dialog.setWindowTitle(f'任务详情 · {PRODUCT}')
    dialog.resize(900, 670)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    inside = QVBoxLayout(dialog)
    inside.setContentsMargins(24, 22, 24, 22)
    inside.setSpacing(14)
    operation = str(first(result, 'operation', default='工程任务'))
    title = label(_operation_title(operation), 'pageTitle')
    title.setToolTip(operation)
    inside.addWidget(title)
    status = str(first(result, 'state', 'status'))
    inside.addWidget(label(f'任务状态：{STATUS.get(status, status)}    任务 ID：{first(result, "id", "job_id")}', 'muted', True))
    if result.get('error'):
        inside.addWidget(label(str(result['error']), 'error', True))
    report = result.get('result') or result.get('progress') or {}
    if result.get('steps'):
        report = {'progress': result.get('progress', {}), 'steps': result['steps'], 'result': result.get('result', {})}
    tree = QTreeWidget()
    tree.setHeaderLabels(['检查项', '结果与详情'])
    tree.setColumnWidth(0, 270)
    tree.setAlternatingRowColors(True)
    tree.setWordWrap(True)
    translated = {
        'state': '报告状态', 'summary': '摘要', 'warnings': '警告', 'errors': '错误',
        'findings': '检查发现', 'drc': 'EDA 检查结果', 'message': '说明', 'title': '检查项',
        'severity': '严重程度', 'scope': '检查范围', 'snapshot_id': '图纸快照',
        'artifact_id': '报告编号', 'issues': '问题', 'counts': '数量', 'parts': '器件',
        'nets': '网络', 'stage': '当前阶段', 'status': '状态', 'details': '详情',
        'result': '检查结果', 'document_id': '图纸 ID', 'project_id': '工程 ID',
        'progress': '当前进度', 'steps': '工作流步骤', 'completed_steps': '已完成步骤',
        'total_steps': '总步骤', 'completed_components': '已完成器件', 'total_components': '总器件',
        'result_artifact_id': '步骤结果编号', 'result_state': '步骤验收状态',
        'native_netlist': '原生网表调用', 'native_receipt': '宿主回执', 'source_effects': '调用期间源变化',
        'changed_pages': '有变化的图页', 'designator_changes': '位号变化',
        'before_fingerprint': '调用前指纹', 'after_fingerprint': '调用后指纹',
        'part_count': '器件数', 'bom_count': '纳入 BOM 数', 'pcb_count': '转 PCB 数',
    }
    node_count = 0

    def append(parent, key, value, depth=0):
        nonlocal node_count
        if node_count >= 1500 or depth > 10:
            return
        node_count += 1
        container = isinstance(value, (dict, list))
        text = f'{len(value)} 项' if container else safe_text(value)
        item = QTreeWidgetItem([translated.get(str(key), str(key)), text])
        item.setToolTip(1, text)
        parent.addChild(item) if isinstance(parent, QTreeWidgetItem) else parent.addTopLevelItem(item)
        item.setExpanded(depth < 1)
        if isinstance(value, dict):
            for subkey, subvalue in value.items():
                if not any(word in str(subkey).lower() for word in ('token', 'password', 'secret')):
                    append(item, subkey, subvalue, depth + 1)
        elif isinstance(value, list):
            for index, subvalue in enumerate(value[:100]):
                append(item, f'第 {index + 1} 项', subvalue, depth + 1)
            if len(value) > 100:
                item.addChild(QTreeWidgetItem(['更多条目', f'另有 {len(value) - 100} 项，保存在完整任务结果中']))

    if isinstance(report, dict):
        for key, value in report.items():
            if not any(word in str(key).lower() for word in ('token', 'password', 'secret')):
                append(tree, key, value)
    else:
        append(tree, 'result', report)
    if tree.topLevelItemCount() == 0:
        tree.addTopLevelItem(QTreeWidgetItem(['暂无结果', '任务完成后可重新打开查看。']))
    inside.addWidget(tree, 1)
    close_row = QHBoxLayout()
    close_row.addStretch()
    close_row.addWidget(button('关闭', dialog.close, True))
    inside.addLayout(close_row)
    window._result_dialogs.append(dialog)
    dialog.destroyed.connect(lambda: window._result_dialogs.remove(dialog) if dialog in window._result_dialogs else None)
    dialog.show()


def block_selected(window) -> None:
    selected = window.blocks_table.item(window.blocks_table.currentRow(), 0)
    block = selected.data(Qt.ItemDataRole.UserRole) if selected else None
    automatic = bool(block and block.get('automatic_check_recovery'))
    navigation = bool(block and block.get('navigation_recovery'))
    if block:
        project, document = block_target(window, block)
        owner = block.get('owner') or {}
        owner_name = owner.get('name') if isinstance(owner, dict) else str(owner)
        window.block_details.setText(
            f'目标：{project} / {document}\n'
            f'操作：{block_action(block)}（{block.get("path") or block.get("action") or "未知接口"}）\n'
            f'阶段：{HOST_STAGES.get(block.get("stage"), block.get("stage") or "未知")}  ·  '
            f'发生时间：{block_time(block.get("time"))}\n'
            f'调用者：{owner_name or "未知"}  ·  请求 ID：{block.get("request_id") or "未知"}\n'
            f'{block.get("reason") or "写入结果未确认，请先核对图纸。"}\n'
            + ('后台将自动核对原生空闲状态及两次图纸、网表读回；无需人工确认。' if automatic
               else '请在原窗口选中目标图纸，然后核对。后台将读取当前标签页和两次图纸内容。' if navigation
               else '原 EDA 连接仍在线，请等待操作结束。' if block.get('connected')
               else '原 EDA 连接已断开。核对图纸后可解除此项阻塞；解除不会撤回已发生的写入。')
        )
    else:
        window.block_details.setText('选择一项查看写入详情。')
    window.resolve_button.setText(
        '自动核对并恢复检查' if automatic else '核对活动图纸并恢复' if navigation else '已核对图纸，解除阻塞'
    )
    window.resolve_button.setEnabled(bool(
        window.loaded and block and block.get('request_id')
        and (automatic or navigation or not block.get('connected'))
        and not block.get('recovery_running')
        and not (RECOVERY_ACTIONS | BACKEND_ACTIONS) & window._busy
    ))
    window.resolve_button.setToolTip(
        '核对当前图纸内容后恢复此项操作。' if navigation
        else '自动核对，不会重放原请求；条件未满足时保留阻塞。' if automatic
        else '原 EDA 连接仍在线，暂不可解除。' if block and block.get('connected')
        else '先核对图纸，再解除选中的这一项阻塞。'
    )


def resolve_block(window) -> None:
    selected = window.blocks_table.item(window.blocks_table.currentRow(), 0)
    block = selected.data(Qt.ItemDataRole.UserRole) if selected else None
    if not block or not block.get('request_id'):
        return
    if block.get('navigation_recovery'):
        window.perform('coordination.reconcile_navigation', {'request_id': block['request_id']})
        return
    if block.get('automatic_check_recovery'):
        window.perform('coordination.reconcile_check', {'request_id': block['request_id']})
        return
    if block.get('connected'):
        return
    confirmation = QMessageBox(window)
    confirmation.setWindowTitle('确认恢复工程协作')
    confirmation.setIcon(QMessageBox.Icon.Warning)
    project, document = block_target(window, block)
    confirmation.setText(f'已核对 {project} / {document} 的图纸和写入结果？')
    confirmation.setInformativeText(
        f'待确认操作：{block_action(block)}\n请求 ID：{block["request_id"]}\n'
        '解除阻塞不会撤回已发生的写入。仅解除这一项；其他待核对操作仍保持阻塞。'
    )
    confirm = confirmation.addButton('已核对，解除阻塞', QMessageBox.ButtonRole.AcceptRole)
    confirmation.addButton('返回核对', QMessageBox.ButtonRole.RejectRole)
    confirmation.exec()
    if confirmation.clickedButton() == confirm:
        window.perform('coordination.resolve', {'request_id': block['request_id'], 'acknowledge': True})
