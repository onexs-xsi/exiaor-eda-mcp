"""Review saved schematic pages in a disposable official CLI window."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from . import eprj3, jlc_cli as cli, jlc_hidden as host
from .project_check import analyze_project, export_report

GRAPHICS = ('pdf', 'svg', 'png')
GROUP = ('bom', 'netlist')
FORMATS = GRAPHICS + GROUP


def _copy(source, report, root):
    # Construct a schematic-only index. Do not carry user settings, other
    # projects, attachments, board layouts or arbitrary host paths into open.
    profile = dict(boards={}, schematics={}, sheets={}, pcbs={}, panels={})
    for sch in report['schematics']:
        uid = cli._id(sch['id'])
        profile['schematics'][uid] = dict(uuid=uid, name=sch['name'], board='')
    for n, page in enumerate(report['pages'], 1):
        uid = cli._id(page['id'])
        rel = Path(page['file'])
        if (len(rel.parts) != 3 or rel.parts[0] != 'sch' or '..' in rel.parts or rel.drive
                or rel.suffix.lower() != '.esch2'):
            raise ValueError('图页路径不在原理图目录内。')
        data = eprj3.read_sheet(source.parent / rel)
        if hashlib.sha256(data).hexdigest() != page['sha256']:
            raise ValueError('复制期间图页内容发生变化。')
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        with (root / rel).open('xb') as out:
            out.write(data)
        order = eprj3._meta(eprj3._documents(data)['SCH_PAGE'][uid]).get('zIndex', n)
        if type(order) not in (int, float):
            raise ValueError('无法确认原理图图页次序。')
        profile['sheets'][uid] = dict(uuid=uid, title=page['name'], schematic_uuid=page['schematic'], zIndex=order)
    index = root / 'review.eprj3'
    config = dict(defaultSheet=report['pages'][0]['id'], settings={})
    index.write_text(json.dumps(dict(format='folder', name='review', config=config, profile=profile)),
                     encoding='utf-8')
    return index


def _tree(tree, report):
    try:
        project = cli._id(tree['project']['id'])
        observed = [(s['id'], p['id']) for s in tree['schematics'] for p in s['pages']]
        expected = [(p['schematic'], p['id']) for p in report['pages']]
        if sorted(observed) != sorted(expected):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise cli.JlcCliError('隐藏窗口工程树与副本图页归属不一致。', 'tree_mismatch') from None
    return project


def _read(invoke, script, project, page, formats):
    target = dict(project=project, page=page['id'], group=page['schematic'])
    data = invoke(script, **target, formats=formats)
    if any(data.get(key) != val for key, val in target.items()):
        raise cli.JlcCliError('读回图页身份不一致。', 'page_mismatch')
    if not isinstance(data.get('files'), dict) or set(data['files']) != set(formats):
        raise ValueError('官方导出文件集合不完整。')
    return data


def _compare(page, data, project):
    source = data.pop('source', None)
    if not isinstance(source, str):
        raise ValueError('无法核对图页正文。')
    evidence = cli._evidence(source, project, page['id'])
    try:
        observed = sorted((c['id'], c['ref'], sorted(tuple(pair) for pair in c['pins']))
                          for c in data['components'])
        expected = sorted((c['id'], c['ref'], sorted((p['number'], p['name']) for p in c['pins']))
                          for c in page['components'])
        lines = dict(data['wires'])
        wires = page['wires']
        match = (len(wires) == len(lines) == len(data['wires'])
                 and all(w['id'] in lines and (not w['net'] or w['net'] == lines[w['id']]) for w in wires))
    except (TypeError, KeyError, ValueError):
        raise ValueError('编辑器器件、引脚或导线结构异常。') from None
    if expected != observed or not match:
        raise cli.JlcCliError('编辑器的位号、引脚或导线网络与磁盘清单不一致。', 'inventory_mismatch')
    page['editor'] = dict(evidence=evidence, wire_nets=lines, inventory_match=True)


def _scope(parts, kinds):
    bom, pcb, refs, uids = set(), {}, set(), set()
    for c in parts:
        ref, uid = c.get('ref'), c.get('uid')
        if (not ref or '?' in ref or '？' in ref or ref in refs
                or type(c.get('bom')) is not bool or type(c.get('pcb')) is not bool):
            raise ValueError('请先确认位号完整、无重复，且器件清单范围明确。')
        refs.add(ref)
        if c['bom']:
            bom.add(ref)
        if 'netlist' in kinds:
            if not isinstance(uid, str) or not uid.strip() or uid in uids:
                raise ValueError('网表要求明确且唯一的器件标识。')
            uids.add(uid)
            if c['pcb']:
                pcb[uid] = dict(designator=ref, pins=c['pins'])
    return bom, pcb


def _decode(kind, value, project, scope):
    from . import schematic_documents as native
    fmt = {'bom': 'csv', 'netlist': 'JLCEDA'}.get(kind, kind)
    _, raw, _ = native._decode_file(value, fmt, 'page', 1)
    details = {}
    if kind == 'bom':
        details = native._verify_bom_scope(raw, fmt, scope[0])
    elif kind == 'netlist':
        expected = scope[1]
        details = native._verify_netlist_scope(raw, project, expected)
        details.pop('components')
        items = native._netlist_json(raw)['components']
        for uid, c in expected.items():
            pins = items[uid]['pinInfoMap']
            if sorted([num, pin['name']] for num, pin in pins.items()) != sorted(c['pins']):
                raise ValueError('网表引脚与原理图读回不符。')
    return raw, details


def _collect(report, files, data, prefix, scope=None):
    for kind, value in data['files'].items():
        raw, details = _decode(kind, value, data['project'], scope)
        ext = {'bom': 'csv', 'netlist': 'enet'}.get(kind, kind)
        name = f'{prefix}.{ext}'
        if sum(map(len, files.values())) + len(raw) > 48 * 1024 * 1024:
            raise ValueError('导出文件合计超过 48 MiB。')
        files[name] = raw
        report['exports'].append(dict(file=name, kind=kind, schematic=data['group'],
                                      page=data['page'] if kind in GRAPHICS else None,
                                      bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest(), **details))


def _inspect(invoke, report, formats, files, progress, *, check_tree=None):
    def inspect_tree():
        tree = invoke(host._TREE)
        project = _tree(tree, report)
        if check_tree:
            check_tree(tree)
        return project

    project = inspect_tree()
    graphics = [k for k in GRAPHICS if k in formats]
    groups = [k for k in GROUP if k in formats]
    parts = defaultdict(list)
    last = {}
    for n, page in enumerate(report['pages'], 1):
        data = _read(invoke, host._PAGE, project, page, graphics)
        _compare(page, data, project)
        _collect(report, files, data, f'page-{n:03d}')
        group = page['schematic']
        parts[group].extend(data['components'])
        last[group] = page
        if progress:
            progress(n, len(report['pages']))
    if groups:
        for n, (group, page) in enumerate(last.items(), 1):
            scope = _scope(parts[group], groups)
            data = _read(invoke, host._GROUP, project, page, groups)
            _collect(report, files, data, f'schematic-{n:03d}', scope)
    if inspect_tree() != project:
        raise cli.JlcCliError('复核期间工程身份变更。', 'project_mismatch')


def review_project(path, *, report_dir=None, formats=(), cancel=None, progress=None, **checks):
    if not set(formats) <= set(FORMATS) or (formats and not report_dir):
        raise ValueError('请选择支持的导出格式，并指定新的报告目录。')
    source = eprj3.resolve_project_file(path)
    target = eprj3._local_path(report_dir) if report_dir else None
    if target:
        eprj3._check_path(target.parent)
        if target.exists() or target.is_relative_to(source.parent):
            raise ValueError('请在工程目录外指定尚不存在的报告目录。')
    report = analyze_project(source, cancel=cancel, **checks)
    if report['extraction'] != 'complete' or report['state'] == 'incomplete':
        raise ValueError('磁盘清单或校验不完整，请先运行本地检查并处理警告。')
    if report['validate'] and any(not f['valid'] for f in report['formats']):
        raise ValueError('图页格式校验未通过，未打开隐藏窗口。')
    pages = len(report['pages'])
    if pages > 16:
        raise ValueError('隐藏复核每次最多 16 页，请改用本地工程检查。')
    report.update(exports=[], data_source='disk+headless', schema='exiaor.project-review.v1')
    deadline = monotonic() + 100
    files = {}
    if progress:
        progress(0, pages)
    with TemporaryDirectory(prefix='exiaor-review-') as tmp:
        index = _copy(source, report, Path(tmp))
        before = eprj3.inspect_eprj3(index)
        with host.renderer(index, cancel, deadline) as (version, invoke):
            _inspect(invoke, report, formats, files, progress)
        after = eprj3.inspect_eprj3(index)
        # Native export may serialize the disposable index again. Compare
        # every inventoried field including each raw sheet digest instead.
        index_changed = before.pop('fingerprint') != after.pop('fingerprint')
        if before != after:
            raise ValueError('隔离副本的图页内容或归属变更，已放弃本次结果。')
    host.checkpoint(cancel, deadline)
    if eprj3.inspect_eprj3(source)['fingerprint'] != report['fingerprint']:
        raise ValueError('复核期间源工程发生变化，请重新检查。')
    report['review'] = dict(version=version, checked=pages, closed=True, source_unchanged=True,
                            copy_index_changed=index_changed)
    report['scope'] += ' 隐藏窗口仅复核原理图副本。网表只含转入 PCB 的器件，工程标识属于副本。'
    if target:
        eprj3._check_path(target.parent)
        # Same-volume staging. Windows rename rejects an existing target.
        with TemporaryDirectory(dir=target.parent, prefix='exiaor-export-') as temp:
            staged = Path(temp) / 'result'
            export_report(report, staged)
            for name, raw in files.items():
                with (staged / name).open('xb') as stream:
                    stream.write(raw)
            host.checkpoint(cancel, deadline)
            if target.exists():
                raise FileExistsError('目标目录已存在。')
            staged.rename(target)
    return report
