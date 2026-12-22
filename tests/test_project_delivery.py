from copy import deepcopy
import json
import os
from pathlib import Path
from threading import Event

import pytest

from exiaor_eda_mcp import (project_delivery as delivery, project_assets as assets, project_edit,
                            project_proof as proof, project_pages, usage_reporting)
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server
from exiaor_eda_mcp.project_commands import project_command
from test_jlc_review import demo
from test_project_edit import GRAPHIC


@pytest.fixture
def project(demo, tmp_path, monkeypatch):
    profile = tmp_path/'profile'
    usage_reporting.consent(profile, True)
    root = demo.parent
    data = json.loads(demo.read_bytes())
    data['config']['settings']['preserve'] = True
    data['profile']['pcbs']['board1'] = dict(uuid='board1', title='Board', board=next(iter(data['profile']['boards'])))
    demo.write_bytes(project_pages.encode(data))
    uid = data['config']['defaultSheet']
    group = next(iter(data['profile']['schematics']))
    for path in ('pcb/Board.epcb2','panel/F.epan2','sch/Demo/Demo.ecfg','sch/Demo/Demo.evar','attachments/a.bin'):
        dest = demo.parent/path
        dest.parent.mkdir(exist_ok=True)
        dest.write_bytes(b'asset\x00\xff')
    (root/'empty').mkdir()
    (root/'attachments'/'empty.txt').touch()
    layout = dict(schematic_id=group, pages=[dict(name='New'),dict(document_id=uid,name='Renamed')],
                  default_page='New')
    calls = []

    def measure(name, files, cancel, deadline, *, visual=False):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory(dir=tmp_path) as tmp:
            root = Path(tmp)/'native'
            assets.write(files,root)
            report = project_edit._inspect(root/name)
        groups = {group:dict(pins={},parts={},excluded=['TP1','TP2'])}
        calls.append(visual)
        return dict(version='4.1.128',groups=groups,electrical=proof.page_nets(report,files,groups),
                    labels={},verified_pages={p['id']:p['sha256'] for p in report['pages']},
                    fingerprint=report['fingerprint'])
    monkeypatch.setattr(proof,'measure',measure)
    return profile,demo,dict(layout=layout),calls


async def test_folder_ready_for_portable_delivery(project, tmp_path, capsys):
    profile,source,request,calls=project
    server=create_server(Settings(profile,18767,'local'))
    server.bind_authorization()
    args=dict(local_open='user_confirmed',source=str(source),changes=request)
    result=(await server.call_tool('eprj3_project',args)).structured_content
    assert result['state']=='planned' and calls==[False,True]
    assert result['plan']['schematics'][0]['pages'][0]['name']=='New'
    dest=tmp_path/'handoff'
    args.update(output_dir=str(dest),review_token=result['review_token'])
    applied=(await server.call_tool('eprj3_project',args)).structured_content
    assert applied['state']=='delivered' and result['plan']==applied['plan']
    assert json.loads(Path(applied['output']).read_bytes())['config']['settings']=={'preserve':True}
    assert (dest/'project/empty').is_dir()
    for path,content in assets.scan(source).items():
        if path not in applied['changed_files'] and not path.endswith('/'):
            assert (dest/'project'/path).read_bytes()==content
    moved=tmp_path/'移交'
    dest.rename(moved)
    digest=applied['receipt_sha256']
    assert project_command(['eprj3-audit','--package',str(moved),'--expected-receipt-sha256',digest],profile)==0
    assert json.loads(capsys.readouterr().out)['receipt_hash_checked']
    checked=await server.call_tool('eprj3_audit',dict(local_files='user_selected',package=str(moved),source=str(source),expected_receipt_sha256=digest))
    assert checked.structured_content['source_checked']
    with pytest.raises(ValueError,match='SHA-256'):
        assets.audit(moved,'0'*64)
    (moved/'project/attachments/a.bin').write_bytes(b'changed')
    with pytest.raises(ValueError,match='changed'):
        assets.audit(moved,digest)


@pytest.mark.parametrize('failure',['source','token','request','newfile','missing_pcb','secret','manifest','link','approval'])
def test_changed_asset_or_invalid_approval_never_opens_again(project,tmp_path,failure):
    profile,source,changes,calls=project
    token=delivery.deliver(profile,source,changes)['review_token']
    options={}
    if failure=='source':
        (source.parent/'attachments/a.bin').write_bytes(b'changed')
    elif failure=='token':
        token='x'*64
    elif failure=='request':
        changes['layout']['pages'][0]['name']='Other'
    elif failure=='newfile':
        (source.parent/'new').touch()
    elif failure=='missing_pcb':
        (source.parent/'pcb/Board.epcb2').unlink()
    elif failure=='secret':
        (source.parent/'.env').touch()
    elif failure=='manifest':
        options['expected_source_manifest_sha256']='e'*64
    elif failure=='link':
        os.link(source,source.parent/'link')
    else:
        options['allow_remove']=True
    with pytest.raises(ValueError):
        delivery.deliver(profile,source,changes,token=token,output=tmp_path/'bad',**options)
    assert len(calls)==2 and not (tmp_path/'bad').exists()


def test_page_removal_requires_both_explicit_approvals(project,tmp_path):
    profile,source,changes,_=project
    layout=changes['layout']
    layout['remove_ids']=[layout['pages'].pop()['document_id']]
    plan=delivery.deliver(profile,source,changes)
    assert all(plan['plan']['approvals'].values())
    with pytest.raises(ValueError,match='approval'):
        delivery.deliver(profile,source,changes,token=plan['review_token'],output=tmp_path/'bad',allow_remove=True)
    ok=delivery.deliver(profile,source,changes,token=plan['review_token'],output=tmp_path/'new',
                        allow_remove=True,allow_connectivity=True)
    assert assets.audit(tmp_path/'new',ok['receipt_sha256'],source=source)['pages']==1


def test_no_output_after_partial_edit_or_cancellation(project, tmp_path, monkeypatch):
    profile,source,request,_=project
    doc=request['layout']['pages'][1]['document_id']
    request['edits']=[dict(document_id=doc,steps=[GRAPHIC]),dict(new_page='New',steps=[GRAPHIC])]
    before=assets.manifest(assets.scan(source))
    count=0
    def edit(profile,index,uid,**kw):
        nonlocal count
        count+=1
        if count==2:
            raise ValueError('interrupted')
        page=next(p for p in project_edit._inspect(index)['pages'] if p['id']==uid)
        return dict(eda_version='4.1.128',state='planned',verified_page_sha256=page['sha256'],step_receipts=[{}],
                    schematic_id=page['schematic'],plan=dict(electrical=dict(after={}))),page['file'],(index.parent/page['file']).read_bytes()
    monkeypatch.setattr(project_edit,'edit',edit)
    with pytest.raises(ValueError,match='interrupted'):
        delivery.deliver(profile,source,request)
    assert assets.manifest(assets.scan(source))==before
    event=Event()
    event.set()
    with pytest.raises(ValueError):
        delivery.deliver(profile,source,request,cancel=event)
    assert count==2


@pytest.mark.parametrize('bad', [dict(edits=[dict(steps=[GRAPHIC])]),dict(unknown=True),
                                dict(edits=[dict(new_page='A',document_id='id',steps=[GRAPHIC])]),
                                dict(edits=[dict(document_id='id',steps=[GRAPHIC]*12)]*3)])
def test_invalid_blocks(bad):
    with pytest.raises(ValueError):
        delivery.validate(bad)


def test_net_changes_outside_target_and_unexpected_identity_fail():
    before=dict(version='v',electrical=dict(pages=[dict(document_id='a',schematic_id='s',parts=['R1'],
                                                        pins={'R1.1':'VCC'})]),
                groups={'s':dict(parts={'R1':'u'},pins={'R1.1':'VCC'},excluded=[])})
    after=deepcopy(before)
    after['groups']['s']['parts']['R1']='x'
    with pytest.raises(ValueError,match='identity'):
        proof.compare(before,after,set(),{})
    after['electrical']['pages'][0]['pins']['R1.1']='GND'
    with pytest.raises(ValueError,match='endpoint'):
        proof.compare(before,after,set(),{})
    with pytest.raises(ValueError,match='pins'):
        proof.compare(before,before,{'a'},{'s':{'R1.1':'BAD'}})


def test_mixed_native_exports_select_exactly_one_netlist():
    report=dict(pages=[dict(schematic='g', components=[])],exports=[
        dict(kind='pdf',schematic='g',file='one.pdf'),dict(kind='netlist',schematic='g',file='group.enet')])
    files={'group.enet':b'{"components":{}}'}
    assert proof.project_net_diff.groups_from_exports(report,files)['g']['pins']=={}
    report['exports'].append(report['exports'][-1])
    with pytest.raises(ValueError,match='Ambiguous'):
        proof.project_net_diff.groups_from_exports(report,files)


def test_name_reuse_does_not_join_unrelated_schematics():
    pages,files,groups=[],{},{}
    for n,group in enumerate(['s','s','t']):
        uid,ref=str(n),'R'+str(n+1)
        files[uid]=project_pages.blank(uid,group,uid,n+1,'c')
        pages.append(dict(components=[dict(ref=ref)],id=uid,file=uid,schematic=group))
        groups.setdefault(group,dict(pins={}))['pins']['%s.1'%ref]='GND'
    nets=proof.page_nets(dict(pages=pages),files,groups)
    assert nets['shared_nets']==[dict(schematic_id='s',net='GND',pages={'0':['R1.1'],'1':['R2.1']})]


def test_pdf_visibility_requires_review_when_extracted_text_differs(monkeypatch,demo):
    import pypdf
    from types import SimpleNamespace
    page=project_edit._inspect(demo)['pages'][0]
    sheet=(demo.parent/page['file']).read_bytes()
    for text,warning in [('DEMO_SIGNAL',False),('OTHER',True)]:
        monkeypatch.setattr(pypdf,'PdfReader',lambda *args,**kw:SimpleNamespace(
            pages=[SimpleNamespace(extract_text=lambda **kw:text)]))
        assert proof.pdf_labels(page,sheet,b'')[0]['review_required'] is warning
    hidden=sheet.replace(b'"valueVisible":true',b'"valueVisible":false')
    monkeypatch.setattr(pypdf,'PdfReader',lambda *args,**kw:SimpleNamespace(
        pages=[SimpleNamespace(extract_text=lambda **kw:'DEMO_SIGNAL')]))
    assert proof.pdf_labels(page,hidden,b'')[0]['review_required']


def test_final_manifest_change_or_revocation_blocks_publish(project,monkeypatch,tmp_path):
    profile,source,request,_=project
    preview=delivery.deliver(profile,source,request)
    original=assets.audit
    def revoke(*args,**kwargs):
        result=original(*args,**kwargs)
        usage_reporting.consent(profile,False)
        return result
    monkeypatch.setattr(assets,'audit',revoke)
    with pytest.raises(PermissionError):
        delivery.deliver(profile,source,request,token=preview['review_token'],output=tmp_path/'out')
    assert not (tmp_path/'out').exists()


async def test_placement_reads_sibling_designators_without_activating_tabs(project,tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from exiaor_eda_mcp.placement_workflows import _designators
    from exiaor_eda_mcp.jlc_hidden import PrivateWindow

    profile,src,changes,_=project
    files=assets.scan(src)
    data,_=delivery.prepare(src,files,changes,'test')
    assets.write(files,tmp_path/'scratch')
    window=PrivateWindow('session',23,tmp_path/'scratch'/src.name)
    w=SimpleNamespace(service=SimpleNamespace(cli_host=SimpleNamespace(_private_window=window)),
                      api=AsyncMock(return_value=[dict(Designator='TP3')]))
    target=dict(document_id=data['config']['defaultSheet'],session='session',components=[dict(designator='R10')])
    assert await _designators(w,target)==({'TP1','TP2','TP3'},None)
    for fields in (dict(session='other'),dict(document_id='unknown'),
                   dict(components=[dict(designator='tp2')]),
                   dict(components=[dict(designator='R3'),dict(designator='r3')])):
        with pytest.raises(ValueError):
            await _designators(w,{**target,**fields})


def test_complete_layout_limit_and_omitted_removals(project):
    profile,source,request,_=project
    changes=request['layout']
    changes['pages']+=[dict(name=f'A{n}') for n in range(14)]
    result=delivery.deliver(profile,source,request)
    assert len(result['plan']['schematics'][0]['pages'])==16
    changes['pages'].append(dict(name='overflow'))
    with pytest.raises(ValueError):
        delivery.deliver(profile,source,request)
    changes['pages']=[dict(name='A')]
    with pytest.raises(ValueError):
        delivery.deliver(profile,source,request)


def test_rejected_delivery_when_inputs_mutate_during_measurement(project,monkeypatch):
    profile,source,changes,_=project
    original=proof.measure
    def measure(*args,**kw):
        if kw.get('visual'):
            (source.parent/'attachments/a.bin').write_bytes(b'edited')
        return original(*args,**kw)
    monkeypatch.setattr(proof,'measure',measure)
    with pytest.raises(ValueError,match='changed'):
        delivery.deliver(profile,source,changes)


def test_tampered_output_during_staging_is_not_published(project,monkeypatch,tmp_path):
    profile,source,changes,_=project
    plan=delivery.deliver(profile,source,changes)
    original=assets.write
    def write(files,root):
        original(files,root)
        if root.name=='project':
            (root/'pcb/Board.epcb2').write_bytes(b'late change')
    monkeypatch.setattr(assets,'write',write)
    with pytest.raises(ValueError,match='changed'):
        delivery.deliver(profile,source,changes,token=plan['review_token'],output=tmp_path/'failed')
    assert not (tmp_path/'failed').exists()


@pytest.mark.parametrize('text,visible,count,wire,review', [
    ('TX', True, 1, False, False),
    ('TX\nTX', True, 2, False, False),
    ('TX', True, 2, False, True),
    ('TX\nTX', True, 1, False, True),
    ('UTX', True, 1, False, True),
    ('', None, 1, False, True),
    ('TX', False, 1, False, True),
    ('TX', 1, 1, False, True),
    ('TX', True, 1, True, True),
    ('TX', True, 0, False, False),
])
def test_port_text_requires_explicit_visibility_and_distinct_lines(monkeypatch, text, visible, count, wire, review):
    from types import SimpleNamespace
    import pypdf
    monkeypatch.setattr(pypdf, 'PdfReader', lambda *a, **kw: SimpleNamespace(
        pages=[SimpleNamespace(extract_text=lambda **kw: text)]))
    rows = dict(COMPONENT={}, ATTR={}, WIRE={'wire': {}})
    for n in range(count+1):
        key = str(n)
        rows['COMPONENT'][key] = {}
        rows['ATTR']['s'+key] = dict(parentId=key, key='Symbol', value='port' if n < count else 'flag')
        rows['ATTR']['n'+key] = dict(parentId=key, key='Name', value='TX', valueVisible=visible)
    if wire:
        rows['ATTR']['wire'] = dict(parentId='wire', key='NET', value='TX', valueVisible=True)
    symbols = {k: {'META': {'META': {'docType': v}}} for k,v in [('flag', 18), ('port', 19)]}
    monkeypatch.setattr(proof.eprj3, '_documents', lambda _: {'SCH_PAGE': {'page': rows}, 'SYMBOL': symbols})
    labels = proof.pdf_labels({'id': 'page'}, b'', b'')
    ports = [item for item in labels if item.get('kind') == 'port']
    if not count:
        assert not labels
    else:
        assert len(ports) == 1 and ports[0]['ports'] == count
        assert ports[0]['review_required'] is review
        assert ports[0]['pdf_text_count'] == text.splitlines().count('TX')



def test_pdf_labels_on_one_baseline_do_not_hide_each_other(monkeypatch, demo):
    import pypdf
    from types import SimpleNamespace
    page = project_edit._inspect(demo)['pages'][0]

    def extract(*, visitor_text):
        visitor_text('OTHER')
        visitor_text(' DEMO_SIGNAL')
        return 'OTHER DEMO_SIGNAL'

    monkeypatch.setattr(pypdf, 'PdfReader', lambda *a, **kw: SimpleNamespace(
        pages=[SimpleNamespace(extract_text=extract)]))
    labels = proof.pdf_labels(page, (demo.parent/page['file']).read_bytes(), b'')
    assert labels[0]['pdf_text_found'] and not labels[0]['review_required']
