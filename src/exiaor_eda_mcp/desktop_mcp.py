"""Read-only generic stdio MCP connection parameters and copyable snippets."""
import json
import subprocess

from PySide6.QtCore import QRegularExpression, Qt
from PySide6.QtGui import QColor, QSyntaxHighlighter
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)
import tomlkit

from .desktop_theme import color as theme_color, local_style
from .codex_config import SERVER, launch_config
from .desktop_chrome import ModePicker


FORMAT_ITEMS = (
    ('json', 'JSON (mcpServers · 通用)'),
    ('claude', 'Claude (Desktop / Code · JSON)'),
    ('google', 'Google (Antigravity / Gemini · JSON)'),
    ('chatgpt', 'ChatGPT / Codex (TOML)'),
    ('cli', '命令行 (CLI)'),
)

FORMAT_HINTS = {
    'json': '适用于 Cursor、Cline、Windsurf 等标准 stdio MCP 客户端；合并写入客户端的 mcpServers 节点。',
    'claude': 'Claude Desktop：%APPDATA%\\Claude\\claude_desktop_config.json；Claude Code：~/.claude.json 或项目 .mcp.json（未含 cwd 以兼容 Desktop）。',
    'google': 'Antigravity：~/.gemini/config/mcp_config.json；Gemini CLI：~/.gemini/settings.json 或 .gemini/settings.json（timeout 单位毫秒）。',
    'chatgpt': 'ChatGPT 桌面端本地 MCP / Codex CLI：~/.codex/config.toml 或项目 .codex/config.toml（网页端仅支持远程 HTTPS MCP，不支持本机 stdio）。',
    'cli': '包含 Claude Code、Google Gemini CLI、ChatGPT / Codex 一键注册命令及通用 stdio 启动命令，请按所用工具复制对应行。',
}


def format_snippets(config: dict) -> dict[str, str]:
    env = {'EXIAOR_EDA_MCP_DATA_DIR': config['env']['EXIAOR_EDA_MCP_DATA_DIR'], 'EXIAOR_EDA_MCP_PORT': config['env']['EXIAOR_EDA_MCP_PORT']}
    args = list(config['args'])
    timeout_ms = int(config['tool_timeout_sec']) * 1000
    json_payload = {
        'mcpServers': {
            SERVER: {
                'command': config['command'],
                'args': args,
                'cwd': config['cwd'],
                'env': env,
            }
        }
    }
    claude_payload = {
        'mcpServers': {
            SERVER: {
                'command': config['command'],
                'args': args,
                'env': env,
            }
        }
    }
    google_payload = {
        'mcpServers': {
            SERVER: {
                'command': config['command'],
                'args': args,
                'cwd': config['cwd'],
                'env': env,
                'timeout': timeout_ms,
            }
        }
    }
    chatgpt_payload = {
        'mcp_servers': {
            SERVER: {
                'command': config['command'],
                'args': args,
                'cwd': config['cwd'],
                'enabled': True,
                'startup_timeout_sec': config['startup_timeout_sec'],
                'tool_timeout_sec': config['tool_timeout_sec'],
                'env': env,
            }
        }
    }
    claude_cli = subprocess.list2cmdline([
        'claude', 'mcp', 'add',
        '--env', f'EXIAOR_EDA_MCP_DATA_DIR={env["EXIAOR_EDA_MCP_DATA_DIR"]}',
        '--env', f'EXIAOR_EDA_MCP_PORT={env["EXIAOR_EDA_MCP_PORT"]}',
        '--transport', 'stdio', SERVER, '--', config['command'], *args,
    ])
    google_cli = subprocess.list2cmdline([
        'gemini', 'mcp', 'add', SERVER,
        '-e', f'EXIAOR_EDA_MCP_DATA_DIR={env["EXIAOR_EDA_MCP_DATA_DIR"]}',
        '-e', f'EXIAOR_EDA_MCP_PORT={env["EXIAOR_EDA_MCP_PORT"]}',
        '--', config['command'], *args,
    ])
    chatgpt_cli = subprocess.list2cmdline([
        'codex', 'mcp', 'add', SERVER,
        '--env', f'EXIAOR_EDA_MCP_DATA_DIR={env["EXIAOR_EDA_MCP_DATA_DIR"]}',
        '--env', f'EXIAOR_EDA_MCP_PORT={env["EXIAOR_EDA_MCP_PORT"]}',
        '--', config['command'], *args,
    ])
    generic_cli = subprocess.list2cmdline([config['command'], *args])
    cli_lines = [
        '# Claude Code CLI（可加 --scope user 写入全局）：',
        claude_cli,
        '',
        '# Google Gemini CLI（可加 --scope user 写入 ~/.gemini/settings.json）：',
        google_cli,
        '',
        '# ChatGPT / OpenAI Codex CLI（写入 ~/.codex/config.toml）：',
        chatgpt_cli,
        '',
        f'# 通用 stdio 启动命令（工作目录：{config["cwd"]}）：',
        generic_cli,
    ]
    return {
        'json': json.dumps(json_payload, ensure_ascii=False, indent=2),
        'claude': json.dumps(claude_payload, ensure_ascii=False, indent=2),
        'google': json.dumps(google_payload, ensure_ascii=False, indent=2),
        'chatgpt': tomlkit.dumps(chatgpt_payload).rstrip(),
        'cli': '\n'.join(cli_lines),
    }


def agent_instructions(fmt: str, snippet: str) -> str:
    """Use only the reviewed snippet. Never interpolate settings, credentials or other profiles."""
    if not snippet:
        return ''
    client = dict(FORMAT_ITEMS)[fmt]
    if fmt == 'cli':
        mode = '识别我的客户端和终端，只选对应的一种注册方式。不要批量执行命令或把 serve 当作注册命令。'
    else:
        mode = '按客户端实际使用的格式合并配置，路径和参数仅作为数据处理。'
    return (
        f'请帮我在当前电脑上为 {client} 接入 EXIAOR EDA MCP（本机 stdio）。\n'
        f'1. {mode}先确认客户端和配置范围，无法确定时先问我。若无法操作本机，请给出手动步骤。\n'
        f'2. 检查程序路径是否存在。先备份已有配置，仅新增或更新 {SERVER}，保留其他服务和无关设置。'
        '遇到同名的其他服务先询问，不要读取连接凭据或输出密钥。\n'
        '3. 校验配置并重新加载 MCP。仅调用 eda_sessions 验证连接，不修改 EDA 工程。'
        '若需我重启客户端或启用官方 CLI，请说明操作。分别报告配置、服务和 EDA 连接的实际状态。\n\n'
        f'本机配置参考（{client}）\n{snippet}'
    )


def format_summary(config: dict) -> str:
    env = config['env']
    return '\n'.join([
        f'服务名称: {SERVER}',
        '传输协议: stdio',
        f'启动命令: {config["command"]}',
        f'启动参数: {json.dumps(config["args"], ensure_ascii=False)}',
        f'工作目录: {config["cwd"]}',
        f'EXIAOR_EDA_MCP_DATA_DIR: {env["EXIAOR_EDA_MCP_DATA_DIR"]}',
        f'EXIAOR_EDA_MCP_PORT: {env["EXIAOR_EDA_MCP_PORT"]}',
        f'建议超时: startup={config["startup_timeout_sec"]}s, tool={config["tool_timeout_sec"]}s',
    ])


class _SnippetColors(QSyntaxHighlighter):
    """Color the read-only preview without adding formatting to copied commands."""
    keys = QRegularExpression(r'"[^"]+"(?=\s*:)|^\s*[\w.-]+(?=\s*=)|^\[.*\]$')
    literals = QRegularExpression(r'(?<=:\s)(?:\d+|true|false)|(?<==\s)(?:\d+|true|false)')

    def highlightBlock(self, text):
        if text.startswith('#'):
            self.setFormat(0, len(text.encode('utf-16-le')) // 2, QColor(theme_color('muted')))
            return
        for pattern, color in ((self.keys, 'accent'), (self.literals, 'warning')):
            matches = pattern.globalMatch(text)
            while matches.hasNext():
                token = matches.next()
                self.setFormat(token.capturedStart(), token.capturedLength(), QColor(theme_color(color)))


class McpConfigPage(QWidget):
    """Display client-agnostic stdio MCP parameters without reading or writing client configs."""

    def __init__(self, settings_provider, launch_provider=launch_config):
        super().__init__()
        self.settings_provider = settings_provider
        self.launch_provider = launch_provider
        self._signature = None
        self._config = None
        self._snippets = {key: '' for key, _ in FORMAT_ITEMS}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        local_style(scroll, 'QScrollArea, QScrollArea > QWidget > QWidget { background: $canvas; }')
        outer.addWidget(scroll)
        content = QWidget()
        scroll.setWidget(content)
        layout = self.panels = QBoxLayout(QBoxLayout.Direction.LeftToRight, content)
        layout.setContentsMargins(0, 0, 1, 2)
        layout.setSpacing(14)

        params_card = QFrame()
        params_card.setObjectName('card')
        params_box = QVBoxLayout(params_card)
        params_box.setContentsMargins(18, 16, 18, 16)
        params_box.setSpacing(11)

        title_row = QHBoxLayout()
        heading = QLabel('连接参数')
        heading.setObjectName('cardTitle')
        title_row.addWidget(heading, 1)
        self.copy_summary_button = QPushButton('复制参数摘要')
        self.copy_summary_button.clicked.connect(self._copy_summary)
        title_row.addWidget(self.copy_summary_button)
        params_box.addLayout(title_row)

        note = QLabel('多个客户端可共用本机后台。此页仅读取启动参数。')
        note.setObjectName('muted')
        note.setWordWrap(True)
        params_box.addWidget(note)

        self.fields: dict[str, QLineEdit] = {}
        self.copy_buttons: dict[str, QPushButton] = {}

        def make_field(key: str, title: str, tip: str):
            key_label = QLabel(title)
            key_label.setObjectName('infoKey')
            field = QLineEdit()
            field.setReadOnly(True)
            local_style(field, """
                QLineEdit { background:$inset; border:1px solid $border; color:$heading;
                            padding:4px 9px; font-family:'Cascadia Mono', Consolas; font-size:13px; }
                QLineEdit:focus { border-color:$accent; background:$entry; }
            """)
            field.setToolTip(tip)
            field.setAccessibleName(title)
            copy_btn = QPushButton('复制')
            copy_btn.setObjectName('inlineAction')
            copy_btn.setFixedWidth(54)
            copy_btn.setToolTip(f'复制「{title}」')
            copy_btn.setAccessibleName('复制' + title)
            copy_btn.clicked.connect(lambda _=False, k=key, t=title: self._copy_field(k, t))
            self.fields[key] = field
            self.copy_buttons[key] = copy_btn
            row = QHBoxLayout()
            row.addWidget(field, 1)
            row.addWidget(copy_btn)
            group = QVBoxLayout()
            group.setSpacing(5)
            group.addWidget(key_label)
            group.addLayout(row)
            return group

        basics = QHBoxLayout()
        basics.setSpacing(12)
        basics.addLayout(make_field('server', '服务标识', 'EXIAOR EDA MCP 在客户端配置中的固定标识'), 1)
        basics.addLayout(make_field('transport', '传输协议', '标准输入输出传输模式'), 1)
        params_box.addLayout(basics)
        for spec in (
            ('command', '启动命令 (command)', '可执行程序完整路径'),
            ('args', '启动参数 (args)', '传给启动命令的参数数组（JSON 格式）'),
            ('cwd', '工作目录 (cwd)', '运行进程的工作目录'),
            ('data_dir', '环境变量 EXIAOR_EDA_MCP_DATA_DIR', '本机 EXIAOR EDA 数据与连接目录（客户端自动读取本地凭据）'),
            ('port', '环境变量 EXIAOR_EDA_MCP_PORT', '本机 EXIAOR EDA 后台服务端口'),
            ('timeouts', '建议超时时间', '大原理图网表、DRC 或封装导出建议保留较长超时'),
        ):
            params_box.addLayout(make_field(*spec))
        params_box.addStretch()
        layout.addWidget(params_card, 9)

        snippet_card = QFrame()
        snippet_card.setObjectName('card')
        snippet_box = QVBoxLayout(snippet_card)
        snippet_box.setContentsMargins(18, 14, 18, 14)
        snippet_box.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        snippet_title = QLabel('配置预览')
        snippet_title.setObjectName('cardTitle')
        top_row.addWidget(snippet_title)
        top_row.addStretch()
        self.format_combo = ModePicker()
        for key, label in FORMAT_ITEMS:
            self.format_combo.addItem(label, key)
        self.format_combo.setAccessibleName('配置片段格式')
        self.format_combo.currentIndexChanged.connect(self._render_snippet)
        self.copy_snippet_button = QPushButton('复制当前片段')
        self.copy_snippet_button.setObjectName('inlineAction')
        self.copy_snippet_button.clicked.connect(self._copy_snippet)
        top_row.addWidget(self.copy_snippet_button)
        snippet_box.addLayout(top_row)
        snippet_box.addWidget(self.format_combo)

        self.format_hint = QLabel(FORMAT_HINTS['json'])
        self.format_hint.setObjectName('muted')
        self.format_hint.setWordWrap(True)
        snippet_box.addWidget(self.format_hint)

        self.snippet_text = QPlainTextEdit()
        self.snippet_text.setReadOnly(True)
        local_style(self.snippet_text, """
            QPlainTextEdit { background:$inset; color:$heading; border:1px solid $border;
                border-radius:8px; padding:10px; font-family:'Cascadia Mono', Consolas;
                font-size:13px; selection-background-color:$selection; selection-color:$heading; }
            QPlainTextEdit:focus { border-color:$accent; }
        """)
        self._colors = _SnippetColors(self.snippet_text.document())
        self.snippet_text.setPlaceholderText('连接参数可用后，将在这里显示配置。')
        self.snippet_text.setMinimumHeight(146)
        self.snippet_text.setAccessibleName('MCP 配置片段')
        snippet_box.addWidget(self.snippet_text, 3)

        agent_row = QHBoxLayout()
        agent_heading = QLabel('让 AI 帮你配置')
        agent_heading.setObjectName('cardTitle')
        agent_row.addWidget(agent_heading, 1)
        self.copy_agent_button = QPushButton('复制给 AI')
        self.copy_agent_button.setObjectName('primary')
        self.copy_agent_button.setToolTip('复制完整说明和所选配置，仅写入剪贴板')
        self.copy_agent_button.clicked.connect(self._copy_agent)
        agent_row.addWidget(self.copy_agent_button)
        snippet_box.addLayout(agent_row)
        hint = QLabel('粘贴到能操作这台电脑的 Agent。内容含本机路径和端口，请先核对。')
        hint.setObjectName('muted')
        hint.setWordWrap(True)
        snippet_box.addWidget(hint)
        self.agent_text = QPlainTextEdit()
        self.agent_text.setAccessibleName('AI 配置说明和本机配置')
        self.agent_text.setReadOnly(True)
        self.agent_text.setMinimumHeight(116)
        local_style(self.agent_text, """
            QPlainTextEdit { background:$accentTile; color:$accentText; border:1px solid $accentLine;
                             border-radius:8px; padding:9px 11px; font-size:13px; }
            QPlainTextEdit:focus { border-color:$accent; background:$entry; }
        """)
        snippet_box.addWidget(self.agent_text, 2)

        self.feedback = QLabel()
        self.feedback.setObjectName('muted')
        self.feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.feedback.setWordWrap(True)
        snippet_box.addWidget(self.feedback)
        layout.addWidget(snippet_card, 11)

        self.refresh_info()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        wide = event.size().width() >= 890
        self.panels.setDirection(QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom)

    def refresh_info(self):
        try:
            settings = self.settings_provider()
            config = self.launch_provider(settings)
        except Exception as error:
            self._signature = None
            self._config = None
            self._snippets = {key: '' for key, _ in FORMAT_ITEMS}
            for field in self.fields.values():
                field.clear()
            for btn in self.copy_buttons.values():
                btn.setEnabled(False)
            self.copy_agent_button.setEnabled(False)
            self.agent_text.clear()
            self.copy_snippet_button.setEnabled(False)
            self.copy_summary_button.setEnabled(False)
            self.snippet_text.setPlainText('')
            self.feedback.setText(f'无法生成连接参数：{error}')
            return

        signature = (
            config['command'],
            tuple(config['args']),
            config['cwd'],
            config['env']['EXIAOR_EDA_MCP_DATA_DIR'],
            config['env']['EXIAOR_EDA_MCP_PORT'],
            config['startup_timeout_sec'],
            config['tool_timeout_sec'],
        )
        if signature == self._signature:
            return
        self._signature = signature
        self._config = config
        self._snippets = format_snippets(config)

        values = {
            'server': SERVER,
            'transport': 'stdio',
            'command': config['command'],
            'args': json.dumps(config['args'], ensure_ascii=False),
            'cwd': config['cwd'],
            'data_dir': config['env']['EXIAOR_EDA_MCP_DATA_DIR'],
            'port': config['env']['EXIAOR_EDA_MCP_PORT'],
            'timeouts': f"启动 {config['startup_timeout_sec']}s / 工具 {config['tool_timeout_sec']}s",
        }
        for key, value in values.items():
            self.fields[key].setText(value)
            self.fields[key].setCursorPosition(0)
            self.copy_buttons[key].setEnabled(True)
        self.copy_agent_button.setEnabled(True)
        self.copy_snippet_button.setEnabled(True)
        self.copy_summary_button.setEnabled(True)
        self.feedback.setText('手动配置可复制上方片段，保存后重新加载 MCP。')
        self._render_snippet()

    def _render_snippet(self, *_):
        fmt = self.format_combo.currentData() or 'json'
        self.format_hint.setText(FORMAT_HINTS.get(fmt, ''))
        snippet = self._snippets.get(fmt, '')
        self.snippet_text.setPlainText(snippet)
        self.agent_text.setPlainText(agent_instructions(fmt, snippet))

    def _copy_agent(self):
        text = self.agent_text.toPlainText()
        if not text or not self._config:
            return
        QApplication.clipboard().setText(text)
        self.feedback.setText('已复制 AI 配置说明和当前片段。请粘贴给可信的本机 Agent。')

    def _copy_field(self, key: str, title: str):
        value = self.fields[key].text()
        if not value:
            return
        QApplication.clipboard().setText(value)
        self.feedback.setText(f'已复制「{title}」到剪贴板。')

    def _copy_snippet(self):
        text = self.snippet_text.toPlainText()
        if not text:
            return
        QApplication.clipboard().setText(text)
        self.feedback.setText(f'已复制 {self.format_combo.currentText()} 配置片段到剪贴板。')

    def _copy_summary(self):
        if not self._config:
            return
        QApplication.clipboard().setText(format_summary(self._config))
        self.feedback.setText('已复制全部 MCP 参数摘要到剪贴板。')
