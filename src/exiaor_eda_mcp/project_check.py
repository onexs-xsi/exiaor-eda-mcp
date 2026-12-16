"""Local, read-only schematic inventory and independently specified acceptance rules."""
from contextlib import nullcontext
from html import escape
import json
from pathlib import Path
from time import monotonic

from . import __version__, eprj3, jlc_cli
from .jlc_stdio import FormatBatch

_FORMAT_SECONDS = 90
_FORMAT_FILES = 64

STATES = {'passed': '通过', 'failed': '未通过', 'incomplete': '证据不足'}
LIMITS = '仅核验工程索引、原理图记录和所列条件。网络标签不证明引脚连通，结果不替代 ERC、DRC 或实物测试。'


def _terms(values):
    if len(values) > 64 or any(not isinstance(x, str) or not 1 <= len(x.strip()) <= 96 for x in values):
        raise ValueError('每类条件最多 64 项，每项需为 1 至 96 个字符。')
    return list(dict.fromkeys(x.strip() for x in values))


def _formats(source, data, cancel, progress):
    """Constrain child processes to the inventoried files and check the exact bytes."""
    results = []
    files = {p['file']: p['sha256'] for p in data['pages']}
    deadline = monotonic() + _FORMAT_SECONDS
    total = len(files)
    coverage = dict(total=total, checked=0, reason=None,
                    transport='stdio' if total > 1 else 'cli' if total else 'none')
    if not total:
        coverage['reason'] = 'no_files'
        return results, coverage
    if progress:
        progress(0, total)
    try:
        if cancel is not None and cancel.is_set():
            raise jlc_cli.JlcCliError('已取消校验。', 'cancelled')
        with (FormatBatch(deadline, cancel) if total > 1 else nullcontext()) as batch:
            for name, digest in files.items():
                if len(results) >= _FORMAT_FILES:
                    raise jlc_cli.JlcCliError('已达到 64 份文件的校验上限。', 'file_limit')
                if monotonic() >= deadline:
                    raise jlc_cli.JlcCliError('已达到格式校验的时间上限。', 'time_limit')
                if cancel is not None and cancel.is_set():
                    raise jlc_cli.JlcCliError('已取消校验。', 'cancelled')
                path = source.parent / name
                if not path.resolve().is_relative_to(source.parent) or path.suffix.lower() != '.esch2':
                    raise ValueError('仅校验工程内的原理图文件。')
                options = {'batch': batch} if batch else {}
                if cancel is not None:
                    options['cancel'] = cancel
                result = jlc_cli.validate_schematic(path, **options)
                if result['sha256'] != digest:
                    raise ValueError('原理图在校验期间已变更，请保存后重新检查。')
                results.append({'file': name, **result})
                coverage['checked'] = len(results)
                if progress:
                    progress(len(results), total)
    except jlc_cli.JlcCliError as exc:
        coverage['reason'] = exc.code
        data['warnings'].append(f'{exc} 官方格式校验未完整确认。')
    if cancel is not None and cancel.is_set() and not coverage['reason']:
        coverage['reason'] = 'cancelled'
        data['warnings'].append('已取消校验，请重新核对结果。')
    if eprj3.inspect_eprj3(source)['fingerprint'] != data['fingerprint']:
        raise ValueError('工程在校验期间已变更，请重新检查。')
    return results, coverage


def analyze_project(path, *, validate=False, min_pages=1, required_refs=(), required_nets=(),
                    cancel=None, progress=None):
    if not 1 <= min_pages <= 10000:
        raise ValueError('最少图页数应在 1 至 10000 之间。')
    refs, nets = _terms(required_refs), _terms(required_nets)
    source = eprj3.resolve_project_file(path)
    data = eprj3.inspect_eprj3(source)
    found_refs = {part['ref'] for page in data['pages'] for part in page['components']}
    found_nets = {net for page in data['pages'] for net in page['net_labels']}
    checks = []

    def check(rule, expected, actual, ok):
        checks.append(dict(rule=rule, expected=expected, actual=actual, passed=ok))

    count = len(data['pages'])
    check('最少原理图页数', min_pages, count, count >= min_pages)
    for term in refs:
        check('包含位号', term, term if term in found_refs else '未找到', term in found_refs)
    for term in nets:
        check('包含网络标签', term, term if term in found_nets else '未找到', term in found_nets)
    formats, coverage = _formats(source, data, cancel, progress) if validate else ([], None)
    for item in formats:
        check('官方格式校验', item['file'], '通过' if item['valid'] else '未通过', item['valid'])
    state = 'passed' if all(row['passed'] for row in checks) else 'failed'
    if data['state'] != 'complete' or (coverage and (coverage['reason'] or coverage['checked'] != coverage['total'])):
        state = 'incomplete'
    return {**data, 'schema': 'exiaor.project-check.v1', 'version': __version__,
            'extraction': data['state'], 'state': state, 'checks': checks, 'scope': LIMITS,
            'data_source': 'disk', 'validate': validate, 'formats': formats, 'coverage': coverage}


def coverage_text(report):
    review = report.get('review')
    prefix = (f"官方 CLI {review['version']} · 隔离复核 {review['checked']} 页 · 源文件指纹一致"
              if review else '磁盘清单')
    value = report.get('coverage')
    if not value:
        return prefix if review else '磁盘清单 · 未调用官方 CLI'
    mode = {'cli': '单文件', 'stdio': '批量 stdio', 'none': '无可校验文件'}[value['transport']]
    return f"{prefix} · 官方校验 {value['checked']}/{value['total']} 份 · {mode}"


def render_html(report):
    def h(value):
        return escape(str(value))

    def table(headings, rows):
        head = ''.join(f'<th>{h(s)}</th>' for s in headings)
        body = ''.join('<tr>' + ''.join(f'<td>{h(v)}</td>' for v in row) + '</tr>' for row in rows)
        return f'<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>' if body else ''

    state = report['state']
    checks = table(['条件', '期望', '观测', '结果'], (
        (c['rule'], c['expected'], c['actual'], '符合' if c['passed'] else '不符合') for c in report['checks']))
    pages = table(['图页', '相对路径', '位号', '网络标签'], (
        (p['name'], p['file'], '、'.join(item['ref'] or '未标注' for item in p['components']) or '—',
         '、'.join(p['net_labels']) or '—') for p in report['pages']))
    issues = table(['文件', '行', '级别', '官方诊断'], (
        (item['file'], p.get('line', ''), p['severity'], p['message'])
        for item in report['formats'] for p in item['problems']))
    warnings = ''.join(f'<li>{h(w)}</li>' for w in report['warnings'])
    mode = h(coverage_text(report))
    review = ''
    if report.get('review'):
        review = '<h2>隐藏窗口读回</h2>' + table(['图页路径', '器件', '引脚', '导线', '正文记录'], (
            (p['file'], p['counts']['components'], p['counts']['pins'], p['counts']['wires'],
             p['editor']['evidence']['records']) for p in report['pages']))
        if report['exports']:
            groups = {s['id']: s['name'] for s in report['schematics']}
            paths = {p['id']: p['file'] for p in report['pages']}
            review += '<h2>原生导出清单</h2>' + table(['文件名', '范围', '字节数', 'SHA-256'], (
                (row['file'], paths.get(row['page']) or groups[row['schematic']], row['bytes'], row['sha256'])
                for row in report['exports']))
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>工程检查 · {h(report['project'])}</title>
<style>
body{{margin:4vw auto;padding:0 5%;max-width:1080px;font:16px/1.65 system-ui,sans-serif;color:#18304a;overflow-wrap:anywhere}}
header{{background:#10283c;color:white;padding:24px;border-radius:15px}}b{{color:#81e4cc}}span{{color:#ffa78c}}
h1{{margin:.4em 0}}h2{{margin-top:1.8em;font-size:20px}}p,footer{{color:#526780}}ul{{color:#9a422a}}
table{{width:100%;border-collapse:collapse;table-layout:fixed;margin-bottom:1.5em}}th,td{{padding:10px;border-bottom:1px solid #d7e5eb;text-align:left;vertical-align:top}}
th{{background:#eef5f7}}footer{{font:13px/1.6 monospace}}@media(max-width:600px){{td,th{{padding:4px;font-size:13px}}}}
</style></head><body><header><b>EXIAOR EDA MCP</b>　/　工程检查　v{h(report['version'])}
<h1>{h(report['project'])}</h1>
<{'b' if state == 'passed' else 'span'}>{STATES[state]}</{'b' if state == 'passed' else 'span'}>　·　{mode}</header>
<p>{h(report['scope'])}</p><ul>{warnings}</ul><h2>验收条件</h2>{checks}{issues}
<h2>原理图明细</h2>{pages or '未读取到原理图页'}
{review}<footer>工程索引与原理图指纹　{h(report['fingerprint'])}</footer></body></html>"""


def export_report(report, directory):
    """Create a fresh folder. Never replace an existing file or directory."""
    target = Path(directory)
    html = render_html(report)
    payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    target.mkdir()
    for name, body in [('report.json', payload), ('report.html', html)]:
        with (target / name).open('x', encoding='utf-8') as stream:
            stream.write(body)
