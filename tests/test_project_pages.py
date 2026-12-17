from contextlib import contextmanager
import json

import pytest

from exiaor_eda_mcp import project_pages as pages, project_edit, usage_reporting
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server
from test_jlc_review import demo, snapshot


@pytest.mark.parametrize('bad', ['Aux', '..', 'A/', 'a\\b', 'abc.', '.hidden', 'd:x', 'COM1.txt', 'a\0b', 'a'*81])
def test_bad_title(bad):
    with pytest.raises(ValueError):
        pages.title(bad)


@pytest.fixture
def native(tmp_path, monkeypatch):
    profile = tmp_path/'profile'
    usage_reporting.consent(profile, True)
    controls = {}

    @contextmanager
    def renderer(index, cancel, deadline):
        data = json.loads(index.read_bytes())
        groups = [dict(id=g['schematic_id'], name=g['name'],
                       pages=[dict(id=p['document_id'],name=p['name']) for p in g['pages']])
                  for g in pages.describe(data)]
        if controls.get('reverse'):
            groups[0]['pages'].reverse()
        def invoke(script, **params):
            if script == pages.host._TREE:
                return dict(project=dict(id='p'), schematics=groups)
            return dict(**params, wires=[], components=[], files={}, source=snapshot(params['page']))
        yield '4.1.128', invoke
        if controls.get('mutate'):
            path = next(index.parent.rglob('*.esch2'))
            path.write_bytes(path.read_bytes()+b'\n')
    monkeypatch.setattr(pages.host, 'renderer', renderer)
    return profile, controls


async def test_new_ordered_mcp_project(native, tmp_path):
    profile, _ = native
    server = create_server(Settings(profile,18767,'test'))
    server.bind_authorization()
    args = dict(local_open='user_confirmed', output_dir=str(tmp_path/'new'), name='独立', schematic='输入', pages=['Z', 'A'])
    result = (await server.call_tool('eprj3_create', args)).structured_content
    assert result['state'] == 'created'
    order = result['schematics'][0]['pages']
    assert [r['name'] for r in order] == args['pages']
    assert result['default_page_id'] == order[0]['document_id']
    assert project_edit._inspect(result['output'])['fingerprint'] == result['output_fingerprint']
    with pytest.raises(ValueError, match='new output'):
        pages.create(profile,tmp_path/'new','A','B',['Z'])


@pytest.mark.parametrize('reason',['reverse','mutate','duplicate'])
def test_no_partial_publication(native, tmp_path, reason):
    profile, controls = native
    controls[reason] = True
    with pytest.raises(ValueError):
        pages.create(profile,tmp_path/'new','A','B',['Z','z' if reason=='duplicate' else 'A'])
    assert not (tmp_path/'new').exists()


def test_layout_keeps_parts_and_rejects_implicit_drop(demo):
    data = json.loads(demo.read_bytes())
    path = 'sch/Demo/Signal.esch2'
    files = {path:(demo.parent/path).read_bytes()}
    g = next(iter(data['profile']['schematics']))
    uid = data['config']['defaultSheet']
    req = dict(schematic_id=g, pages=[dict(name='New')])
    with pytest.raises(ValueError, match='every existing'):
        pages.layout(data,files,req,'key')
    before = pages.eprj3._documents(files[path])
    req['pages'].append(dict(name='Renamed',document_id=uid))
    rows = pages.layout(data,files,req,'key')
    assert rows[1]['order']==2 and rows[1]['document_id']==uid and rows[0]['added']
    after = pages.eprj3._documents(files['sch/Demo/Renamed.esch2'])
    assert before['SYMBOL']==after['SYMBOL'] and before['DEVICE']==after['DEVICE']
    assert before['SCH_PAGE'][uid]['COMPONENT']==after['SCH_PAGE'][uid]['COMPONENT']
    assert pages.eprj3._meta(after['SCH_PAGE'][uid])['zIndex']==2
