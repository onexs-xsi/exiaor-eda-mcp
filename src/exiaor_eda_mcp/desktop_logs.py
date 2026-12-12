"""Native persistent log explorer. Requests are dispatched by the workbench's async workers."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from html import escape
import json
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QDateTime, Signal, QRectF, QUrl, QEvent
from PySide6.QtGui import QColor, QDesktopServices, QSyntaxHighlighter
from PySide6.QtWidgets import (QWidget,QVBoxLayout,QHBoxLayout,QLabel,QLineEdit,QPushButton,
    QCheckBox,QDateTimeEdit,QDoubleSpinBox,QTableWidget,QTableWidgetItem,QHeaderView,QAbstractItemView,
    QSplitter,QTabWidget,QTreeWidget,QTreeWidgetItem,QPlainTextEdit,QStyledItemDelegate,QApplication,
    QFrame, QSizePolicy)
from .desktop_theme import color as theme_color, ink, local_style, rich_label
from .desktop_chrome import ModePicker
from .desktop_log_details import error_text, detail_text
from .desktop_widgets import polish_widget
from .incident_diagnostics import diagnose

_LIST_READS = {'observability.query', 'observability.events'}
_RETRY_READS = _LIST_READS | {'observability.trace', 'artifact.slice'}


STATES={'completed':'完成','finished':'执行结束','running':'执行中','failed':'失败','cancelled':'已取消',
        'interrupted':'中断','pending':'待执行','needs_review':'待核查','partial':'部分完成','queued':'排队中',
        'info':'信息','warning':'警告','error':'错误','attention':'异常 / 待核查'}
STAGES={'tool':'MCP 工具','request':'控制请求','job':'后台任务','phase':'工作阶段','step':'工作流步骤',
        'queue':'协调等待','host_queue':'宿主等待','activate':'激活图纸','host':'宿主调用','verify':'核验',
        'workflow':'工作流','operation':'调度','response_pack':'结果收纳','encode':'响应编码','send':'发送响应'}


def ms(value):
    if value is None:return '—'
    return f'{value/1000:.2f} s' if value>=1000 else f'{value:.2f} ms'


def size(value):
    if value is None:return '—'
    for unit in ('B','KiB','MiB','GiB'):
        if value<1024 or unit=='GiB':return f'{value:.1f} {unit}'
        value/=1024


def elapsed(row):return row.get('elapsed_ms') if row.get('elapsed_ms') is not None else row.get('observed_elapsed_ms')


def local_time(value, *, pattern=None):
    try:
        local = datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone()
    except (AttributeError, ValueError):
        return str(value or '—')
    return local.strftime(pattern) if pattern else local.strftime('%m-%d %H:%M:%S.%f')[:-3]


def instant(value):
    try:return datetime.fromisoformat(value.replace('Z','+00:00')).timestamp()*1000
    except (AttributeError,ValueError):return None


class TimelineDelegate(QStyledItemDelegate):
    def paint(self,painter,option,index):
        super().paint(painter,option,index)
        value=index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(value,dict):return
        rect=option.rect.adjusted(9,0,-9,0)
        rect.setTop(option.rect.center().y()-4)
        rect.setHeight(9)
        painter.save();painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme_color('line')));painter.drawRoundedRect(QRectF(rect),4,4)
        color='error' if value['state'] in ('failed','interrupted') else 'info' if value['state']=='running' else 'accent'
        painter.setBrush(QColor(theme_color(color)))
        x=rect.x()+rect.width()*value['start']/value['extent']
        width=max(2,rect.width()*value['duration']/value['extent'])
        painter.drawRoundedRect(QRectF(x,rect.y(),min(width,rect.right()-x+1),rect.height()),3,3)
        painter.restore()


class _DetailColors(QSyntaxHighlighter):
    def highlightBlock(self, text):
        if text in ('异常与警告', '调用信息', '执行与响应', '关联对象', '追踪标识'):
            color = 'error' if text == '异常与警告' else 'accent'
            self.setFormat(0, len(text), QColor(theme_color(color)))
        elif 0 < (end := text.find('：')) <= 12:
            self.setFormat(0, end + 1, QColor(theme_color('muted')))


def _empty_hint(view, text):
    # A transparent overlay keeps the table header and its click targets intact.
    hint = QLabel(text)
    hint.setObjectName('muted')
    hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
    hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
    layout = QVBoxLayout(view.viewport())
    layout.setContentsMargins(4, 2, 4, 2)
    layout.addWidget(hint)
    return hint


class LogPanel(QWidget):
    request=Signal(str,dict)
    report_requested=Signal(dict)

    def __init__(self,parent=None):
        super().__init__(parent)
        self.revision=0;self.offset=0;self.snapshot=None;self.next_offset=None;self.records=[]
        self.selected=None;self.trace_offset=0;self.trace_next=None;self.artifact_offset=0;self.artifact_next=None;self.artifact_back=[];self.artifact_revision=0
        self.inflight=set();self.pending={};self.closed=False;self.last_export='';self.trace_snapshot=None
        self.trace_revision=0;self.diagnostics={}
        self._issued = {}
        self._retry_target = None
        self._retrying = None
        layout=QVBoxLayout(self);layout.setContentsMargins(3,3,3,3);layout.setSpacing(6)
        local_style(self, """
            QComboBox, QLineEdit, QDoubleSpinBox, QDateTimeEdit {
                min-height:20px; padding:5px 8px; border:1px solid $border;
                background:$entry; border-radius:6px; color:$heading;
            }
            QComboBox:focus, QLineEdit:focus, QDoubleSpinBox:focus, QDateTimeEdit:focus { border-color:$accent; }
            QPushButton { padding:5px 10px; min-height:20px; }
            QTableWidget, QTreeWidget { background:$panel; alternate-background-color:$inset;
                border:1px solid $line; border-radius:7px; selection-background-color:$selection;
                selection-color:$onSelection; outline:none; }
            QTableWidget::item, QTreeWidget::item { padding:3px 6px; }
            QHeaderView::section { background:$header; padding:6px; color:$muted;
                border:none; border-bottom:1px solid $line; font-weight:600; }
            QSplitter::handle { background:transparent; }
            QSplitter::handle:hover { background:$accent; }
            QPlainTextEdit { background:$inset; border:1px solid $line; padding:8px; border-radius:6px; }
        """)
        filter_card = QFrame()
        filter_card.setObjectName('card')
        filter_box = QVBoxLayout(filter_card)
        filter_box.setContentsMargins(12, 9, 12, 9)
        filter_box.setSpacing(7)
        layout.addWidget(filter_card)
        filters=QHBoxLayout()
        self.view=ModePicker()
        for title,value in [('工具与调用','calls'),('所有阶段','all'),('运行事件','events'),('后台任务','jobs')]:self.view.addItem(title,value)
        self.period=ModePicker()
        for title,value in [('最近 24 小时',24),('最近 1 小时',1),('最近 7 天',168),('全部历史',0),('自定义时间',-1)]:self.period.addItem(title,value)
        self.since=QDateTimeEdit(QDateTime.currentDateTime().addDays(-1));self.until=QDateTimeEdit(QDateTime.currentDateTime())
        for widget in (self.since,self.until):widget.setCalendarPopup(True);widget.setDisplayFormat('yyyy-MM-dd HH:mm');widget.setEnabled(False);widget.hide()
        self.auto=QCheckBox('跟随最新');self.auto.setChecked(True)
        self.observers=QCheckBox('含后台查询')
        search=QHBoxLayout();self.search=QLineEdit();self.search.setPlaceholderText('搜索工具、API、错误或图纸 ID')
        self.client=QLineEdit();self.client.setPlaceholderText('调用者');self.client.setMaximumWidth(180)
        self.job=QLineEdit();self.job.setPlaceholderText('任务 ID');self.job.setMaximumWidth(180)
        self.state=ModePicker();self.state.addItem('全部状态','')
        for value in ('attention','running','completed','failed','cancelled','interrupted'):self.state.addItem(STATES[value],value)
        self.slow=QDoubleSpinBox();self.slow.setRange(0,86400000);self.slow.setSuffix(' ms 起')
        self.slow.setSpecialValueText('不限耗时')
        self.slow.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.PlusMinus)
        self.slow.setToolTip('最短耗时（毫秒）')
        self.refresh_button=QPushButton('刷新');self.refresh_button.clicked.connect(self.refresh_current)
        self.refresh_button.setObjectName('primary')
        for widget, title in ((self.view,'记录类型'), (self.period,'时间范围'), (self.state,'执行状态'),
                              (self.since,'开始时间'), (self.until,'结束时间'), (self.slow,'最短耗时')):
            widget.setAccessibleName(title)
        for widget in (self.view,self.period,self.state):
            filters.addWidget(widget)
        filters.addStretch()
        for widget in (self.auto,self.observers,self.refresh_button):
            filters.addWidget(widget)
        filter_box.addLayout(filters)
        dates = QHBoxLayout()
        for widget in (self.since, self.until):
            dates.addWidget(widget)
        filter_box.addLayout(dates)
        for widget, stretch in ((self.search,3),(self.client,1),(self.job,1)):
            widget.setClearButtonEnabled(True)
            widget.setAccessibleName(widget.placeholderText())
            search.addWidget(widget, stretch)
        search.addWidget(self.slow)
        filter_box.addLayout(search)
        metrics=QHBoxLayout();self.metrics={}
        metrics.setContentsMargins(6, 1, 6, 1)
        for key,title in [('total','记录数'),('failed','失败'),('attention','业务待核查'),('average','平均耗时'),('max','最大耗时')]:
            label=QLabel(title+'  —');label.setObjectName('metricLabel');self.metrics[key]=label
            if key != 'total':
                metrics.addStretch()
            metrics.addWidget(label)
        layout.addLayout(metrics)
        self.error_summary=QLabel();self.error_summary.setObjectName('error');self.error_summary.setWordWrap(True)
        self.error_summary.setTextFormat(Qt.TextFormat.PlainText);self.error_summary.setMaximumHeight(56);self.error_summary.hide()
        self.error_summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.error_summary.setMaximumHeight(90)
        self.report_error=QPushButton('反馈此问题')
        self.report_error.setObjectName('reportError')
        self.report_error.clicked.connect(self._report_selected)
        self.report_error.hide()
        self._report_record=None
        alert_row=QHBoxLayout()
        alert_row.addWidget(self.error_summary, 1)
        alert_row.addWidget(self.report_error)
        layout.addLayout(alert_row)
        self.split=QSplitter(Qt.Orientation.Vertical)
        self.split.setHandleWidth(7)
        self.split.setChildrenCollapsible(False)
        self.table=QTableWidget(0,7);self.table.setHorizontalHeaderLabels(['时间','工具 / 操作','调用者','状态','耗时','原始 → 返回','结果 / 错误摘要'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows);self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers);self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide();self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setAccessibleName('日志记录')
        for i,w in enumerate((161,184,112,93,98,174,164)):self.table.setColumnWidth(i,w)
        self.table.horizontalHeader().setStretchLastSection(True);self.table.setMinimumHeight(100)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.horizontalHeaderItem(3).setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table.horizontalHeaderItem(4).setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.empty_records = _empty_hint(self.table,'暂无记录。运行一次工具后，可在这里查看调用情况。')
        self.table.itemSelectionChanged.connect(self.select_record);self.split.addWidget(self.table)
        self.details=QTabWidget();trace=QWidget();trace_layout=QVBoxLayout(trace);trace_layout.setContentsMargins(0,2,0,0)
        self.detail_label=QLabel();self.detail_label.setObjectName('muted');self.detail_label.setWordWrap(True);trace_layout.addWidget(self.detail_label)
        self.detail_label.hide()
        self.trace_tree=QTreeWidget();self.trace_tree.setHeaderLabels(['阶段 / 操作','状态','耗时','相对时间'])
        self.trace_tree.setMinimumHeight(63)
        self.trace_tree.setUniformRowHeights(True)
        self.trace_tree.setAlternatingRowColors(True)
        self.empty_trace = _empty_hint(self.trace_tree,'选择上方记录，查看各阶段的执行顺序和耗时。')
        self.trace_tree.setColumnWidth(0,365);self.trace_tree.setColumnWidth(1,90);self.trace_tree.setColumnWidth(2,100)
        self.trace_tree.setItemDelegateForColumn(3,TimelineDelegate(self.trace_tree));trace_layout.addWidget(self.trace_tree,1)
        trace_buttons=QHBoxLayout();self.trace_prev=QPushButton('上一页阶段');self.trace_more=QPushButton('下一页阶段');self.trace_info=QLabel('—')
        self.trace_prev.clicked.connect(lambda:self.fetch_trace(max(0,self.trace_offset-200)))
        self.trace_more.clicked.connect(lambda:self.fetch_trace(self.trace_next or 0))
        expand=QPushButton('展开阶段');expand.clicked.connect(self.trace_tree.expandAll)
        self.open_artifact=QPushButton('查看大响应');self.open_artifact.clicked.connect(self.show_artifact)
        self.open_job=QPushButton('任务详情');self.open_job.setEnabled(False)
        self.open_job.clicked.connect(lambda:self.send('job.status',{'job_id':self.selected['job_id']}) if self.selected and self.selected.get('job_id') else None)
        for widget in (self.trace_prev,self.trace_more,self.trace_info):trace_buttons.addWidget(widget)
        trace_buttons.addStretch()
        for widget in (expand,self.open_artifact,self.open_job):trace_buttons.addWidget(widget)
        trace_layout.addLayout(trace_buttons);self.details.addTab(trace,'阶段时间线')
        self.metadata=QPlainTextEdit();self.metadata.setReadOnly(True);self.details.addTab(self.metadata,'调用详情')
        self._artifact_page()
        self.raw_metadata=QPlainTextEdit();self.raw_metadata.setReadOnly(True);self.details.addTab(self.raw_metadata,'原始记录')
        self.metadata.setPlaceholderText('选择一条记录以查看调用参数、响应和诊断信息。')
        local_style(self.metadata, "font-family:'Segoe UI','Microsoft YaHei UI'; font-size:13px; color:$heading;")
        self.raw_metadata.setPlaceholderText('选择一条记录以查看原始 JSON。')
        local_style(self.raw_metadata, "font-family:'Cascadia Mono', Consolas;")
        self._detail_colors = _DetailColors(self.metadata.document())
        self.trace_tree.itemSelectionChanged.connect(self.select_stage)
        self.split.addWidget(self.details);self.split.setStretchFactor(0,3);self.split.setStretchFactor(1,3)
        layout.addWidget(self.split,1)
        controls=QHBoxLayout();self.prev=QPushButton('上一页');self.next=QPushButton('下一页');self.page_info=QLabel('—')
        self.prev.clicked.connect(lambda:self.page_records(max(0,self.offset-50)))
        self.next.clicked.connect(lambda:self.page_records(self.next_offset or 0))
        self.export_format=ModePicker();self.export_format.addItems(['JSONL','CSV'])
        self.export_button=QPushButton('导出筛选记录');self.export_button.clicked.connect(self.export)
        self.open_export=QPushButton('打开导出目录');self.open_export.setEnabled(False)
        self.open_export.clicked.connect(lambda:QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self.last_export).parent))))
        for widget in (self.prev,self.next,self.page_info):controls.addWidget(widget)
        controls.addStretch()
        for widget in (self.export_format,self.export_button,self.open_export):controls.addWidget(widget)
        layout.addLayout(controls)
        status_row = QHBoxLayout()
        self.status = QLabel('历史记录保存在本机，默认隐藏后台刷新查询。')
        self.status.setWordWrap(True)
        self.status.setMaximumHeight(42)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        status_row.addWidget(self.status, 1)
        self.retry_button = QPushButton('重试')
        self.retry_button.setObjectName('inlineAction')
        self.retry_button.setAccessibleName('重试失败的日志读取')
        self.retry_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.retry_button.clicked.connect(self._retry_read)
        self.retry_button.hide()
        status_row.addWidget(self.retry_button)
        layout.addLayout(status_row)
        self.status.setTextFormat(Qt.TextFormat.PlainText);self.detail_label.setTextFormat(Qt.TextFormat.PlainText)
        for label in (self.status, self.error_summary):
            policy = label.sizePolicy()
            policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
            label.setSizePolicy(policy)
        for label in (self.page_info, self.trace_info, self.status, self.artifact_info):
            label.setObjectName('muted')
        for button in (self.prev,self.next,self.trace_prev,self.trace_more,self.open_artifact,self.artifact_prev,self.artifact_more):
            button.setEnabled(False)
        self.debounce=QTimer(self);self.debounce.setSingleShot(True);self.debounce.setInterval(250);self.debounce.timeout.connect(self.reset)
        for widget in (self.search, self.client, self.job):
            widget.textChanged.connect(self.filter_changed)
        self.artifact_id.textChanged.connect(self._artifact_changed)
        self.artifact_path.textChanged.connect(self._artifact_changed)
        self.artifact_mode.currentIndexChanged.connect(self._artifact_changed)
        for widget in (self.view,self.period,self.state):widget.currentIndexChanged.connect(self.filter_changed)
        self.observers.toggled.connect(self.filter_changed);self.slow.valueChanged.connect(self.filter_changed)
        self.since.dateTimeChanged.connect(self.filter_changed);self.until.dateTimeChanged.connect(self.filter_changed)
        self.timer=QTimer(self);self.timer.setInterval(2500);self.timer.timeout.connect(self.tick);self.timer.start()
        self.auto.toggled.connect(lambda checked:self.resume_follow() if checked else None)
        self.interactive_controls=(self.view,self.period,self.since,self.until,self.auto,self.observers,
            self.search,self.client,self.job,self.state,self.slow,self.refresh_button,
            self.prev,self.next,self.export_format,self.export_button,self.open_export,self.status,self.retry_button)
        QApplication.instance().installEventFilter(self)

    def heightForWidth(self, width):
        # Let the splitter use the available viewport. The two data views' preferred
        # heights otherwise force a second scroll bar around the entire log page.
        height = self.minimumSizeHint().height()
        for label in (self.status, self.error_summary):
            if not label.isHidden():
                reserved = self.retry_button.sizeHint().width() + 8 if label is self.status and not self.retry_button.isHidden() else 0
                needed = min(label.maximumHeight(), label.heightForWidth(max(1, width - 6 - reserved)))
                height += max(0, needed - label.minimumSizeHint().height())
        return height

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.table.setColumnHidden(5,self.width()<1040)
        self.table.setColumnHidden(2,self.width()<865)

    def eventFilter(self,watched,event):
        if (event.type()==QEvent.Type.MouseButtonPress and event.button()==Qt.MouseButton.LeftButton
                and self.selected and self.isVisible() and isinstance(watched,QWidget)
                and watched.window() is self.window()):
            if watched is self.table.viewport():
                if not self.table.indexAt(event.position().toPoint()).isValid():self.resume_follow()
            elif not (watched is self.details or self.details.isAncestorOf(watched)
                      or watched is self.table or self.table.isAncestorOf(watched)
                      or watched is self.error_summary
                      or any(watched is control or control.isAncestorOf(watched) for control in self.interactive_controls)):
                self.resume_follow()
        return super().eventFilter(watched,event)

    def clear_record(self):
        self._clear_retry()
        self._artifact_changed()
        self.selected=None;self.diagnostics={};self.trace_revision+=1
        self.pending.pop('observability.trace',None)
        self.table.blockSignals(True);self.table.clearSelection();self.table.setCurrentItem(None);self.table.blockSignals(False)
        self.trace_tree.clear();self.metadata.clear();self.raw_metadata.clear();self.error_summary.hide()
        self._report_record=None
        self.report_error.hide()
        self.open_artifact.setEnabled(False);self.open_job.setEnabled(False)
        self.trace_prev.setEnabled(False);self.trace_more.setEnabled(False);self.trace_info.setText('—')
        self.detail_label.hide()
        self.empty_trace.setText('选择上方记录，查看各阶段的执行顺序和耗时。')
        self.empty_trace.show()

    def resume_follow(self):
        self.clear_record()
        self.auto.blockSignals(True);self.auto.setChecked(True);self.auto.blockSignals(False)
        self.revision+=1;self.snapshot=None;self.fetch(0)

    def page_records(self,offset):
        self.clear_record();self.auto.setChecked(False)
        self.revision+=1;self.fetch(offset)

    def _artifact_page(self):
        page=QWidget();layout=QVBoxLayout(page);layout.setContentsMargins(0,2,0,0)
        row=QHBoxLayout();self.artifact_id=QLineEdit();self.artifact_id.setPlaceholderText('artifact ID')
        self.artifact_path=QLineEdit('[]');self.artifact_path.setPlaceholderText('字面路径，如 ["source"]')
        self.artifact_mode=ModePicker();self.artifact_mode.addItem('值 / 结构','value');self.artifact_mode.addItem('原始 JSON','json')
        read=QPushButton('读取');read.clicked.connect(self.artifact_reset)
        up=QPushButton('上层');up.clicked.connect(self.artifact_up)
        export=QPushButton('导出完整 JSON');export.clicked.connect(lambda:self.send('artifact.export',{'id':self.artifact_id.text().strip()}))
        for widget in (self.artifact_id,self.artifact_path,self.artifact_mode,read,up,export):row.addWidget(widget)
        layout.addLayout(row)
        self.artifact_tree=QTreeWidget();self.artifact_tree.setHeaderLabels(['键 / 索引','值或类型（双击深入）']);self.artifact_tree.setColumnWidth(0,220)
        self.artifact_tree.setMinimumHeight(55)
        self.artifact_tree.itemDoubleClicked.connect(self.artifact_dive);layout.addWidget(self.artifact_tree,1)
        self.artifact_text=QPlainTextEdit();self.artifact_text.setReadOnly(True);self.artifact_text.setMinimumHeight(55);self.artifact_text.hide();layout.addWidget(self.artifact_text,1)
        controls=QHBoxLayout();self.artifact_prev=QPushButton('上一段');self.artifact_more=QPushButton('下一段');self.artifact_info=QLabel('选择调用的大响应或输入 artifact ID')
        self.artifact_prev.clicked.connect(self.artifact_previous);self.artifact_more.clicked.connect(self.artifact_next_page)
        for widget in (self.artifact_prev,self.artifact_more,self.artifact_info):controls.addWidget(widget)
        layout.addLayout(controls);self.details.addTab(page,'响应浏览器')

    def filters(self):
        data={'view':self.view.currentData(),'query':self.search.text().strip(),'client':self.client.text().strip(),
              'job_id':self.job.text().strip(),'state':self.state.currentData(),'min_ms':self.slow.value(),
              'include_observers':self.observers.isChecked()}
        period=self.period.currentData()
        if period>0:data['since']=(datetime.now(timezone.utc)-timedelta(hours=period)).isoformat()
        elif period==-1:
            data['since']=self.since.dateTime().toUTC().toString(Qt.DateFormat.ISODateWithMs)
            data['until']=self.until.dateTime().toUTC().toString(Qt.DateFormat.ISODateWithMs)
        return data

    def filter_changed(self,*_):
        # Invalidate immediately, before the search debounce dispatches the new query.
        self.revision += 1
        self.trace_revision += 1
        self._artifact_changed()
        self._clear_retry()
        if self.sender() is self.view:
            self.state.blockSignals(True);self.state.clear();self.state.addItem('全部状态','')
            for value in (('info','warning','error') if self.view.currentData()=='events' else ('attention','running','completed','failed','cancelled','interrupted')):
                self.state.addItem(STATES[value],value)
            self.state.blockSignals(False)
        custom=self.period.currentData()==-1
        self.since.setEnabled(custom);self.until.setEnabled(custom)
        self.since.setVisible(custom);self.until.setVisible(custom);self.debounce.start()

    def reset(self):
        self.clear_record()
        self.revision+=1;self.snapshot=None;self.fetch(0)

    def refresh_current(self):
        # Refresh the viewed page without discarding a pinned record or its details.
        self.revision += 1
        self.fetch(self.offset)

    def fetch(self,offset=0):
        self.offset=offset;p={**self.filters(),'offset':offset,'limit':50,'view_revision':self.revision}
        if self.snapshot is not None:p['snapshot_seq']=self.snapshot
        self.send('observability.events' if p['view']=='events' else 'observability.query',p)

    def tick(self):
        if (self.isVisible() and self.auto.isChecked() and self.offset == 0 and not self.inflight
                and not self._retry_target and not self.debounce.isActive()):
            self.snapshot=None;self.fetch(0)
            if self.selected and self.selected.get('state')=='running':self.fetch_trace(0)

    def _current(self, operation, p):
        if self.closed or not isinstance(p, dict):
            return False
        if operation in _LIST_READS:
            return (p.get('view_revision') == self.revision and p.get('offset') == self.offset
                    and p.get('view') == self.view.currentData()
                    and (operation == 'observability.events') == (p.get('view') == 'events'))
        if operation == 'observability.trace':
            return (self.selected is not None and p.get('trace_id') == self.selected.get('trace_id')
                    and p.get('trace_revision') == self.trace_revision and p.get('offset') == self.trace_offset)
        if operation == 'artifact.slice':
            return (p.get('id') == self.artifact_id.text().strip() and p.get('path') == self.path()
                    and p.get('artifact_revision') == self.artifact_revision and p.get('offset') == self.artifact_offset
                    and p.get('mode') == self.artifact_mode.currentData())
        return False

    def _clear_retry(self):
        if self._retry_target or self._retrying:
            self.status.clear()
            self.status.setToolTip('')
        self._retry_target = self._retrying = None
        self.retry_button.hide()

    def _retry_read(self):
        if not self._retry_target:
            return
        operation, params = self._retry_target
        if not self._current(operation, params):
            self._clear_retry()
            return
        if operation in self.inflight or operation in self.pending:
            return
        self._clear_retry()
        self.status.setText('正在重试读取…')
        self._retrying = operation
        self.send(operation, params)

    def send(self,operation,parameters):
        if self.closed:return
        if self._retry_target:
            self._clear_retry()
        if operation in self.inflight:
            if operation in _RETRY_READS:
                self.pending[operation] = deepcopy(parameters)
            return
        if operation in _RETRY_READS:
            self._issued[operation] = deepcopy(parameters)
        self.inflight.add(operation);self.request.emit(operation,parameters)

    def finished(self,operation):
        self.inflight.discard(operation)
        self._issued.pop(operation, None)
        if self._retrying == operation:
            self._clear_retry()
        if self._retry_target and self._retry_target[0] == operation:
            self.retry_button.setEnabled(True)
        pending = self.pending.pop(operation, None)
        if pending is not None and (operation not in _RETRY_READS or self._current(operation, pending)):
            self.send(operation, pending)

    def fail(self, operation, message, parameters=None):
        if self.closed:
            return
        if operation in _RETRY_READS:
            if parameters is None:
                parameters = self._issued.get(operation)
            if (not self._current(operation, parameters) or operation in self.pending
                    or parameters != self._issued.get(operation)):
                return
        self._clear_retry()
        if operation in _RETRY_READS:
            self._retry_target = operation, deepcopy(parameters)
            self.retry_button.setEnabled(operation not in self.inflight)
            self.retry_button.show()
        title = {'observability.query': '记录读取失败', 'observability.events': '事件读取失败',
                 'observability.trace': '阶段读取失败', 'artifact.slice': '响应读取失败',
                 'observability.export': '导出失败', 'artifact.export': '导出失败'}.get(operation, '读取失败')
        text = ' '.join(str(message).split())
        self.status.setText(title + '：' + (text[:92] + '…' if len(text) > 92 else text))
        self.status.setToolTip("<p>" + escape(text) + "</p>")
        if operation == 'observability.trace' and not self.trace_tree.topLevelItemCount():
            self.empty_trace.setText('阶段读取失败，请重试。')
        if operation in _LIST_READS and not self.records:
            self.empty_records.setText('记录读取失败，请重试。')

    def accept(self,operation,result,parameters):
        if operation in _RETRY_READS:
            if not self._current(operation, parameters) or operation in self.pending:
                return
            if operation in self._issued and parameters != self._issued[operation]:
                return
        if not isinstance(result, dict):
            self.fail(operation, '返回格式无法识别', parameters)
            return
        if self._retrying == operation:
            self._clear_retry()
            self.status.setText('已重新读取。')
        if operation in _LIST_READS:
            self.render(result,events=operation=='observability.events')
        elif operation=='observability.trace':
            self.render_trace(result)
        elif operation=='artifact.slice':
            self.render_artifact(result)
        elif operation in ('observability.export','artifact.export'):
            self._clear_retry()
            self.last_export=result.get('path','');self.open_export.setEnabled(bool(self.last_export))
            self.status.setText('已导出 '+str(result.get('rows',''))+' '+self.last_export+'  · '+size(result.get('bytes')))

    def render(self,result,events=False):
        selected_id=self.selected.get('id') if self.selected else None
        self.records=result.get('items',[]);self.snapshot=result.get('snapshot_seq');self.next_offset=result.get('next_offset')
        self.empty_records.setVisible(not self.records)
        if not self.records:
            self.empty_records.setText('没有符合条件的记录。试试扩大时间范围或清除筛选。')
        self.table.blockSignals(True);self.table.setRowCount(len(self.records));selected_index=None
        for index,row in enumerate(self.records):
            status=row.get('level') if events else row.get('state')
            text=[local_time(row.get('time') if events else row.get('started')),row.get('event') if events else row.get('tool_name') or row.get('operation','—'),
                  row.get('client_name') or row.get('client_id') or '—',STATES.get(status,status),ms(elapsed(row)),
                  size(row.get('raw_response_bytes'))+' → '+size(row.get('response_bytes')),error_text(row) or row.get('result_state') or row.get('acceptance') or '—']
            for col,value in enumerate(text):
                item=QTableWidgetItem(str(value or '—'));item.setToolTip(str(value or ''))
                if col==0:ink(item, 'muted')
                if col==3:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if status in ('completed','finished'):ink(item, 'accent')
                    if status in ('running','pending'):ink(item, 'info')
                    if status in ('warning','needs_review'):ink(item, 'warning')
                if col==4:item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if col in (3,6) and (status in ('failed','error','interrupted') or error_text(row)):
                    ink(item, 'error' if self._failed(row) else 'warning')
                self.table.setItem(index,col,item)
            if row.get('id') and row['id']==selected_id:selected_index=index
        if selected_index is not None:self.table.setCurrentCell(selected_index,0);self.selected=self.records[selected_index]
        self.table.blockSignals(False)
        total=result.get('total',0);summary=result.get('summary',{})
        rich_label(self.metrics['total'], f'记录数　<b style="color:$heading">{total:,}</b>')
        for key, title, source, alert in (('failed','失败','failed','$error'), ('attention','业务待核查','needs_attention','$warning')):
            value = summary.get(source)
            color = alert if value else '$heading'
            count = f'{value:,}' if isinstance(value, int) else '—'
            rich_label(self.metrics[key], f'{title}　<b style="color:{color}">{count}</b>')
        for key, title in (('average','平均耗时'), ('max','最大耗时')):
            value = ms(summary.get(key+'_ms'))
            rich_label(self.metrics[key], f'{title}　<b style="color:$heading">{value}</b>')
        self.prev.setEnabled(self.offset>0);self.next.setEnabled(self.next_offset is not None)
        self.page_info.setText(f'{self.offset+1 if self.records else 0}–{self.offset+len(self.records)} / {total}')
        if not self._retry_target and not self._retrying:
            self.status.setToolTip('')
            self.status.setText(('离线历史' if result.get('offline') else '本机历史')+'  ·  本地时间  ·  '+('含后台查询' if self.observers.isChecked() else '已隐藏后台查询'))
        if self.auto.isChecked() and not self.selected:self.table.scrollToTop()

    def select_record(self):
        index=self.table.currentRow()
        if not self.table.selectedItems() or not 0<=index<len(self.records):return
        self._clear_retry()
        self._artifact_changed()
        self.auto.setChecked(False);self.revision+=1
        self.selected=self.records[index];self.diagnostics={};self.show_details(self.selected)
        self.status.setText('已固定此记录。点击列表空白处或勾选“跟随最新”恢复更新。')
        self.trace_offset=0;self.trace_snapshot=None;self.trace_tree.clear()
        self.detail_label.hide()
        self.empty_trace.show()
        self.empty_trace.setText('正在读取阶段…' if self.selected.get('trace_id') else '此记录没有关联阶段，可在“调用详情”查看内容。')
        self.open_artifact.setEnabled(bool(self.selected.get('artifact_id')))
        self.open_job.setEnabled(bool(self.selected.get('job_id')))
        if self.selected.get('trace_id'):self.fetch_trace(0)
        else:self.detail_label.setText('运行事件：详情见“调用详情”；此记录没有关联调用链。')

    @staticmethod
    def _failed(row):
        return (str(row.get('state') or row.get('level')).lower() in ('failed','error','interrupted')
                or bool(row.get('error') or row.get('error_message') or row.get('interruption_reason')))

    def _report_selected(self):
        if self._report_record:
            self.report_requested.emit(deepcopy(self._report_record))

    def show_details(self,row):
        self.metadata.setPlainText(detail_text(row,self.diagnostics))
        self.raw_metadata.setPlainText(json.dumps({'record':row,'diagnostics':self.diagnostics},ensure_ascii=False,indent=2))
        candidates=[row, *self.diagnostics.get('items', [])]
        problem=next((r for r in candidates if self._failed(r)), None)
        source=problem or next((r for r in candidates if error_text(r)), {})
        text=error_text(source) or (source.get('message') or '调用失败，未记录详细原因。' if problem else '')
        op=(source.get('operation') or row.get('operation') or row.get('tool_name')
            or (self.selected or {}).get('operation') or row.get('event') or 'unknown')
        self._report_record=None
        if problem:
            issue=diagnose(op,text)
            self._report_record=dict(operation=op,error=text,row={**(self.selected or {}), **row},
                                     diagnostics=self.diagnostics)
            summary=(text[:150]+'\n' if issue.code=='unknown' else '')+issue.reason+issue.action
        else:
            summary=text[:240]
        self.error_summary.setObjectName('error' if problem else 'warningMessage')
        polish_widget(self.error_summary)
        self.error_summary.setText(summary)
        self.error_summary.setToolTip(text)
        self.error_summary.setVisible(bool(text))
        self.report_error.setVisible(bool(problem))

    def select_stage(self):
        items=self.trace_tree.selectedItems()
        if items:
            row=items[0].data(0,Qt.ItemDataRole.UserRole)
            if row:
                self.show_details(row)
                if error_text(row):self.details.setCurrentIndex(1)

    def fetch_trace(self,offset=0):
        if not self.selected or not self.selected.get('trace_id'):return
        self.trace_offset=offset
        self.trace_revision+=1
        self.send('observability.trace',{'trace_id':self.selected['trace_id'],'offset':offset,'limit':200,'trace_revision':self.trace_revision})

    def render_trace(self,result):
        self.trace_tree.clear();rows=result.get('items',[]);nodes={}
        self.empty_trace.setVisible(not rows)
        self.empty_trace.setText('此记录没有关联阶段。')
        self.diagnostics=result.get('diagnostics',{})
        self.show_details(self.selected)
        starts=[instant(row.get('started')) for row in rows];origin=min((v for v in starts if v is not None),default=0)
        extent=max((max(0,(s or origin)-origin)+(elapsed(row) or 0) for row,s in zip(rows,starts)),default=1) or 1
        for row,start in zip(rows,starts):
            label=STAGES.get(row.get('stage'),row.get('stage',''))+' · '+str(row.get('api_path') or row.get('tool_name') or row.get('operation',''))
            item=QTreeWidgetItem([label,STATES.get(row.get('state'),row.get('state','')),ms(elapsed(row)),''])
            item.setData(0,Qt.ItemDataRole.UserRole,row)
            if error_text(row):
                item.setText(1,item.text(1)+' · '+error_text(row)[:90]);item.setToolTip(1,error_text(row));ink(item, 'error' if self._failed(row) else 'warning', 1)
            item.setToolTip(0,label);item.setData(3,Qt.ItemDataRole.UserRole,{'start':max(0,(start or origin)-origin),'duration':elapsed(row) or 0,'extent':extent,'state':row.get('state')})
            nodes[row['id']]=item
        for row in rows:
            item=nodes[row['id']];parent=nodes.get(row.get('parent_id'))
            if parent is not None and parent is not item:parent.addChild(item)
            else:self.trace_tree.addTopLevelItem(item)
        self.trace_tree.expandToDepth(1);self.trace_next=result.get('next_offset')
        self.trace_prev.setEnabled(self.trace_offset>0);self.trace_more.setEnabled(self.trace_next is not None)
        self.trace_info.setText(f'{self.trace_offset+1 if rows else 0}–{self.trace_offset+len(rows)} / {result.get("total",0)} 阶段')
        self.detail_label.setVisible(bool(rows))
        self.detail_label.setText('父阶段包含子阶段。时间条按当前页缩放，运行中耗时为估计值。')
        self.detail_label.setToolTip('Trace '+str(self.selected.get('trace_id','')))

    def export(self):
        if 'observability.export' in self.inflight:
            return
        self._clear_retry()
        p={**self.filters(),'format':self.export_format.currentText().lower()}
        if self.snapshot is not None:p['snapshot_seq']=self.snapshot
        self.status.setText('正在导出全部筛选记录…');self.send('observability.export',p)

    def show_artifact(self):
        if self.selected and self.selected.get('artifact_id'):
            self.artifact_id.setText(self.selected['artifact_id']);self.artifact_path.setText('[]');self.details.setCurrentIndex(2);self.artifact_reset()

    def path(self):
        try:
            value=json.loads(self.artifact_path.text());return value if isinstance(value,list) else None
        except ValueError:return None

    def _artifact_changed(self, *_):
        self.artifact_revision += 1
        self.pending.pop('artifact.slice', None)
        if self._retrying == 'artifact.slice' or (self._retry_target and self._retry_target[0] == 'artifact.slice'):
            self._clear_retry()

    def artifact_reset(self):self.artifact_offset=0;self.artifact_back=[];self.artifact_revision+=1;self.fetch_artifact()

    def fetch_artifact(self):
        path=self.path()
        if path is None:
            self._clear_retry()
            self.status.setText('路径必须是 JSON 数组，例如 ["source"]。')
            return
        self.send('artifact.slice',{'id':self.artifact_id.text().strip(),'path':path,'offset':self.artifact_offset,'limit':8192,'mode':self.artifact_mode.currentData(),'artifact_revision':self.artifact_revision})

    def render_artifact(self,result):
        self.artifact_next=result.get('next_offset');self.artifact_tree.clear()
        items=result.get('items');self.artifact_tree.setVisible(items is not None);self.artifact_text.setVisible(items is None)
        if items is not None:
            for entry in items:
                label=str(entry['path'][-1]);value=json.dumps(entry.get('value'),ensure_ascii=False) if entry.get('inline') else str(entry.get('value_type'))+' · '+str(entry.get('length'))
                item=QTreeWidgetItem([label,value[:500]]);item.setData(0,Qt.ItemDataRole.UserRole,entry['path']);self.artifact_tree.addTopLevelItem(item)
        else:self.artifact_text.setPlainText(result.get('text') if 'text' in result else json.dumps(result.get('value'),ensure_ascii=False,indent=2))
        self.artifact_info.setText(f'偏移 {result.get("offset",0)} / 共 {result.get("total",0)} · {result.get("value_type","")}')
        self.artifact_prev.setEnabled(bool(self.artifact_back));self.artifact_more.setEnabled(self.artifact_next is not None)

    def artifact_dive(self,item,*_):self.artifact_path.setText(json.dumps(item.data(0,Qt.ItemDataRole.UserRole),ensure_ascii=False));self.artifact_reset()

    def artifact_up(self):
        path=self.path()
        if path:self.artifact_path.setText(json.dumps(path[:-1],ensure_ascii=False));self.artifact_reset()

    def artifact_previous(self):
        if self.artifact_back:self.artifact_offset=self.artifact_back.pop();self.fetch_artifact()

    def artifact_next_page(self):
        if self.artifact_next is not None:self.artifact_back.append(self.artifact_offset);self.artifact_offset=self.artifact_next;self.fetch_artifact()

    def stop(self):
        self.closed=True;self.timer.stop();self.debounce.stop();self.pending.clear()
        self._issued.clear()
        self._clear_retry()
        QApplication.instance().removeEventFilter(self)
