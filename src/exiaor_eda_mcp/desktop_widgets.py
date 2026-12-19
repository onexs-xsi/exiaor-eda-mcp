"""Shared Qt widget primitives, formatting helpers, icons and background request worker."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from functools import lru_cache
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, QPoint, QRunnable, QSize, Qt, Signal, Slot
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHeaderView, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .config import Settings
from .desktop_artwork import CircuitMark
from .desktop_interaction import STATE_READS

STATUS = {
    'queued': '排队中', 'running': '执行中', 'waiting': '等待中',
    'finished': '已结束', 'completed': '已完成', 'succeeded': '已完成',
    'failed': '失败', 'cancelled': '已取消', 'cancelling': '正在取消',
    'interrupted': '已中断', 'connected': '已连接', 'disconnected': '未连接',
    'active': '活跃', 'idle': '空闲', 'offline': '离线', 'blocked': '等待占用释放',
}
ACTION_NAMES = {
    'pcb.routing_plan': 'PCB 布线规划', 'pcb.placement': 'PCB 布局', 'schematic.review': '原理图检查',
    'circuit.verify': '电路验证', 'review': '图纸检查',
    'desktop.update': '更新工作台', 'desktop.check_update': '检查本机新版本',
    'backend.connect': '连接本机服务',
    'documents.list': '刷新工程与图纸', 'documents.activate': '激活图纸', 'documents.close': '关闭图页',
    'status': '重新检测窗口',
    'document.claim': '占用图纸', 'document.release': '释放图纸',
    'document.renew': '延长图纸占用', 'job.cancel': '请求取消任务',
    'job.submit': '提交图纸检查', 'job.status': '读取任务详情',
    'coordination.resolve': '解除工程阻塞',
    'coordination.reconcile_check': '自动核对并恢复检查',
    'coordination.reconcile_navigation': '核对活动图纸',
    'backend.stop': '停止后台', 'backend.start': '启动后台',
    'backend.restart': '重启后台', 'backend.switch': '切换后台版本',
    'features.set': '切换实验性功能',
}
ACTIVE_STATES = {'queued', 'running', 'waiting', 'cancelling', 'blocked'}
HOST_ACTIONS = {
    'sch_PrimitiveComponent.create': '放置原理图元件',
    'documents.activate': '切换活动图纸',
    'documents.close': '关闭图纸',
}
HOST_STAGES = {'calling_api': '正在调用 EDA 接口', 'cli_invoke': '等待官方 CLI 响应', 'waiting_for_extension': '等待 EDA 响应'}


@lru_cache(maxsize=128)
def native_icon(kind: str, color: str = '#b8ccdd') -> QIcon:
    """Draw toolbar icons instead of relying on optional symbol fonts."""
    image = QPixmap(72, 72)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.scale(3, 3)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color), 1.7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    if kind == 'moon':
        from PySide6.QtGui import QPainterPath
        moon = QPainterPath()
        moon.moveTo(20.8, 14.4)
        moon.cubicTo(13.2, 17.1, 6.9, 10.8, 9.6, 3.2)
        moon.cubicTo(5.6, 4.3, 3, 7.8, 3, 12)
        moon.cubicTo(3, 17, 7, 21, 12, 21)
        moon.cubicTo(16.2, 21, 19.7, 18.4, 20.8, 14.4)
        painter.drawPath(moon)
    elif kind == 'sun':
        painter.drawEllipse(7, 7, 10, 10)
        for _ in range(8):
            painter.drawLine(12, 2, 12, 4)
            painter.translate(12, 12)
            painter.rotate(45)
            painter.translate(-12, -12)
    elif kind == 'monitor':
        painter.drawRoundedRect(2, 4, 20, 13, 2, 2)
        painter.drawLine(12, 17, 12, 21)
        painter.drawLine(8, 21, 16, 21)
    elif kind == 'people':
        painter.drawEllipse(5, 4, 7, 7)
        painter.drawArc(2, 14, 13, 11, 0, 180 * 16)
        painter.drawArc(12, 4, 7, 7, -70 * 16, 140 * 16)
        painter.drawArc(11, 14, 11, 11, 0, 75 * 16)
    elif kind == 'pulse':
        for a, b in zip([(2, 13), (6, 13), (10, 4), (14, 20), (18, 10)], [(6, 13), (10, 4), (14, 20), (18, 10), (22, 10)]):
            painter.drawLine(*a, *b)
    elif kind == 'arrow':
        painter.drawLine(4, 12, 20, 12)
        painter.drawLine(14, 6, 20, 12)
        painter.drawLine(14, 18, 20, 12)
    elif kind == 'layers':
        painter.drawPolyline([QPoint(x, y) for x, y in [(2, 8), (12, 3), (22, 8), (12, 13), (2, 8)]])
        for y in (12, 16):
            painter.drawLine(2, y, 12, y + 5)
            painter.drawLine(12, y + 5, 22, y)
    elif kind in ('plus', 'minus'):
        painter.drawLine(5, 12, 19, 12)
        if kind == 'plus':
            painter.drawLine(12, 5, 12, 19)
    elif kind == 'pointer':
        painter.drawPolyline([QPoint(x, y) for x, y in [(5, 3), (20, 13), (13, 14), (9, 21), (5, 3)]])
    elif kind == 'measure':
        painter.translate(12, 12)
        painter.rotate(-45)
        painter.drawRoundedRect(-10, -4, 20, 8, 1, 1)
        for x in range(-6, 7, 4):
            painter.drawLine(x, -4, x, -1)
    elif kind == 'fit':
        painter.drawRoundedRect(3, 5, 18, 14, 2, 2)
        painter.drawRect(8, 9, 8, 6)
    elif kind == 'focus':
        for _ in range(4):
            painter.drawLine(4, 9, 4, 4)
            painter.drawLine(4, 4, 9, 4)
            painter.translate(12, 12)
            painter.rotate(90)
            painter.translate(-12, -12)
    elif kind == 'folder':
        painter.drawRoundedRect(3, 7, 18, 13, 2, 2)
        painter.drawLine(3, 9, 3, 5)
        painter.drawLine(3, 5, 9, 5)
        painter.drawLine(9, 5, 11, 7)
    elif kind == 'home':
        painter.drawLine(3, 11, 12, 4)
        painter.drawLine(12, 4, 21, 11)
        painter.drawLine(6, 9, 6, 20)
        painter.drawLine(6, 20, 18, 20)
        painter.drawLine(18, 20, 18, 9)
        painter.drawRect(10, 14, 4, 6)
    elif kind == 'grid':
        for x in (4, 14):
            for y in (4, 14):
                painter.drawRoundedRect(x, y, 6, 6, 1, 1)
    elif kind == 'schematic':
        painter.drawRoundedRect(4, 3, 16, 18, 2, 2)
        painter.drawLine(8, 8, 12, 8)
        painter.drawLine(12, 8, 12, 12)
        painter.drawLine(12, 12, 16, 12)
        painter.drawLine(8, 16, 15, 16)
        painter.drawEllipse(7, 7, 2, 2)
        painter.drawEllipse(15, 11, 2, 2)
    elif kind == 'collaboration':
        painter.drawLine(4, 7, 19, 7)
        painter.drawLine(19, 7, 15, 3)
        painter.drawLine(19, 7, 15, 11)
        painter.drawLine(20, 17, 5, 17)
        painter.drawLine(5, 17, 9, 13)
        painter.drawLine(5, 17, 9, 21)
    elif kind == 'link':
        painter.drawRoundedRect(3, 8, 10, 8, 4, 4)
        painter.drawRoundedRect(11, 8, 10, 8, 4, 4)
    elif kind == 'sliders':
        for y, knob in ((6, 9), (12, 15), (18, 11)):
            painter.drawLine(4, y, 20, y)
            painter.drawEllipse(knob - 2, y - 2, 4, 4)
    elif kind == 'check':
        painter.setPen(QPen(QColor(color), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(5, 12, 10, 17)
        painter.drawLine(10, 17, 19, 7)
    elif kind == 'alert':
        painter.setPen(QPen(QColor(color), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(12, 5, 12, 14)
        painter.drawPoint(12, 19)
    elif kind == 'chevron_down':
        painter.setPen(QPen(QColor(color), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(6, 9, 12, 15)
        painter.drawLine(12, 15, 18, 9)
    elif kind == 'chevron_up':
        painter.setPen(QPen(QColor(color), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(6, 15, 12, 9)
        painter.drawLine(12, 9, 18, 15)
    elif kind == 'route':
        painter.drawEllipse(3, 15, 4, 4)
        painter.drawEllipse(17, 5, 4, 4)
        painter.drawEllipse(17, 15, 4, 4)
        painter.drawLine(7, 17, 10, 17)
        painter.drawLine(10, 17, 14, 7)
        painter.drawLine(14, 7, 17, 7)
        painter.drawLine(12, 12, 14, 17)
        painter.drawLine(14, 17, 17, 17)
    elif kind == 'sidebar_collapse':
        painter.drawRoundedRect(3, 4, 18, 16, 2, 2)
        painter.drawLine(9, 4, 9, 20)
        painter.drawLine(16, 9, 13, 12)
        painter.drawLine(13, 12, 16, 15)
    elif kind == 'sidebar_expand':
        painter.drawRoundedRect(3, 4, 18, 16, 2, 2)
        painter.drawLine(9, 4, 9, 20)
        painter.drawLine(13, 9, 16, 12)
        painter.drawLine(16, 12, 13, 15)
    elif kind == 'settings':
        painter.drawEllipse(6, 6, 12, 12)
        painter.drawEllipse(10, 10, 4, 4)
        for x1, y1, x2, y2 in ((12, 2, 12, 5), (12, 19, 12, 22), (2, 12, 5, 12), (19, 12, 22, 12),
                                (4, 4, 6, 6), (18, 18, 20, 20), (4, 20, 6, 18), (18, 6, 20, 4)):
            painter.drawLine(x1, y1, x2, y2)
    elif kind == 'refresh':
        painter.drawArc(5, 5, 14, 14, 30 * 16, 290 * 16)
        painter.drawLine(19, 3, 19, 9)
        painter.drawLine(19, 9, 13, 9)
    elif kind == 'flask':
        painter.drawLine(9, 4, 15, 4)
        painter.drawLine(10, 4, 10, 10)
        painter.drawLine(14, 4, 14, 10)
        painter.drawLine(10, 10, 5, 18)
        painter.drawLine(14, 10, 19, 18)
        painter.drawLine(5, 18, 6, 20)
        painter.drawLine(19, 18, 18, 20)
        painter.drawLine(6, 20, 18, 20)
        painter.drawLine(8, 15, 16, 15)
    elif kind == 'chip':
        painter.drawRoundedRect(5, 5, 14, 14, 3, 3)
        painter.drawRect(9, 9, 6, 6)
        for point in (8, 12, 16):
            painter.drawLine(point, 2, point, 5)
            painter.drawLine(point, 19, point, 22)
            painter.drawLine(2, point, 5, point)
            painter.drawLine(19, point, 22, point)
    else:
        for y in (5, 12, 19):
            painter.drawPoint(4, y)
            painter.drawLine(9, y, 20, y)
    painter.end()
    return QIcon(image)


def rows(value: Any) -> list[dict]:
    """Accept service arrays and keyed maps without inventing data."""
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        return [dict(item, id=item.get('id', key)) for key, item in value.items() if isinstance(item, dict)]
    return []


def first(item: dict, *keys: str, default: Any = '—') -> Any:
    return next((item[key] for key in keys if item.get(key) is not None and item.get(key) != ''), default)


def label(text: str, name: str = '', wrap: bool = False) -> QLabel:
    result = QLabel(str(text))
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setObjectName(name)
    result.setWordWrap(wrap)
    return result


def card(title: str = '', subtitle: str = '') -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName('card')
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(18, 14, 18, 14)
    layout.setSpacing(10)
    if title:
        layout.addWidget(label(title, 'cardTitle'))
    if subtitle:
        layout.addWidget(label(subtitle, 'muted', True))
    return frame, layout


def button(text: str, callback: Callable, primary: bool = False, name: str = '') -> QPushButton:
    result = QPushButton(text)
    result.setCursor(Qt.CursorShape.PointingHandCursor)
    result.setObjectName(name or ('primary' if primary else ''))
    result.clicked.connect(callback)
    return result


def table(headers: list[str]) -> QTableWidget:
    result = QTableWidget(0, len(headers))
    result.setHorizontalHeaderLabels(headers)
    result.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    result.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    result.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    result.setAlternatingRowColors(True)
    result.setWordWrap(False)
    result.setTextElideMode(Qt.TextElideMode.ElideMiddle)
    result.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    result.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    result.setShowGrid(False)
    result.verticalHeader().hide()
    result.verticalHeader().setDefaultSectionSize(46)
    result.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    result.horizontalHeader().setMinimumSectionSize(65)
    return result


def populate_table(widget: QTableWidget, values: list[list[Any]], metadata: list[dict] | None = None):
    signature = (values, metadata)
    if getattr(widget, '_rendered_data', None) == signature:
        return
    widget._rendered_data = deepcopy(signature)
    vertical = widget.verticalScrollBar().value()
    horizontal = widget.horizontalScrollBar().value()
    blocked = widget.blockSignals(True)
    selected = widget.item(widget.currentRow(), 0)
    selected_id = selected.data(Qt.ItemDataRole.UserRole).get('id') if selected and selected.data(Qt.ItemDataRole.UserRole) else None
    widget.clearSelection()
    widget.setCurrentCell(-1, -1)
    widget.setRowCount(len(values))
    for row_index, value in enumerate(values):
        for column, text in enumerate(value):
            item = QTableWidgetItem(str(text))
            item.setToolTip(str(text))
            widget.setItem(row_index, column, item)
        if metadata:
            widget.item(row_index, 0).setData(Qt.ItemDataRole.UserRole, metadata[row_index])
            if selected_id and metadata[row_index].get('id') == selected_id:
                widget.selectRow(row_index)
    widget.verticalScrollBar().setValue(vertical)
    widget.horizontalScrollBar().setValue(horizontal)
    widget.blockSignals(blocked)


def page_container() -> tuple[QWidget, QVBoxLayout]:
    widget = QWidget()
    widget.setObjectName('pageSurface')
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 1, 2)
    layout.setSpacing(12)
    return widget, layout


def polish_widget(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def duration(value: Any) -> str:
    try:
        seconds = max(0, int(float(value)))
    except (ValueError, TypeError):
        return '—'
    if seconds >= 3600:
        return f'{seconds // 3600} 小时 {(seconds % 3600) // 60} 分钟'
    return f'{seconds // 60} 分钟' if seconds >= 60 else f'{seconds} 秒'


def document_parameters(document: dict) -> dict:
    """Always preserve both instance and document identity in desktop actions."""
    return {
        'session': str(first(document, 'session', 'session_id', default='')),
        'project_id': str(first(document, 'project_id', 'project_uuid', default='')),
        'document_id': str(first(document, 'document_id', 'uuid', 'id', default='')),
    }


def document_kind(document: dict) -> str | None:
    value = str(first(document, 'type', 'document_type', default='')).lower()
    return {'1': 'sch', 'schematic': 'sch', 'sch': 'sch', '3': 'pcb', 'pcb': 'pcb'}.get(value)


def document_rows(state: dict) -> list[dict]:
    values = rows(state.get('documents'))
    for session in rows(state.get('sessions')):
        sid = str(first(session, 'session', 'id', 'session_id', default=''))
        for document in rows(session.get('documents')):
            values.append({'session_id': sid, **document})
    unique = {}
    for document in values:
        identity = document_parameters(document)
        unique[(identity['session'], identity['project_id'], identity['document_id'])] = document
    return list(unique.values())


def safe_text(value: Any) -> str:
    """Do not surface authentication material if a diagnostic contains it."""
    if isinstance(value, dict):
        value = {key: safe_text(item) for key, item in value.items()
                 if not any(word in key.lower() for word in ('token', 'secret', 'password'))}
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return ' · '.join(safe_text(item) for item in value)
    return str(value)


class RequestSignals(QObject):
    result = Signal(str, object, object)
    error = Signal(str, str)
    finished = Signal(str)


class ServiceRequest(QRunnable):
    def __init__(self, settings: Settings, operation: str, parameters: dict, request_fn: Callable, client: dict):
        super().__init__()
        self.settings, self.operation, self.parameters, self.request_fn = settings, operation, parameters, request_fn
        self.client = client
        self.signals = RequestSignals()
        self.backend_failure = False

    @Slot()
    def run(self):
        started = time.perf_counter()
        try:
            async def execute():
                from .desktop_connection import request_progress
                request_progress.set(lambda partial: self.signals.result.emit(self.operation, partial, self.parameters))
                request = self.request_fn(self.settings, self.operation, self.parameters, client=self.client)
                return await asyncio.wait_for(request, 8) if self.operation in STATE_READS else await request
            result = asyncio.run(execute())
            self.signals.result.emit(self.operation, result, self.parameters)
        except Exception as error:
            from .incident_hooks import already_reported, failure
            failure(self.settings.directory, 'desktop', self.operation, error,
                    duration_ms=(time.perf_counter() - started) * 1000)
            self.backend_failure = already_reported(error)
            self.error_trace = getattr(error, 'trace_id', None)
            from .log_records import message
            detail = message(f'{type(error).__name__}: {error}', (self.settings.token,))
            try:
                from .store import Store
                journal = Store(self.settings.directory)
                try:
                    journal.redactions = (self.settings.token,)
                    journal.log('desktop.request_failed', operation=self.operation, error=detail,
                                elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
                                client_id=self.client['id'], client_name=self.client['name'])
                finally:
                    journal.db.close()
            except Exception:
                pass  # The transport error remains visible even if local storage is unavailable.
            from .transport import ServiceStoppedError
            # Reads can fall back after any failure. An export creates a file,
            # so require proof the backend never received the operation.
            offline_export = (self.operation == 'observability.export'
                              and isinstance(error, (ConnectionRefusedError, ServiceStoppedError)))
            if offline_export or self.operation in ('observability.query', 'observability.events', 'observability.trace'):
                try:
                    from .history import History
                    history = History(self.settings.directory)
                    if self.operation == 'observability.trace':
                        local = history.trace(self.parameters)
                    elif self.operation == 'observability.export':
                        local = history.export(self.parameters)
                    else:
                        local = history.query(self.parameters, events=self.operation == 'observability.events')
                    local['offline'] = True
                    self.signals.result.emit(self.operation, local, self.parameters)
                    return
                except Exception:
                    pass
            self.signals.error.emit(self.operation, detail)
        finally:
            self.signals.finished.emit(self.operation)


def default_workbench_size(screen) -> QSize:
    if screen is None:
        return QSize(1780, 1070)
    available = screen.availableGeometry()
    width = max(1040, min(1780, int(available.width() * 0.72)))
    height = max(720, min(1070, int(available.height() * 0.78)))
    height = min(height, max(610, available.height() - 40))
    return QSize(width // 10 * 10, height // 10 * 10)
