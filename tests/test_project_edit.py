import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp import jlc_hidden as host, project_edit as edit, project_edit_session as jobs, usage_reporting
from exiaor_eda_mcp.project_commands import project_command
from test_jlc_review import demo


GRAPHIC = {'operation':'graphics','changes':[dict(kind='text',action='create',text='审阅',x=20,y=80)]}


@pytest.mark.parametrize('change', [
    {'operation':'api.call'}, {}, {'session':'s'}, {'operation':'wire'},
    {'changes':[]}, {'changes':[dict(kind='text',action='create',x=True)]},
    {'changes':[dict(kind='text',action='create',x=None)]},
    {'changes':[dict(kind='text',action='create',arguments={})]}, {'allow_remove':True}])
def test_copy_edit_is_a_closed_contract(change):
    with pytest.raises(ValueError):
        edit.validate({**GRAPHIC,**change} if change else change)


@pytest.mark.parametrize('change', [
    GRAPHIC, {'operation':'annotation','changes':[dict(primitive_id='r',parent_id='p',key='Designator',value='TP3')]},
    {'operation':'transform','changes':[dict(primitive_id='m',rotation=90)]},
    {'operation':'wire','changes':[dict(action='rename',primitive_id='w',terminal_ids=[],net='A',new_net='B')]},
    {'operation':'remove','primitive_ids':['p']}])
def test_native_job_inputs_are_typed(change):
    assert edit.validate(change)==change


def test_renderer_is_bound_to_three_native_identities(tmp_path):
    project=tmp_path / 'test.eprj3'
    private=host.PrivateWindow('own',3,project)
    row=dict(sessionId='own',renderId=3,path=str(project),origin='cli',headless=True,status='alive')
    visible=dict(sessionId='other',renderId=11,origin='user',headless=False,status='alive')
    assert private.select([visible,row])=={'own':3}
    for patch in [dict(path='elsewhere'),dict(renderId=5),dict(headless=False),dict(origin='user'),
                  dict(sessionId='elsewhere'),dict(status='closed')]:
        with pytest.raises(ValueError):
            private.select([visible,dict(row,**patch)])
    for duplicate in [row,dict(visible,path=str(project)),dict(visible,renderId=3)]:
        with pytest.raises(ValueError):
            private.select([row,duplicate])


def test_token_can_cross_private_sessions_but_not_an_edit_or_source_change():
    visible=dict(state='planned',fingerprint='before',sibling_ids=[],verification='folder',plan_id='123',changes=['r'])
    stored=dict(fingerprint='before',target_fingerprint='after')
    origin=dict(document_id='p',source_fingerprint='disk')
    def token(preview=visible, plan=stored, base=origin, request=GRAPHIC, digest='adapter'):
        return jobs.reviewed(request,preview,plan,base,digest)['review_token']
    assert token()==token(dict(visible,plan_id='abc',job_id='other'))
    assert token()!=token(dict(visible,changes=['other']))
    assert token()!=token(plan=dict(stored,target_fingerprint='other'))
    assert token()!=token(base=dict(origin,source_fingerprint='other'))
    assert token()!=token(base=dict(origin,document_id='other'))
    assert token()!=token(digest='other')
    with pytest.raises(ValueError):
        token(dict(visible,sibling_ids=['x']))
    for operation,proof in [('wire',{'connectivity_change':True}),('remove',{})]:
        with pytest.raises(ValueError):
            jobs.authorize(dict(review_token=token(),plan=proof),operation,token(),False,False)
        jobs.authorize(dict(review_token=token(),plan=proof),operation,token(),operation=='remove',operation=='wire')


@pytest.mark.parametrize('field',['acceptance','state','persistence_verified','current_state_verified',
                                  'document_id','schematic_id','closed','reopened'])
def test_finished_jobs_without_confirmed_disk_reload_are_not_publishable(field):
    result=dict(persistence_verified=True,current_state_verified=True,document_id='p',
                schematic_id='s',closed=True,reopened=True)
    status=dict(state='finished',acceptance='verified_persistence',result=result)
    assert jobs.verified(status,'p','s')['closed']
    (status if field in status else result).pop(field)
    with pytest.raises(ValueError):
        jobs.verified(status,'p','s')


@pytest.fixture
def copy_host(demo, tmp_path, monkeypatch):
    profile=tmp_path/'profile'
    usage_reporting.consent(profile,True)
    original=edit._inspect(demo)
    page=original['pages'][0]
    calls=[]
    @contextmanager
    def renderer(index, cancel, deadline, *, bind):
        assert bind and not index.is_relative_to(demo.parent)
        report=edit._inspect(index)
        assert report['boards']==[] and report['pcbs']==[] and report['pages']==original['pages']
        calls.append('open')
        def invoke(script,**params):
            if script==host._TREE:
                return dict(project={'id':'private'},schematics=[{'id':page['schematic'],'pages':[page]}])
            return dict(tab=page['id']+'@private')
        yield '4.1', invoke, SimpleNamespace(index=index)
        calls.append('closed')
    async def run(window,root,authorized,deadline,base,project,tab,request,token,*flags):
        assert project=='private' and authorized() and base['source_fingerprint']==original['fingerprint']
        file=window.index.parent/page['file']
        if not request:
            return {'state':'inspected'}
        if not token:
            return dict(state='planned',review_token='a'*64)
        calls.append('write')
        if token!='b'*64:
            file.write_bytes(file.read_bytes()+b'\n')
        (window.index.parent/'private.cache').write_bytes(b'do not export')
        return dict(state='verified',acceptance='verified_persistence',review_token=token,
                    readback=dict(closed=True,reopened=True,persistence_verified=True,current_state_verified=True))
    monkeypatch.setattr(host,'renderer',renderer)
    monkeypatch.setattr(jobs,'run',run)
    return profile,page,calls


def test_preview_and_export_never_touch_input_or_include_private_cache(demo,tmp_path,copy_host):
    profile,page,calls=copy_host
    original=edit._inspect(demo)
    args=(profile,demo,page['id'])
    assert edit.edit(*args)['state']=='inspected'
    preview=edit.edit(*args,data=GRAPHIC)
    assert preview['review_token']=='a'*64
    assert 'write' not in calls
    out=tmp_path/'导出'
    receipt=edit.edit(*args,data=GRAPHIC,token=preview['review_token'],output=out)
    assert edit._inspect(demo)==original and receipt['source_unchanged'] and calls[-1]=='closed'
    assert edit._inspect(receipt['output'])['fingerprint']==receipt['output_fingerprint']
    stored = json.loads((out/'receipt.json').read_text('utf8'))
    assert stored == {k:v for k,v in receipt.items() if k != 'receipt_sha256'}
    assert edit.verify(demo, out, receipt['receipt_sha256'])['receipt_hash_checked']
    assert receipt['verified_page_sha256']==edit._inspect(receipt['output'])['pages'][0]['sha256']
    assert len(receipt['editor_source_sha256'])==64 and len(receipt['source_path_sha256'])==64
    assert not (out/'private.cache').exists()
    assert calls==['open','closed','open','closed','open','write','closed']
    with pytest.raises(ValueError):
        edit.edit(*args,data=GRAPHIC,token='a'*64,output=out)


def test_bad_arguments_and_no_delta_do_not_publish_output(demo,tmp_path,copy_host):
    profile,page,calls=copy_host
    args=(profile,demo,page['id'])
    dest=tmp_path/'out'
    for options in [dict(output=dest),dict(token='a'*64),dict(token='a'*64,output=demo.parent/'nested'),
                    dict(data={},token='a'*64,output=dest),dict(data=GRAPHIC,allow_remove=True)]:
        with pytest.raises(ValueError):
            edit.edit(*args,**options)
    assert not calls
    with pytest.raises(ValueError,match='no saved delta'):
        edit.edit(*args,data=GRAPHIC,token='b'*64,output=dest)
    assert not dest.exists()


def test_input_is_utf8_and_rejects_duplicate_keys_before_open(demo,tmp_path,copy_host,capsys):
    profile,page,calls=copy_host
    changes=tmp_path/'request.json'
    args=['eprj3-edit','--open-local','--source',str(demo),'--document-id',page['id'],'--input',str(changes)]
    changes.write_text('{"operation":"remove","operation":"wire"}',encoding='utf8')
    assert project_command(args,profile)==2 and not calls
    capsys.readouterr()
    changes.write_text(json.dumps(GRAPHIC,ensure_ascii=False),encoding='utf-8-sig')
    assert project_command(args,profile)==0
    assert json.loads(capsys.readouterr().out)['state']=='planned'


@pytest.mark.parametrize('phase', ['late_write', 'cancel', 'revoke'])
def test_shutdown_change_or_cancellation_never_publishes(demo, tmp_path, copy_host, monkeypatch, phase):
    from threading import Event
    profile, page, calls = copy_host
    previous = host.renderer
    cancel = Event()
    output = tmp_path/'result'
    original = edit._inspect(demo)

    @contextmanager
    def renderer(index, *args, **kwargs):
        with previous(index, *args, **kwargs) as value:
            yield value
        if phase == 'late_write':
            file = index.parent/page['file']
            file.write_bytes(file.read_bytes() + b'\n')
        elif phase == 'cancel':
            cancel.set()
        else:
            monkeypatch.setattr(edit, 'identity', lambda _: None)

    monkeypatch.setattr(host, 'renderer', renderer)
    with pytest.raises((ValueError, PermissionError, edit.jlc_cli.JlcCliError)) as exc:
        edit.edit(profile, demo, page['id'], data=GRAPHIC, token='a'*64, output=output, cancel=cancel)
    if phase == 'late_write':
        assert 'renderer shutdown' in str(exc.value)
    if phase == 'cancel':
        assert exc.value.code == 'cancelled'
    assert calls == ['open', 'write', 'closed']
    assert not output.exists() and edit._inspect(demo)==original


def test_cancel_and_invalid_approval_stop_before_start(demo, tmp_path, copy_host):
    from threading import Event
    profile, page, calls = copy_host
    cancel = Event()
    cancel.set()
    with pytest.raises(edit.jlc_cli.JlcCliError) as exc:
        edit.edit(profile, demo, page['id'], cancel=cancel)
    assert exc.value.code == 'cancelled'
    with pytest.raises(ValueError, match='boolean'):
        edit.edit(profile, demo, page['id'], data={'operation':'remove','primitive_ids':['a']},
                  token='a'*64, output=tmp_path/'result', allow_remove=1)
    assert not calls


def test_cancel_before_publish_discards_staging_directory(demo, tmp_path, copy_host, monkeypatch):
    from threading import Event
    profile, page, calls = copy_host
    previous = edit.jlc_review._copy
    cancel = Event()
    def copy(source, report, root):
        result = previous(source, report, root)
        if root.name == 'schematic':
            cancel.set()
        return result
    monkeypatch.setattr(edit.jlc_review, '_copy', copy)
    output = tmp_path/'result'
    with pytest.raises(PermissionError, match='before publishing'):
        edit.edit(profile, demo, page['id'], data=GRAPHIC, token='a'*64, output=output, cancel=cancel)
    assert not output.exists() and not list(tmp_path.glob('exiaor-output-*'))


def test_copy_review_depends_on_source_location_and_editor_build(demo, tmp_path, copy_host, monkeypatch):
    import shutil
    profile, page, _ = copy_host
    other = tmp_path/'other'
    shutil.copytree(demo.parent, other)
    async def preview(window, root, authorized, deadline, base, project, tab, request, *rest):
        visible = dict(state='planned', sibling_ids=[], verification='folder', fingerprint='before')
        return jobs.reviewed(request, visible, dict(fingerprint='before', target_fingerprint='after'), base, 'cli')
    monkeypatch.setattr(jobs, 'run', preview)
    def review(src):
        return edit.edit(profile, src, page['id'], data=GRAPHIC)['review_token']
    token = review(demo)
    assert token == review(demo) and token != review(other/demo.name)
    monkeypatch.setattr(edit, 'runtime_build_info', lambda: dict(version='0.3.16', source_sha256='b'*64))
    assert token != review(demo)
