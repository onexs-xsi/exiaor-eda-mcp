"""Canvas-first controls for the Board Lab. No controller here writes to EDA."""
from PySide6.QtCore import QEvent, QObject, QSize, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget, QToolButton, QMenu,
)

from .desktop_widgets import button, label, native_icon


def action(text, icon, handler, *, toggle=False):
    item = button(text, handler, name="boardAction")
    item.setIcon(native_icon(icon, "#c0dded"))
    item.setIconSize(QSize(18, 18))
    item.setAccessibleName(text)
    item.setCursor(Qt.CursorShape.PointingHandCursor)
    item.setCheckable(toggle)
    return item


def bar(name):
    frame = QFrame()
    frame.setObjectName(name)
    row = QHBoxLayout(frame)
    row.setContentsMargins(10, 6, 10, 6)
    row.setSpacing(4)
    return frame, row


class BoardWorkspace(QObject):
    def __init__(self, page, outer):
        super().__init__(page)
        self.page = page
        self.s = s = page.studio
        self.drawer = None
        self.widths = {}
        self.splitter = s.splitter
        self.splitter.splitterMoved.connect(self._remember_width)
        self.header, row = bar("boardBar")
        outer.addWidget(self.header)
        outer.addWidget(self.splitter, 1)
        outer.addWidget(s.panel)
        self.footer, status = bar("boardStatus")
        status.setContentsMargins(14, 3, 10, 3)
        outer.addWidget(self.footer)
        self.buttons = {}
        for key, name, icon in (("mirrors", "设计", "folder"), ("layers", "图层", "layers"),
                                ("place", "摆放", "grid"), ("route", "布线", "route"),
                                ("inspect", "检查", "sliders"), ("experiment", "实验", "flask")):
            self.buttons[key] = action(name, icon, lambda checked=False, k=key: self.toggle_drawer(k), toggle=True)
        row.addWidget(self.buttons["mirrors"])
        row.addWidget(self.buttons['place'])
        row.addWidget(self.buttons['route'])
        row.addWidget(self.buttons["layers"])
        row.addWidget(s.identity, 1)
        s.tool.setIcon(native_icon("pointer", "#c0dded"))
        s.view.setIcon(native_icon("grid", "#c0dded"))
        s.tool.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        s.view.setToolTip("视图、网格与吸附")
        s.identity.installEventFilter(self)
        page.measure_button.setIcon(native_icon("measure", "#c0dded"))
        page.measure_button.setObjectName("boardAction")
        s.search.setMinimumWidth(92)
        s.search.setMaximumWidth(280)
        s.search.setPlaceholderText("位号、网络或坐标")
        s.search.setToolTip("输入位号、焊盘、网络或 X,Y 坐标，按回车定位")
        self.tools = [s.tool, page.measure_button, s.view, s.search]
        for widget in self.tools:
            row.addWidget(widget, 1 if widget == s.search else 0)
        row.addSpacing(6)
        row.addWidget(self.buttons["inspect"])
        row.addWidget(self.buttons["experiment"])
        row.addWidget(s.more)
        self.focus = action("专注", "focus", s.focus_canvas, toggle=True)
        self.focus.setToolTip("专注画板  F11")
        self.focus.setText("")
        row.addWidget(self.focus)
        self.shortcut = QShortcut(QKeySequence("F11"), page)
        self.shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.shortcut.activated.connect(s.focus_canvas)

        for widget in (page.feedback, page.measurement):
            widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            status.addWidget(widget, 1)
        self.status = QToolButton()
        self.status.setObjectName("boardAction")
        self.status.setAccessibleName("后台、EDA 窗口、原板与写回状态")
        self.status.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.status.setMenu(QMenu(self.status))
        self.status.menu().aboutToShow.connect(self.status_details)
        status.addWidget(self.status)
        self.timeline = action("时间线", "route", lambda: self._toggle_bottom(s.history_tab, s.open_history))
        self.monitor = action("运行监测", "pulse", lambda: self._toggle_bottom(s.resource_tab, s.resources))
        status.addWidget(self.timeline)
        status.addWidget(self.monitor)
        self.zoom = [page.out_button, page.in_button, page.fit_button]
        for item, icon, key in zip(self.zoom, ("minus", "plus", "fit"), ("−", "+", "0")):
            item.setAccessibleName(item.text())
            item.setToolTip(f"{item.text()}  ({key})")
            item.setText("")
            item.setIcon(native_icon(icon, "#c0dded"))
            item.setObjectName("boardAction")
            status.addWidget(item)
        close = button("收起", self.close_panel, name="linkAction")
        close.setAccessibleName("收起工作面板")
        s.panel.setCornerWidget(close)
        s.panel.setUsesScrollButtons(True)
        s.panel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self._add_close(s.source.widget(0))
        self._add_close(s.source.widget(1))
        self._add_close(s.inspector)
        self.metrics = QWidget()
        grid = QGridLayout(self.metrics)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        for key, r, c, span in (("net", 0, 0, 2), ("open", 0, 2, 1), ("weak", 1, 0, 1),
                                ("drc", 1, 1, 1), ("rules", 1, 2, 1)):
            tile = s.tiles[key]
            tile.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            grid.addWidget(tile, r, c, 1, span)
        s.inspector.layout().insertWidget(2, self.metrics)
        s.old_tabs.currentChanged.connect(self._tab_changed)
        s.more.menu().insertAction(s.more.menu().actions()[0], self._keyboard_action())
        self._start_screen()
        self.open_drawer(None)
        page.installEventFilter(self)
        page.canvas.viewport().installEventFilter(self)

    def _keyboard_action(self):
        from PySide6.QtGui import QAction
        item = QAction('键盘布局…', self)
        item.triggered.connect(self.open_keyboard)
        return item

    def open_keyboard(self):
        from .desktop_keyboard import open_keyboard
        open_keyboard(self.page)

    def _start_screen(self):
        p = self.page
        viewport = p.canvas.viewport()
        self.start = QWidget(viewport)
        self.start.setObjectName("boardStart")
        content = QVBoxLayout(self.start)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        self.title = label("开始 PCB 设计", "boardWelcome")
        self.hint = label("选择 PCB，按规则摆放器件、连接网络，预览后保存方案。", "boardHint")
        for item in (self.title, self.hint):
            item.setAlignment(Qt.AlignmentFlag.AlignCenter)
            content.addWidget(item)
            content.addSpacing(8)
        content.addSpacing(12)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.saved = button("打开设计", lambda: self.pick(False), name="boardSecondary")
        self.saved.setIcon(native_icon("folder", "#c0dded"))
        self.capture = button("新建设计", lambda: self.pick(True), name="boardPrimary")
        self.capture.setIcon(native_icon("chip", "#0e3640"))
        for item in (self.capture, self.saved):
            item.setFixedSize(136, 40)
            actions.addWidget(item)
        content.addLayout(actions)
        content.addSpacing(12)
        self.keyboard = button("键盘设计 · 打开机械样板…", self.open_keyboard, name="boardSecondary")
        self.keyboard.setFixedSize(282, 36)
        content.addWidget(self.keyboard, 0, Qt.AlignmentFlag.AlignHCenter)
        self.recent = button("", self._open_recent, name="boardRecent")
        self.recent.setFixedSize(282, 52)
        content.addSpacing(5)
        content.addWidget(self.recent, 0, Qt.AlignmentFlag.AlignHCenter)
        self.exit_focus = action("退出专注", "focus", self.toggle_focus)
        self.exit_focus.setParent(viewport)
        self.exit_focus.setObjectName("boardExit")
        self.exit_focus.setToolTip("退出专注  F11")
        self.exit_focus.hide()

    def _position(self):
        view = self.page.canvas.viewport()
        width, height = view.width(), view.height()
        compact = height < 350 or width < 360
        self.hint.setVisible(not compact)
        self.start.setFixedWidth(min(360, max(280, width - 12)))
        self.start.adjustSize()
        y = height // 2 + (0 if compact else 4)
        top = y - (self.start.height() // 2 if compact else 0)
        self.start.move((width - self.start.width()) // 2, max(0, min(top, height - self.start.height() - 4)))
        self.exit_focus.adjustSize()
        self.exit_focus.move(width - self.exit_focus.width() - 14, 12)

    def _add_close(self, pane):
        layout = pane.layout()
        title = layout.takeAt(0).widget()
        header = QHBoxLayout()
        header.addWidget(title, 1)
        close = button("×", lambda: self.open_drawer(None), name="boardClose")
        close.setAccessibleName("关闭侧栏")
        close.setToolTip("关闭侧栏")
        close.setFixedSize(26, 26)
        header.addWidget(close)
        layout.insertLayout(0, header)

    def pick(self, capture):
        self.open_drawer("mirrors")
        self.page.mirror_tabs.setCurrentIndex(int(capture))
        target = self.page.source_stack.currentWidget() if capture else self.page.saved_list
        target.setFocus()

    def _identity(self):
        identity = self.s.identity
        full = identity.toolTip().partition("\n")[0]
        if identity.width() < 210:
            full = full.partition("   ›   ")[0]
        identity.setText(identity.fontMetrics().elidedText(
            full, Qt.TextElideMode.ElideRight, max(0, identity.contentsRect().width() - 4)))

    def _open_recent(self):
        mirror = self.recent.property("mirrorId")
        self.page.saved_list.select_id(mirror)
        if mirror and self.page.saved_list.selected() == mirror:
            self.page._open_selected()

    def sync(self, available):
        p, s = self.page, self.s
        loaded = p.canvas.loaded
        self._identity()
        s.versions.menuAction().setVisible(loaded)
        s.review_menu.menuAction().setVisible(loaded)
        self.start.setVisible(not p._header and not p._pending)
        for w in (self.saved, self.capture):
            w.setEnabled(available)
        first = p.saved_list.item(0)
        key = first.data(Qt.ItemDataRole.UserRole) if first else None
        self.recent.setVisible(bool(key))
        self.recent.setEnabled(available)
        self.recent.setProperty("mirrorId", key)
        if key:
            from .desktop_board_library import design_version
            design = p.design_rows[key]
            version = design_version(design)
            name = first.text().splitlines()[0]
            elided = self.recent.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, 188)
            version = self.recent.fontMetrics().elidedText(version, Qt.TextElideMode.ElideRight, 128)
            self.recent.setText(f"继续设计  ·  {version}    →\n{elided}".replace('&','&&'))
            self.recent.setToolTip(first.toolTip())
        for w in (*self.tools, *self.zoom, self.timeline, p.measurement,
                  self.buttons['place'], self.buttons['route'], self.buttons["layers"], self.buttons["inspect"], self.buttons["experiment"], self.focus):
            w.setVisible(loaded)
        if not p._header:
            if s.focused:
                self.toggle_focus()
            if self.drawer not in (None, "mirrors"):
                self.open_drawer(None)
            if s.panel.currentWidget() is not s.resource_tab:
                self.close_panel()
        self._position()

    def show_status(self, state):
        items = ('后台在线' if state['backend'] else '后台断开',
                 'EDA 可见' if state['window_visible'] else 'EDA 未确认',
                 state['target'] if state['target_available'] else '目标' + state['target'],
                 '可提交' if state['can_submit'] else '暂缓提交')
        self.status.setText('  '.join(items))
        lines = ['本地后台  ' + ('可用' if state['backend'] else '断开，保留已载入画板'),
                 'EDA 窗口  ' + ('可见' if state['window_visible'] else '未确认'),
                 '原板目标  ' + state['target'], '写回审批  ' + state['reason']]
        self.status.setToolTip('\n'.join(lines))
        self.status.setAccessibleDescription(self.status.toolTip())

    def status_details(self):
        menu = self.status.menu()
        menu.clear()
        for line in self.status.toolTip().splitlines():
            menu.addAction(line).setEnabled(False)
        p = self.page
        timings = {**p._header.get('timing',{}), **p.load_timing, **p.canvas.load_stats}
        if p._header:
            menu.addSeparator()
            for key,title in (('capture_ms','宿主采集'), ('geometry_ms','其中几何批读'), ('decode_ms','原板解析'),
                              ('header_ms','读取设计信息'),('pages_ms','本地分页或缓存'),('draw_ms','Qt 图元创建'),
                              ('paint_ms','Qt 至首次完整绘制'), ('first_feedback_ms','首次加载提示'),
                              ('total_ms','选板至可操作')):
                if key in timings:
                    menu.addAction(f"{title}   {timings[key]:,.1f} ms").setEnabled(False)
            if 'pages' in timings:
                source = '本地设计缓存' if timings['cache_hit'] else f"{timings['pages']} 页"
                menu.addAction(f"{source} · {timings['payload_bytes']:,} 字节").setEnabled(False)
            if 'geometry_batches' in timings:
                menu.addAction(f"几何 {timings['geometry_batches']} 批 · {timings['geometry_bytes']:,} 字节").setEnabled(False)
        if p.task_history:
            menu.addSeparator()
            menu.addAction('先前任务回执 · 未应用到当前画板').setEnabled(False)
            for r in reversed(list(p.task_history)[-8:]):
                target = (r.get('mirror_id') or '—')[:8] + ' / ' + (r.get('branch_id') or '源板')[:8]
                entry = menu.addAction(f"{target}   {r['operation']}   {r['state']}")
                entry.setToolTip(r.get('id') or '')
                entry.setEnabled(False)

    def _remember_width(self, *_):
        if self.drawer:
            idx = 0 if self.drawer in ("layers", "mirrors") else 2
            self.widths[idx] = self.splitter.sizes()[idx]

    def _size_drawer(self):
        width = self.page.width()
        if self.drawer in ("layers", "mirrors"):
            left = self.widths.get(0, min(308, max(248, round(width * .20))))
            self.splitter.setSizes([left, max(300, width - left - 5), 0])
        elif self.drawer:
            right = self.widths.get(2, min(460, max(328, round(width * .235))))
            self.splitter.setSizes([0, max(300, width - right - 5), right])
            self.page._elide_title()

    def toggle_drawer(self, key):
        self.open_drawer(None if key == self.drawer else key)

    def open_drawer(self, key):
        p, s = self.page, self.s
        if s.focused:
            self.toggle_focus()
        if key and p.height() < 720:
            self.close_panel()
        if key == 'mirrors' and p.canvas.loaded and p.connected and not p._pending and self.drawer != key:
            p.refresh_mirrors()
        self.drawer = "experiment" if key == "runs" else key
        s.source.setVisible(key in ("mirrors", "layers"))
        designing = key in ('place', 'route')
        s.inspector.setVisible(designing or key in ("inspect", "experiment", "runs"))
        p.rule_panel.setVisible(designing)
        s.old_tabs.setVisible(not designing)
        self.metrics.setVisible(not designing and s.old_tabs.currentIndex() in (0,1))
        if designing:
            p.rule_panel.open_mode(key)
        elif p.rule_panel.kind:
            p.rule_panel.kind = None
            p.rule_panel.clear()
        if key in ("mirrors", "layers"):
            s.source.setCurrentIndex(int(key == "layers"))
        elif key and not designing:
            s.old_tabs.setCurrentIndex({"inspect": 0, "experiment": 2, "runs": 4}[key])
        self._size_drawer()
        self._sync_buttons()
        if not key:
            p.canvas.setFocus()

    def _tab_changed(self, index):
        if self.drawer in ('place', 'route'):
            return
        self.metrics.setVisible(index in (0, 1))
        if not self.s.inspector.isHidden():
            self.drawer = "experiment" if index in (2, 4) else "inspect"
            self._sync_buttons()

    def _sync_buttons(self):
        for key, w in self.buttons.items():
            w.setChecked(self.drawer == key)

    def _toggle_bottom(self, tab, callback):
        if not self.s.panel.isHidden() and self.s.panel.currentWidget() is tab:
            self.close_panel()
        else:
            callback()

    def show_panel(self, tab):
        if self.s.focused:
            self.toggle_focus()
        if self.page.height() < 720:
            self.open_drawer(None)
        self.s.panel.setCurrentWidget(tab)
        self.s.panel.show()
        self.s.refresh_resource_timer()

    def close_panel(self):
        self.s.panel.hide()
        self.s.refresh_resource_timer()

    def toggle_focus(self):
        s = self.s
        if not s.focused and not self.page.canvas.loaded:
            self.focus.setChecked(False)
            return
        s.focused = not s.focused
        self.focus.setChecked(s.focused)
        self.header.setVisible(not s.focused)
        self.footer.setVisible(not s.focused)
        self.exit_focus.setVisible(s.focused)
        if s.focused:
            self._previous = [w for w in (s.source, s.inspector, s.panel) if not w.isHidden()]
            for widget in self._previous:
                widget.hide()
        else:
            for widget in self._previous:
                widget.show()
            self._size_drawer()
        s.refresh_resource_timer()
        self.page.canvas.setFocus()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize:
            if obj is self.s.identity:
                self._identity()
            elif obj is self.page:
                compact = event.size().width() < 1000
                self.s.search.setMinimumWidth(62 if compact else 92)
                for key in ('layers','inspect','experiment'):
                    w = self.buttons[key]
                    w.setToolTip(w.accessibleName())
                    w.setText('' if compact else w.accessibleName())
                self.s.search.setPlaceholderText("定位" if compact else "位号、网络或坐标")
                self.s.view.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly if compact
                                               else Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                if not self.s.focused:
                    if self.drawer and event.size().height() < 720:
                        self.close_panel()
                    self._size_drawer()
            else:
                self._position()
        return super().eventFilter(obj, event)
