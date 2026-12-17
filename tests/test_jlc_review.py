import base64
from contextlib import contextmanager
import json
from pathlib import Path
import runpy
from threading import Event
from time import monotonic

import pytest

from exiaor_eda_mcp import jlc_cli as cli, jlc_hidden as host, jlc_review as review, usage_reporting
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server
from exiaor_eda_mcp.project_commands import project_command


@pytest.fixture
def demo(tmp_path):
    script = Path(__file__).resolve().parents[1] / 'examples' / 'create_demo_project.py'
    return runpy.run_path(str(script))['create_demo_project'](tmp_path / 'test')


def snapshot(page):
    return ('{"type":"DOCHEAD"}||{"docType":"SCH_PAGE","uuid":"' + page +
            '"}|\n{"type":"WIRE"}||{}|')


def file(raw, ext='pdf'):
    return dict(kind='file', base64=base64.b64encode(raw).decode(), size=len(raw), name='native.' + ext)


@pytest.fixture
def editor(demo, monkeypatch):
    meta = dict(closed=False, calls=[])

    @contextmanager
    def fake(index, cancel, deadline):
        assert index.parent != demo.parent
        assert not (index.parent / 'private.txt').exists()
        page = review.analyze_project(index)['pages'][0]
        meta['index'] = index
        tree = dict(project=dict(id='proj'), schematics=[dict(id=page['schematic'], pages=[dict(id=page['id'])])])

        def invoke(script, **params):
            meta['calls'].append(script)
            if script == host._TREE:
                return tree if not meta.get('wrong_tree') else dict(project=dict(id='p'), schematics=[])
            assert params['page'] == page['id']
            components = [dict(id=c['id'], ref=c['ref'], pins=[['1', 'TEST']], uid=c['id'], pcb=False, bom=True)
                          for c in page['components']]
            if meta.get('pin'):
                components[0]['pins'][0][0] = 'wrong'
            wire = page['wires'][0]
            data = dict(**params, files={k: file(b'%PDF-1.4\n%%EOF') for k in params['formats']},
                        source=snapshot(page['id']), components=components, wires=[[wire['id'], wire['net']]])
            if meta.get('wrong_page'):
                data['page'] = 'wrong'
            return data

        try:
            yield '4.1.128', invoke
        finally:
            if meta.get('change'):
                target = index if meta['change'] == 'copy' else demo
                sheet = target.parent / page['file']
                sheet.write_bytes(sheet.read_bytes() + b'\n')
            meta['closed'] = True

    monkeypatch.setattr(host, 'renderer', fake)
    return meta


def test_copy_is_minimal_and_outputs_exclusive(demo, editor, tmp_path):
    (demo.parent / 'private.txt').write_text('untouched')
    target = tmp_path / 'new'
    result = review.review_project(demo, formats=['pdf'], report_dir=target)
    assert result['state'] == 'passed' and result['pages'][0]['editor']['inventory_match']
    assert result['review']['closed'] and editor['closed'] and not editor['index'].exists()
    assert (target / 'page-001.pdf').read_bytes().startswith(b'%PDF')
    assert '隔离复核' in (target / 'report.html').read_text('utf-8')
    assert 'source' not in result['pages'][0]['editor']
    assert json.loads((target / 'report.json').read_bytes()) == result
    with pytest.raises(ValueError, match='尚不存在'):
        review.review_project(demo, report_dir=target)


@pytest.mark.parametrize('option,value', [('wrong_tree', True), ('wrong_page', True), ('pin', True),
                                           ('change', 'copy'), ('change', 'source')])
def test_no_unverified_outputs(demo, editor, tmp_path, option, value):
    editor[option] = value
    with pytest.raises(ValueError):
        review.review_project(demo, report_dir=tmp_path / 'out', formats=['pdf'])
    assert editor['closed'] and not editor['index'].exists() and not (tmp_path / 'out').exists()


def test_reject_before_open(demo, editor):
    for options in (dict(formats=['pdf']), dict(report_dir=demo.parent / 'out'), dict(formats=['script'])):
        with pytest.raises(ValueError):
            review.review_project(demo, **options)
    (demo.parent / 'sch/Demo/Signal.esch2').unlink()
    with pytest.raises(ValueError, match='不完整'):
        review.review_project(demo)
    assert 'index' not in editor


@pytest.mark.parametrize('case', ['user', 'headless', 'render', 'path', 'existing', 'cancel', 'lost', 'invoke', 'close'])
def test_renderer_ownership(monkeypatch, tmp_path, case):
    index = tmp_path / 'proj.eprj3'
    cancel = Event()
    calls = []
    row = dict(sessionId='42', renderId=555, origin='cli', headless=True, status='alive', path=str(index))
    def command(self, name, fields):
        calls.append(name)
        if name == 'session.list':
            return [row.copy()] if len(calls) > 1 or case == 'existing' else []
        if name == 'open':
            if case == 'cancel':
                cancel.set()
            if case == 'lost':
                raise cli.JlcCliError('timeout')
            return row.copy()
        if name == 'invoke':
            raise cli.JlcCliError('timeout')
        assert name == 'session.close' and fields == dict(session='42', destroy=True)
        if case != 'close':
            row['status'] = 'closed'
        return {'status': 'closed'}

    def enter(client):
        client.version = '4.1.128'
        return client

    monkeypatch.setattr(host, '_STARTUP', 0)
    monkeypatch.setattr(host._RendererClient, '__enter__', enter)
    monkeypatch.setattr(host._RendererClient, '_close', lambda *args, **kw: None)
    monkeypatch.setattr(host._RendererClient, 'request', command)
    with pytest.raises(cli.JlcCliError) as exc:
        with host.renderer(index, cancel, monotonic() + 10) as (_, invoke):
            row.update({'user': dict(origin='user'), 'render': dict(renderId=999),
                        'path': dict(path='elsewhere'), 'headless': dict(headless=False)}.get(case, {}))
            invoke(host._TREE)
    assert calls.count('session.close') == int(case in ('lost', 'cancel', 'invoke', 'close'))
    if case == 'invoke':
        assert str(exc.value) == '加载工程树 · timeout'
        assert sum(x == 'invoke' for x in calls) == 1
    if case not in ('invoke', 'close'):
        assert all(x != 'invoke' for x in calls)


def test_corrupt_exports_and_scope():
    with pytest.raises(ValueError):
        review._decode('pdf', file(b'%PDF-1.4'), 'project', None)
    with pytest.raises(ValueError):
        review._decode('png', file(b'bad', 'png'), 'project', None)
    with pytest.raises(ValueError):
        review._scope([dict(ref='R?', uid='u', bom=True, pcb=True)], ['netlist'])
    with pytest.raises(ValueError):
        review._decode('bom', file(b'Designator,Quantity\nTP1,1\n', 'csv'), 'p', ({'TP2'}, {}))
    raw = json.dumps(dict(version='2.0.0', projectId='other', components={})).encode()
    with pytest.raises(ValueError):
        review._decode('netlist', file(raw, 'enet'), 'proj', (set(), {}))


def test_review_entry(demo, editor, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(usage_reporting, 'identity', lambda _: 'approved')
    args = ['eprj3-review', '--open-local', '--source', str(demo)]
    assert project_command(args, tmp_path) == 0
    assert json.loads(capsys.readouterr().out)['review']['checked'] == 1
    assert project_command(args + ['--export', 'png'], tmp_path) == 2


async def test_review_tool(demo, editor, tmp_path):
    server = create_server(Settings(tmp_path, 18767, 'offline'))
    tool = next(t for t in await server.list_tools() if t.name == 'eprj3_review')
    assert not tool.annotations.read_only_hint and not tool.annotations.destructive_hint
    result = await server.call_tool('eprj3_review', {'local_open':'user_requested', 'source': str(demo)})
    assert result.structured_content['review']['checked'] == 1


async def test_cli_does_not_accept_plugin_session(tmp_path):
    from exiaor_eda_mcp.mcp_server import create_server
    from exiaor_eda_mcp.config import Settings
    tools = {t.name: t for t in await create_server(Settings(tmp_path, 0, 'test')).list_tools()}
    assert 'plugin_session' not in tools['jlceda_cli_inspect'].input_schema['properties']
    assert not any(t.startswith('extension_') for t in tools)


@pytest.mark.parametrize('changed', [False, True])
def test_check_tree_uses_both_native_identity_observations(demo, editor, changed):
    report = review.analyze_project(demo)
    report['exports'] = []
    checks = []
    def validate(tree):
        checks.append(tree['project']['id'])
        if changed and len(checks) == 2:
            raise ValueError('Renamed page')

    from tempfile import TemporaryDirectory
    with TemporaryDirectory(dir=demo.parent.parent) as temporary:
        index = review._copy(demo, report, Path(temporary))
        with host.renderer(index, None, monotonic()+5) as (_, invoke):
            if changed:
                with pytest.raises(ValueError, match='Renamed page'):
                    review._inspect(invoke, report, (), {}, None, check_tree=validate)
            else:
                review._inspect(invoke, report, (), {}, None, check_tree=validate)
    assert checks == ['proj', 'proj'] and editor['calls'].count(host._TREE) == 2
