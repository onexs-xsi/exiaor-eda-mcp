from contextlib import contextmanager
import json
from pathlib import Path
import shutil
from threading import Event

import pytest

from exiaor_eda_mcp import jlc_cli, project_edit, project_net_diff as nets, usage_reporting
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server
from exiaor_eda_mcp.project_commands import project_command
from test_jlc_review import demo


def test_group_identity_and_nc_are_distinct_from_name_changes():
    left = dict(pins={'R1.1':'','R1.2':'A'}, parts={'R1':'id1'}, excluded=['TP1'])
    right = dict(pins={'R1.1':'B','R1.2':'A'}, parts={'R1':'id2'}, excluded=[])
    first, second, third = nets.compare({'a':left,'b':left}, {'a':right,'c':right})
    assert first['pins'] == [dict(terminal='R1.1', before='', after='B')]
    assert first['instances'] == [dict(designator='R1', before='id1', after='id2')]
    assert first['excluded_before']==['TP1'] and not first['excluded_after']
    assert second['status']=='removed' and third['status']=='added'
    assert second['pins'][0]['before']=='' and second['pins'][0]['after'] is None
    assert third['pins'][0]['before'] is None


@pytest.fixture
def pair(demo,tmp_path):
    copy = shutil.copytree(demo.parent,tmp_path/'copy')/demo.name
    return demo,copy


@pytest.fixture
def exports(pair,monkeypatch):
    seen = []
    @contextmanager
    def renderer(index, cancel, deadline):
        assert index not in pair
        seen.append(index)
        yield '4.1.128', None
    def inspect(invoke, report, formats, files, progress):
        assert formats==('netlist',)
        page = report['pages'][0]
        page['editor']={'evidence':{}}
        report['exports'].append(dict(file='one.enet', schematic=page['schematic'], kind='netlist'))
        def item(row):
            pin = dict(number='1', net='ONE' if len(seen)==1 else 'TWO')
            return dict(props={'Designator':row['ref']}, pinInfoMap={'1':pin})
        files['one.enet']=json.dumps(dict(components={row['id']:item(row) for row in page['components']})).encode()
    monkeypatch.setattr(nets.host, 'renderer', renderer)
    monkeypatch.setattr(nets.jlc_review, '_inspect', inspect)
    return seen


async def test_diff_official_cli_and_mcp(pair, exports, tmp_path, capsys):
    profile=tmp_path/'profile'
    usage_reporting.consent(profile,True)
    a,b=map(str,pair)
    assert project_command(['eprj3-diff','--open-local','--source',a,'--copy',b],profile)==0
    result=json.loads(capsys.readouterr().out)
    assert result['coverage']['changed_terminals']==2
    assert not result['coverage']['identical']
    assert [p['terminal'] for p in result['groups'][0]['pins']]==['TP1.1','TP2.1']
    assert len(exports)==2 and all(not p.exists() for p in exports)
    exports.clear()
    server=create_server(Settings(profile,18767,'offline'))
    server.bind_authorization()
    response=await server.call_tool('eprj3_diff',{'local_open':'user_confirmed','source':a,'copy':b})
    assert response.structured_content==result


@pytest.mark.parametrize('failure', ['input','version','cancel','missing','same'])
def test_uncertain_diff_cannot_claim_complete_coverage(pair,exports,monkeypatch,failure):
    original = nets._snapshot
    event=Event()
    def sample(*args):
        if failure=='missing':
            monkeypatch.setattr(nets.jlc_review, '_inspect', lambda *args:None)
        version, groups=original(*args)
        if failure=='input':
            pair[0].write_bytes(pair[0].read_bytes()+b'\n')
        if failure=='version' and len(exports)>1:
            version='changed'
        if failure=='cancel':
            event.set()
        return version,groups
    monkeypatch.setattr(nets,'_snapshot',sample)
    with pytest.raises((ValueError, jlc_cli.JlcCliError)):
        nets.diff(pair[0], pair[0] if failure=='same' else pair[1],cancel=event)
    assert all(not p.exists() for p in exports)
    if failure=='cancel':
        assert len(exports)==1


def test_blank_input_and_module_example(tmp_path):
    import runpy
    root=Path(__file__).resolve().parents[1]/'examples'
    index=runpy.run_path(str(root/'create_demo_project.py'))['create_demo_project'](tmp_path/'blank',blank=True)
    page=project_edit._inspect(index)['pages'][0]
    assert not page['components'] and not page['wires']
    example=json.loads((root/'voltage_divider.json').read_bytes())
    assert project_edit.validate(example)==example
    assert [s['operation'] for s in example['steps']]==['place','connect','markers']


def test_block_exports_reuse_only_the_immediately_preceding_result(pair, exports):
    from time import monotonic
    deadline = monotonic()+20
    transaction = nets.BlockExports(deadline)
    def sample(index, initial, current=transaction):
        return current.snapshot(index, project_edit._inspect(index), None, deadline, '4.1.128', initial)[1]

    first = sample(pair[0], False)
    group = next(iter(first))
    first[group]['pins'].clear()
    prior = sample(pair[1], True)
    assert len(exports) == 1 and prior[group]['pins']['TP1.1'] == 'ONE'
    assert sample(pair[1], True)[group]['pins']['TP1.1'] == 'TWO'
    assert len(exports) == 2
    sample(pair[0], False)
    sample(pair[0], False)
    sample(pair[1], True, nets.BlockExports(deadline))
    assert len(exports) == 5


@pytest.mark.parametrize('change', ['digest','order','path','title','schematic','version','deadline','cancel'])
def test_changed_block_inputs_miss_or_reject_previous_export(change, monkeypatch):
    from copy import deepcopy
    from time import monotonic
    calls = []
    version = '4.1.128'
    def export(index, report, cancel, deadline):
        calls.append(index)
        return version, {'a':dict(pins={},excluded=[],parts={})}

    monkeypatch.setattr(nets, '_snapshot', export)
    deadline = monotonic()+20
    transaction = nets.BlockExports(deadline)
    original = dict(schematics=[{'id':'a','name':'main'}], pages=[
        dict(id=uid,file=f'sch/a/{uid}.esch2',sha256=uid*64,schematic='a',name=uid) for uid in '12'])
    event = Event()
    transaction.snapshot('first', original, event, deadline, version, False)
    other = deepcopy(original)
    sibling = other['pages'][1]
    if change == 'digest':
        sibling['sha256'] = '0'*64
    elif change == 'order':
        other['pages'].reverse()
    elif change == 'path':
        sibling['file'] = 'sch/a/new.esch2'
    elif change == 'title':
        sibling['name'] = 'new'
    elif change == 'schematic':
        other['schematics'][0]['name'] = 'new'
    elif change == 'deadline':
        transaction.deadline = 0
    elif change == 'cancel':
        event.set()

    if change == 'version':
        with pytest.raises(ValueError, match='version'):
            transaction.snapshot('second', other, event, deadline, 'other', True)
    elif change in ('deadline','cancel'):
        with pytest.raises(jlc_cli.JlcCliError) as err:
            transaction.snapshot('second', other, event, deadline, version, True)
        assert err.value.code == ('cancelled' if change == 'cancel' else 'time_limit')
        assert calls == ['first']
        return
    else:
        transaction.snapshot('second', other, event, deadline, version, True)
    assert calls == ['first','second']
