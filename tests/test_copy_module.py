from copy import deepcopy
from types import SimpleNamespace
import json

import pytest

from exiaor_eda_mcp import copy_electrical as electrical, copy_module, project_edit as edit
from exiaor_eda_mcp.project_edit_session import CopyError
from test_jlc_review import demo
from test_project_edit import copy_host

PLACE = dict(operation='place', components=[dict(uuid='u', libraryUuid='l', x=50, y=80, designator='R1')])
A = dict(ref='R1', pin='1')
B = dict(ref='R2', pin='2')
WIRE = dict(operation='connect', connections=[dict(net='OUT', ends=[A,B])])
NC = dict(operation='no_connect', terminal=A, enabled=True)
FLAG = dict(terminal=A, net='GND', kind='ground', style='flag')
MARK = dict(operation='markers', placements=[FLAG])
REPLACE = dict(operation='replace', ref='R1', device_uuid='x', library_uuid='y')
REQUEST = dict(operation='module', steps=[PLACE, WIRE])


@pytest.mark.parametrize('step', [PLACE, REPLACE, WIRE, MARK, NC, REQUEST])
def test_module_closed_schema(step):
    assert edit.validate(step) == step
    with pytest.raises(ValueError):
        edit.validate(dict(step, session='other'))
    with pytest.raises(ValueError):
        edit.validate(dict(operation='module', steps=[dict(step, parent_id='override')]))


@pytest.mark.parametrize('bad', [
    dict(REQUEST, steps=[]), dict(REQUEST, steps=[REQUEST]), dict(REQUEST, steps=[PLACE]*13),
    dict(MARK, placements=[dict(FLAG, point=[10,20])]), dict(MARK, placements=[dict(FLAG, kind='signal')]),
    dict(NC, enabled='true'), dict(NC, terminal=dict(ref='R?', pin='1')),
    dict(REPLACE, allow_staged_same_anchor=1), dict(WIRE,connections=[dict(ends=[A], net='OUT')]),
    dict(PLACE, components=[dict(PLACE['components'][0], x=True)])])
def test_unsafe_or_incomplete_steps_are_rejected(bad):
    with pytest.raises(ValueError):
        edit.validate(bad)


class Editor:
    base = dict(source_fingerprint='a'*64, document_id='page')
    service = SimpleNamespace(cli_host=SimpleNamespace(adapter_sha256='b'*64))
    count = 0
    digest = 'reviewed'

    async def execute(self, request):
        self.count += 1
        return dict(steps=[dict(needs_layout=False)], digest=self.digest), [dict(readback=dict(closed=True))]


async def test_module_tokens_bind_input_build_and_exact_measured_result():
    editor = Editor()
    preview = await copy_module.run(editor, REQUEST, None, False)
    token = preview['review_token']
    assert preview['state']=='planned' and len(token)==64
    with pytest.raises(CopyError, match='approval'):
        await copy_module.run(editor, REQUEST, token, False)
    with pytest.raises(CopyError, match='token mismatch'):
        await copy_module.run(editor, dict(REQUEST, steps=[PLACE, NC]), token, True)
    assert editor.count == 1
    editor.digest = 'unexpected'
    with pytest.raises(CopyError, match='differs'):
        await copy_module.run(editor, REQUEST, token, True)
    editor.digest = 'reviewed'
    result = await copy_module.run(editor, REQUEST, token, True)
    assert result['state']=='verified' and result['readback']['closed']


def sample(prefix='a', connected=False):
    parts = [dict(ComponentType='part', PrimitiveId=prefix+ref, Designator=ref,
                  AddIntoPcb=True, SupplierId='C1') for ref in ('R1','R2')]
    pins = {prefix+str(i):dict(point=[10*i,0], component_type='part', marker_net=None,
                              no_connect=False, designator=ref, pin_number=str(i))
            for i,ref in enumerate(('R1','R2'),1)}
    wires = [dict(terminal_ids=list(pins),net='OUT',lines=[[10,0,20,0]])] if connected else []
    return electrical.graph(dict(disk_identity_verified=True,terminals=pins,wires=wires),parts)


def test_generated_ids_are_ignored_but_not_actual_net_or_pin_changes():
    before, after = sample(), sample(connected=True)
    assert after == sample('different',True)
    electrical.check_step(WIRE,before,after)
    prior = {'R1.1':'', 'R2.2':'', 'U4.2':'VDD'}
    now = {'R1.1':'OUT', 'R2.2':'OUT', 'U4.2':'VDD'}
    assert len(electrical.compare(before,after,prior,now)['changed'])==2
    for key in now:
        with pytest.raises(CopyError):
            electrical.compare(before,after,prior,{**now,key:'wrong'})
    for field,value in [('nc',True),('point',[90,0])]:
        broken = deepcopy(after)
        broken['terminals']['R1.1'][field]=value
        with pytest.raises(CopyError):
            electrical.check_step(WIRE,before,broken)


def test_replacement_preserves_contacts_and_nc_is_scoped():
    g = sample(connected=True)
    new = deepcopy(g)
    new['parts']['R1']['SupplierId']='C2'
    electrical.check_step(REPLACE,g,new)
    new['contacts'].clear()
    with pytest.raises(CopyError):
        electrical.check_step(REPLACE,g,new)
    before = sample()
    nc = deepcopy(before)
    nc['terminals']['R1.1']['nc']=True
    electrical.check_step(NC,before,nc)
    with pytest.raises(CopyError):
        electrical.check_step(NC,before,before)


def test_marker_addition_requires_exact_endpoint_and_net():
    g = sample()
    m = deepcopy(g)
    key = '@netflag:GND:100,0'
    m['terminals'][key] = dict(point=[100,0], marker='GND', nc=False)
    m['wires'].append(dict(net='GND', ends=[key,'R1.1']))
    m['contacts'] = {key:'GND','R1.1':'GND'}
    electrical.check_step(MARK,g,m)
    m['wires'][0]['ends']=[key,'R2.2']
    with pytest.raises(CopyError):
        electrical.check_step(MARK,g,m)


def test_failed_second_step_does_not_publish_first(demo,copy_host,monkeypatch,tmp_path):
    profile,page,_ = copy_host
    original = edit._inspect(demo)
    dest = tmp_path/'result'
    async def interrupted(window, *args):
        file = window.index.parent/page['file']
        file.write_bytes(file.read_bytes()+b'\n')
        raise CopyError('Step 2: rejected')
    monkeypatch.setattr(edit.project_edit_session, 'run', interrupted)
    with pytest.raises(CopyError, match='Step 2'):
        edit.edit(profile,demo,page['id'],data=REQUEST,token='f'*64,output=dest,allow_connectivity=True)
    assert not dest.exists() and edit._inspect(demo)==original


MIXED = dict(operation='module', steps=[
    dict(operation='transform',changes=[dict(primitive_id='one',x=12)]),
    dict(operation='annotation',changes=[dict(primitive_id='attr',parent_id='one',key='Designator',value='TP5')]),
    dict(operation='graphics',changes=[dict(action='create',kind='text',text='Notes',x=10,y=60)]),
    dict(operation='wire',changes=[dict(action='delete',primitive_id='w',terminal_ids=['pin1','pin2'],net='X')]),
    dict(operation='remove',primitive_ids=['two'])])


def test_every_step_validated_including_nested_annotations():
    assert edit.validate(MIXED)==MIXED
    bad = deepcopy(MIXED)
    bad['steps'][1]['changes'][0]['key']='NET'
    with pytest.raises(ValueError, match='Only NET'):
        edit.validate(bad)


@pytest.mark.parametrize('remove,connect',[(False,False),(False,True),(True,False)])
def test_module_approvals_are_independent(demo,copy_host,tmp_path,remove,connect):
    profile,page,calls=copy_host
    with pytest.raises(CopyError,match='approval'):
        edit.edit(profile,demo,page['id'],data=MIXED,token='a'*64,output=tmp_path/'new',
                  allow_connectivity=connect,allow_remove=remove)
    assert not calls and not (tmp_path/'new').exists()


def test_deleted_or_renamed_local_terminal_cannot_mask_sibling_loss():
    before = sample()
    after = deepcopy(before)
    del after['parts']['R1'], after['terminals']['R1.1']
    original = {'R1.1':'', 'R2.2':'', 'R3.1':'GND'}
    assert len(electrical.compare(before,after,original,{'R2.2':'','R3.1':'GND'})['changed'])==1
    with pytest.raises(CopyError,match='outside'):
        electrical.compare(before,after,original,{'R2.2':''})
