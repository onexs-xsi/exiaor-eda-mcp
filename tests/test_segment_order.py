"""Order-only changes must account for the complete old wire proof."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import json

import pytest

from exiaor_eda_mcp import embedded_devices as ed, marker_conversion_job as markers
from exiaor_eda_mcp import schematic_persistence_review as review, schematic_project_evidence as evidence
from exiaor_eda_mcp import schematic_live_inventory as inventory
from exiaor_eda_mcp.document_source import content_fingerprint, parse_source
from exiaor_eda_mcp.schematic_reopen import component_digest
from exiaor_eda_mcp.store import fingerprint
from test_schematic_persistence_job import DOC, OWNER, TARGET, Native, service, submit


def source(reverse=False):
    rows = [('DOCHEAD', None, dict(docType='SCH_PAGE', uuid='a')), ('WIRE','w',{})]
    lines = [('LINE', key, dict(lineGroup='w', startX=x, startY=-y, endX=10, endY=-10))
             for key, x, y in [('l',0,10), ('t',10,20), ('r',20,10), ('b',10,0)]]
    if reverse:
        lines[:2] = lines[1::-1]
    return '|\n'.join(json.dumps(dict(type=t, id=k) if k else dict(type=t))+'||'+json.dumps(v)
                      for t,k,v in rows + lines)


def wire(reverse=False, nested=False):
    segments = [[0,10,10,10],[10,20,10,10],[20,10,10,10],[10,0,10,10]]
    if reverse:
        segments[:2] = segments[1::-1]
    return dict(PrimitiveId='w', Net='KEY', Line=segments if nested else sum(segments, []), LineWidth=1)


def proof(row):
    return dict(wire_count=1, pin_count=0, all_parts_verified=True, wire_digest=fingerprint({'w':row}))


@pytest.mark.parametrize('nested',[True,False])
@pytest.mark.parametrize('fault',[None,'style','net','missing','extra','reverse','duplicate','pin',
                                  'source','unchanged','other_type','bad_order','wrong_id','shape'])
async def test_recheck_accounts_for_every_original_byte(monkeypatch,nested,fault):
    expected = proof(wire(nested=nested))
    row = wire(True, nested)
    after = source(True)
    if fault == 'style': row['LineWidth'] = 2
    if fault == 'net': row['Net'] = 'OTHER'
    if fault == 'missing': row['Line'].pop()
    if fault == 'extra': row['Line'] *= 2
    if fault == 'reverse': row['Line'] = list(reversed(row['Line']))
    if fault == 'duplicate':
        size = 1 if nested else 4
        row['Line'][:size] = row['Line'][size:size*2]
    if fault == 'source': after = after.replace('"startX": 0', '"startX": 5')
    if fault == 'unchanged': after = source()
    if fault == 'other_type': row['Line'][0] = 'invalid'
    if fault == 'bad_order': row['Line'] = row['Line'][1:] + row['Line'][:1]
    if fault == 'wrong_id': row['PrimitiveId'] = 'other'
    if fault == 'shape': row = wire(True,not nested)
    actual = proof(row)
    if fault == 'pin': actual['pin_count'] = 1
    original = deepcopy((expected,actual,row))
    monkeypatch.setattr(ed,'measure',AsyncMock(return_value=(actual,{},[row])))
    call = ed.recheck(None,{},after,expected,[],previous_source=source())
    if fault:
        with pytest.raises(ed.ProofMismatch):
            await call
    else:
        assert await call == ['w']
    assert original == (expected,actual,row)


class Project(Native):
    async def __call__(self, session, action, p, **kwargs):
        path = p.get('path')
        if path == 'sys_FileManager.getDocumentSource':
            return source(self.reopened)
        if path == 'sch_PrimitiveComponent.getAllPrimitiveId':
            return []
        if path == 'sch_SourceDocument.getPersistState':
            return dict(ok=True, value={'isFolder':False})
        if action == 'schematic.native' and p['mode'] == 'persist':
            return dict(document=DOC, persistence=dict(state='not_applicable'))
        if path == 'dmt_Schematic.getCurrentSchematicInfo':
            return dict(uuid='sch',parentProjectUuid='project',page=[{'uuid':'a'}])
        return await super().__call__(session,action,p,**kwargs)


async def test_new_export_save_reopen_requires_the_exact_prior_digest(service,monkeypatch):
    service.call = Project(service)
    monkeypatch.setattr(ed,'capture',AsyncMock(return_value=proof(wire())))
    monkeypatch.setattr(ed,'measure',AsyncMock(return_value=(proof(wire(True)),{},[wire(True)])))
    monkeypatch.setattr(evidence,'compare_export',AsyncMock(return_value=dict(exported_page_digest='1'*64)))
    status = await submit(service, expected_fingerprint=content_fingerprint(parse_source(source(), DOC,'sch')),
                          verification='project_export')
    assert status['state'] == 'finished', status.get('error')
    assert status['result']['verified_wire_permutations'] == ['w']
    assert status['progress']['saved_wire_digest'] == proof(wire())['wire_digest']
    assert status['result']['editor_roundtrip_verified']
    assert service.call.writes == ['save','close','open']


def snapshot(reverse):
    page = parse_source(source(reverse),DOC,'sch')
    page['fingerprint'] = content_fingerprint(page)
    return page


@pytest.mark.parametrize('fault',[None,'another_error','missing_ack','another_owner','another_window','changed_export',
                                  'new_receipt','another_group','another_plan','unstable','changed_source','multi',
                                  'missing_component_digest','changed_net','other_stage','unrelated_wire','placement'])
async def test_legacy_review_is_read_only_and_scoped(service,monkeypatch,fault):
    before, after = snapshot(False), snapshot(True)
    p = dict(TARGET,_client=OWNER)
    ident = markers._identity(service,p)
    plan = dict(identity=ident,review=dict(repair={},joins=[dict(retain='w')]))
    params = dict(TARGET,verification='project_export',expected_fingerprint=before['fingerprint'],
                  exclusive_editor_control=True)
    receipt = dict(after_fingerprint=before['fingerprint'])
    page = {'WIRE':{'w':{}}, 'LINE':{row['id']:row['properties'] for row in before['line']}}
    digest = evidence.projection(before['source'],page)['exported_page_digest']
    progress = dict(stage='checking_readback',backup_id='backup',save_acknowledged=True,saved_export_checked=True,
                    saved_export_digest=digest,saved_component_digest=component_digest([]),closed=True,
                    close_acknowledged=True,reopen_acknowledged=True)
    job = dict(TARGET,operation='schematic.save_reopen_verify',state='failed',owner=OWNER,
               save_window_digest=ident['window'],backup_id='backup',input_artifact_id='input',progress=progress,
               error='ProofMismatch: Embedded device verification failed: component, pin, wire or project changed (wire_digest)')
    group = dict(uuid='sch',parentProjectUuid='project',page=[dict(uuid='a')])
    observed = wire(True)
    if fault == 'another_error': job['error'] += ', pin_digest'
    if fault == 'missing_ack': progress['closed'] = False
    if fault == 'another_owner': job['owner'] = dict(id='other')
    if fault == 'another_window': job['save_window_digest'] = 'other'
    if fault == 'changed_export': progress['saved_export_digest'] = '2'*64
    if fault == 'new_receipt': progress['saved_wire_digest'] = '0'*64
    if fault == 'another_group': plan['review']['joins'][0]['retain'] = 'other'
    if fault == 'another_plan': receipt['after_fingerprint'] = 'other'
    if fault == 'changed_source': after['fingerprint'] = '3'*64
    if fault == 'multi': group['page'].append(dict(uuid='b'))
    if fault == 'missing_component_digest': progress.pop('saved_component_digest')
    if fault == 'changed_net': observed['Net'] = 'other'
    if fault == 'other_stage': progress['stage'] = 'saving'
    if fault == 'unrelated_wire': after = snapshot(False)
    if fault == 'placement': params['placement_job_id'] = 'x'
    original = deepcopy((plan,job,before,after,receipt))
    items = {'backup':before,'input':dict(parameters=params)}
    w = SimpleNamespace(service=service,store=SimpleNamespace(get=lambda key,**kw:items[key]),
                        api=AsyncMock(side_effect=[[],group,[]]),capture=AsyncMock(return_value=after))
    monkeypatch.setattr(evidence,'location',AsyncMock(return_value='index'))
    monkeypatch.setattr(evidence,'documents',AsyncMock(return_value={'SCH_PAGE':{'a':page}}))
    other = dict(observed,LineWidth=2) if fault == 'unstable' else observed
    monkeypatch.setattr(inventory,'sample',AsyncMock(side_effect=[({},[observed]),({},[other])]))
    def bindings(docs,doc,source,parts,pins,wires,**kwargs):
        if wires[0]['Net'] != 'KEY':
            raise ValueError('Changed net')
        return proof(wires[0])
    monkeypatch.setattr(ed,'verify_bindings',bindings)
    call = markers._review_reopened_wires(w,p,plan,after,job,receipt)
    if fault:
        with pytest.raises(ValueError):
            await call
    else:
        prior, report = await call
        assert prior == before and report['reopen_verified'] and report['current_export_verified']
        assert report['original_job_unchanged'] and not report['replayed']
        assert report['wire_order_review'] == dict(reordered_wire_ids=['w'],original_native_wire_digest_available=False)
    assert original == (plan,job,before,after,receipt) and not service.call.writes
