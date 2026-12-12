"""Local troubleshooting and a reviewable, single-incident diagnostic log."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import re
import platform
from pathlib import Path
import sqlite3
from typing import NamedTuple

from . import __version__
from .desktop_log_details import error_text
from .history import History
from .incident_content import _mask

MAX_LOG = 128 * 1024


class Diagnosis(NamedTuple):
    component: str
    code: str
    reason: str
    action: str


def diagnose(operation, error, eda_version=''):
    text = str(error).lower()
    op = str(operation or '')
    def has(*signs):
        return any(s in text for s in signs)
    if has('exclusive_editor_control', 'hold a valid lease'):
        return Diagnosis('desktop', 'conflict', '关闭图页需要有效占用和暂停手动编辑的确认。',
                         '请先占用此图纸，保存修改，再点击关闭并确认暂停编辑。')
    if has('no longer connected', 'session disconnected', '会话已断开', '实例已断开'):
        return Diagnosis('plugin', 'unavailable', '原 EDA 会话已断开，当前在线的可能是另一个窗口。',
                         '请重新发现工程并核对图纸，再继续操作。')
    if has('允许外部交互', 'external interaction'):
        return Diagnosis('plugin', 'permission', '插件未取得外部交互权限。',
                         '请在扩展管理器的「已安装 → EXIAOR EDA Link → 配置」中检查权限。')
    if has('min_shell_version', 'shell too old', '外壳不兼容', '外壳版本过低'):
        return Diagnosis('plugin', 'dependency', '插件外壳与当前运行代码不兼容。',
                         '请在更新中心核对最低外壳要求，再导入发布包中的 .eext。')
    if has('unsupported eda', 'unsupported editor', 'unsupported host', 'eda 版本', 'eda版本',
           'eda version', 'editor version', 'host version', 'api not available', 'is not a function', 'api unavailable'):
        version = '（检测到 ' + eda_version + '）' if eda_version else ''
        return Diagnosis('plugin', 'dependency', '当前 EDA 可能不支持所需接口' + version + '。',
                         '请核对专业版客户端与扩展的兼容要求，更新后重新打开工程。')
    if has('127.0.0.1', 'localhost', 'connectionrefused', '10061', '本机服务未启动', '后台已停止') and not op.startswith('github.'):
        return Diagnosis('backend', 'unavailable', '工作台未能连接本机后台。',
                         '请在「连接设置」核对服务状态和端口，必要时启动后台。')
    if has('getaddrinfo', 'gaierror', 'dns', 'name resolution', 'network is unreachable',
           'certificate_verify_failed', 'connectionreset', '网络不可用', '网络异常', '代理连接', 'http 502', 'http 503',
           'http 504') or (op.startswith('github.') and has('timeout', 'timed out', '超时', 'connection')):
        return Diagnosis('updater' if op.startswith('github.') else 'backend', 'network',
                         '远程服务暂时不可达，可能与网络、代理或服务器状态有关。', '请检查网络与代理设置，稍后重试。')
    if has('timeout', 'timed out', '超时', '仍未返回'):
        return Diagnosis('backend', 'timeout', '等待响应超时，操作结果仍需核实。',
                         '请检查 EDA 是否有弹窗。写入操作先核对图纸和任务记录，避免重复执行。')
    if has('permissionerror', 'permission denied', 'access is denied', '拒绝访问', '没有权限'):
        return Diagnosis('desktop', 'permission', '当前操作缺少访问权限。', '请检查文件占用、目录写入权限和插件授权。')
    if has('lease', 'coordinationbusy', '占用中', '被占用', '正在执行'):
        return Diagnosis('backend', 'busy', '目标图纸或编辑器正在使用中。', '请在「协作与任务」查看占用者，等待操作结束。')
    if has('stale', 'fingerprint', '指纹', '已变化'):
        return Diagnosis('backend', 'conflict', '工程状态可能已变化。', '请刷新图纸并重新生成操作计划。')
    return Diagnosis('mcp' if op.startswith('eda_') else 'desktop', 'unknown',
                     '暂时无法确定原因。', '请在「运行日志」核对失败阶段和操作结果。')


def _version(value):
    match = re.fullmatch(r'v?(\d{1,6}\.\d{1,6}\.\d{1,6})(?:\.\d{1,6})?', str(value))
    return match[1] if match else ''


def versions(state, session=None):
    sessions = state.get('sessions') or []
    if isinstance(sessions, dict):
        sessions = sessions.get('items', [])
    online = [r for r in sessions if isinstance(r, dict) and r.get('connected', True)
              and (not session or session in (r.get('id'), r.get('session'), r.get('session_id')))]
    peer = online[0] if len(online) == 1 else {}
    return {'工作台': __version__, '随包 MCP': __version__, '本机后台': _version((state.get('service') or {}).get('version')),
            'EDA 客户端': _version(peer.get('eda_version')),
            '插件外壳': _version(peer.get('shell_version')),
            '插件运行代码': _version(peer.get('runtime_version') or peer.get('version'))}


def reproduction_context(peer, parameters, *, connections):
    # Only bounded facts from a known schema, never caller strings, IDs or payloads.
    document = peer.get('document')
    if not isinstance(document, dict):
        document = {}
    kind = {'1':'原理图页', '3':'PCB', '26':'拼板', '15':'3D 预览', '-1':'起始页'}.get(str(document.get('type')), '未知')
    target = '未指定'
    if parameters.get('document_id'):
        target = '未知'
        if document.get('id'):
            target = '当前图纸' if (parameters['document_id'] == document['id'] and
                              parameters.get('project_id', document.get('project_id')) == document.get('project_id')) else '其他图纸'
    parts = [f'在线实例 {connections}', f'活动页 {kind}', f'目标 {target}',
             '工程已打开' if document.get('project_id') else '未确认工程',
             '有待确认写入' if peer.get('unsettled_write') else '']
    for key, title in (('exclusive_editor_control','独占编辑确认'), ('include_projects','读取工程'),
                       ('load_more','继续加载'), ('refresh','刷新'), ('dry_run','试运行')):
        if type(parameters.get(key)) is bool:
            parts.append(title + ('开启' if parameters[key] else '关闭'))
    for key, title in (('steps','步骤'), ('items','对象'), ('operations','操作'), ('args','参数')):
        if isinstance(parameters.get(key), list):
            parts.append(f'{title}数 {len(parameters[key])}')
    return ' · '.join(filter(None, parts))


def failure_location(error):
    root = Path(__file__).parent
    frames = []
    tb = error.__traceback__
    while tb:
        code = tb.tb_frame.f_code
        if Path(code.co_filename).is_relative_to(root) and tb.tb_frame.f_globals.get('__name__', '').startswith('exiaor_eda_mcp.'):
            frames.append(f'{Path(code.co_filename).stem}.{code.co_name} 行 {tb.tb_lineno}')
        tb = tb.tb_next
    return ' → '.join(frames[-6:])


def snapshot(operation, error, state, *, row=None, diagnostics=None, session=None, trace_id=None, parameters=None):
    row = row or {}
    session = session or row.get('session') or row.get('session_id')
    info = versions(state, session)
    online = state.get('sessions') or []
    if isinstance(online, dict):
        online = online.get('items', [])
    online = [s for s in online if isinstance(s, dict) and s.get('connected', True)]
    peers = [s for s in online if not session or session in (s.get('id'), s.get('session'), s.get('session_id'))]
    current = reproduction_context(peers[0] if len(peers) == 1 else {}, parameters or {}, connections=len(online))
    issue = diagnose(operation, error, info['EDA 客户端'])
    return dict(context=current, operation=operation or 'unknown', message=str(error), issue=issue, versions=info,
                at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                trace=trace_id or row.get('trace_id'), row=row, diagnostics=diagnostics or {})


def redact(value):
    # Only diagnostics, never parameter values, project IDs, payloads or paths.
    value = re.sub(r'[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]', ' ', value.replace('\r', ''))
    value = re.sub(r'(?i)\b(?:https?|wss?|file)://\S+|(?<!\w)/(?:[^/\s]+/)+[^\s]*', '[地址已隐藏]', value)
    value = re.sub(r'(?i)\b(?:project|document|session|instance|client|user|device|task|job)[_ -]?(?:id|name|uuid)\b["\x27]?\s*[:=]\s*(?:"[^"]*"|\S+)', '[标识已隐藏]', value)
    value = re.sub(r'\b[\da-fA-F]{8}-(?:[\da-fA-F]{4}-){3}[\da-fA-F]{12}\b|(?<!\d)\d{6}(?!\d)', '[已隐藏]', value)
    return _mask(value)


def validate_log(text):
    if (type(text) is not str or not text.strip() or len(text.encode('utf8', 'replace')) > MAX_LOG
            or redact(text) != text):
        raise ValueError('请检查本次报错日志，或取消附带日志后重试。')
    return text


def render_log(directory, event):
    """Read this trace across all UI pages. A missing trace never selects a different call."""
    issue = event['issue']
    fields = ('started', 'finished', 'time', 'stage', 'operation', 'tool_name', 'api_path',
              'state', 'level', 'elapsed_ms', 'result_state', 'error_type', 'error_code',
              'response_bytes', 'raw_response_bytes', 'native_stage', 'failure_location')
    lines = [f"记录时间 {event['at']}  ·  {event['operation']}",
             f"组件 {issue.component}  ·  分类 {issue.code}",
             f'初步判断  {issue.reason}{issue.action}',
             '  ·  '.join(f"{key} {v or '未获取'}" for key,v in event['versions'].items()),
             f'反馈环境  {platform.system()} {platform.release()} · {platform.machine()}',
             '反馈时状态  ' + event.get('context', '未知'),
             '错误详情', event['message'], '调用记录与执行阶段']
    clues = []
    failures = []
    numbering = {}
    def index(key):
        return numbering.setdefault(key, len(numbering) + 1)
    def format_record(row):
        data = {k:row[k] for k in fields if isinstance(row.get(k), (str, int, float))}
        if row.get('id'):
            data['序号'] = index(row['id'])
        if row.get('parent_id'):
            data['上级'] = index(row['parent_id'])
        if row.get('state') in ('failed', 'interrupted', 'cancelled', 'timeout'):
            failures.append((str(row.get('finished') or '~'), f"{row.get('stage') or '调用'} · {row.get('operation') or event['operation']}"))
        if row.get('stage') == 'request' and isinstance(row.get('reproduction'), str):
            clue = f"{row.get('operation')} · {row['reproduction']}"
            if clue not in clues and len(clues) < 6:
                clues.append(clue)
        detail = error_text(row)
        if detail:
            data['error'] = detail
        return json.dumps(data, ensure_ascii=False, separators=(', ', ': '))
    if event['row']:
        lines.append(format_record(event['row']))
    found = False
    size = sum(len(s.encode('utf8','replace')) + 1 for s in lines)
    if event['trace']:
        try:
            with closing(History(directory).connection()) as db:
                db.execute('PRAGMA busy_timeout=150')
                for raw, status in db.execute(
                    'SELECT value,state FROM timings WHERE trace_id=? ORDER BY started,rowid', (event['trace'],)
                ):
                    found = True
                    line = format_record({**json.loads(raw), 'state':status})
                    size += len(line.encode('utf8', 'replace')) + 1
                    if size > MAX_LOG - 160:
                        lines.append('日志超过 128 KiB，后续阶段未附带。')
                        break
                    lines.append(line)
        except (sqlite3.Error, ValueError, TypeError, OSError):
            lines.append('本机调用记录不可用，以下为当前界面可用的诊断。')
    if not found:
        lines.extend(format_record(r) for r in event['diagnostics'].get('items', []))
        lines.append('没有更多可用的执行阶段。')
    steps = ['复现参考（使用测试工程）', '1. 按上方组件版本准备环境。']
    if clues:
        steps += ['2. 按调用顺序还原以下条件。', *clues]
    else:
        steps.append(f"2. 执行 {event['operation']}。缺少原调用上下文，请核对手动复现步骤。")
    if failures:
        steps.append('3. 对照最早记录到失败的阶段  ' + min(failures)[1])
    else:
        steps.append('3. 对照错误详情核查结果。')
    lines[6:6] = steps
    text = redact('\n'.join(lines))
    if len(text.encode()) > MAX_LOG:
        text = text.encode()[:MAX_LOG-120].decode('utf8','ignore') + '\n日志超过 128 KiB，内容已截断。'
    return validate_log(text)
