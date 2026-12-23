"""V4 switch layers are a closed template, never a general z-order exception."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from exiaor_eda_mcp import embedded_devices, schematic_export_reload as reload
from exiaor_eda_mcp import schematic_live_inventory as inventory, schematic_persistence_review as review
from exiaor_eda_mcp import schematic_project_evidence as evidence, schematic_replacement_receipt as receipt
from exiaor_eda_mcp.schematic_reload_templates import _SWITCH_FIELDS
from exiaor_eda_mcp.schematic_reopen import component_digest
from exiaor_eda_mcp.switch_replacement import TARGET
from test_schematic_export_reload import source


def switches():
    rows = dict(COMPONENT={}, ATTR={})
    parts = []
    for i, key in enumerate(('first','second')):
        ref = dict(uuid='c'*16, name=TARGET, libraryUuid='lib')
        symbol = dict(ref,uuid='a'*16)
        uid = 'uid-' + key
        part = dict(PrimitiveId=key, ComponentType='part', Component=ref, Symbol=symbol, UniqueId=uid,
                    ManufacturerId=TARGET, SupplierId='C2826937', Designator='K'+str(i+1),
                    SubPartName=TARGET+'.1', Rotation=180, Mirror=False)
        parts.append(part)
        cache = dict(name='',uuid=ref['uuid'],source='')
        rows['COMPONENT'][key] = dict(partId=TARGET+'.1',x=20,y=-40-80*i,rotation=180,
                                      attrs=dict(DeviceName=json.dumps(cache)))
        values = {'Supplier Part':'C2826937', 'Manufacturer Part':TARGET, 'Symbol':symbol['uuid'],
                  'Device':'', 'Designator':part['Designator'], 'Unique ID':uid, 'Name':'={Manufacturer Part}'}
        for z, name in enumerate(_SWITCH_FIELDS, 12):
            visible = name in ('Name','Designator')
            rows['ATTR'][key+str(z)] = dict(parentId=key,key=name,value=values.get(name),zIndex=z,
                x=10 if visible else None,y=-35 if visible else None,rotation=None,keyVisible=None,
                valueVisible=True if visible else None)
    out, current = deepcopy(rows), deepcopy(rows)
    for row in current['COMPONENT'].values():
        row['attrs']['isSwitchClose'] = False
    for aid, field in current['ATTR'].items():
        z = field['zIndex']
        if z in (15,28,29,30,49,50,51):
            out['ATTR'][aid]['zIndex'] = -1 if z == 15 else z-11
        if z <= 19:
            field['strikeout'] = False
        if z >= 19:
            field['zIndex'] = 70-z
    return rows, current, out, parts


@pytest.mark.parametrize('fault', [None, 'wrong_saved_layer','wrong_reopened_layer','changed_hidden',
                                  'visible','missing','other_part','wrong_uid','ordinary','strikeout',
                                  'other_name','missing_visibility','unrelated','visible_order','cache'])
def test_exact_switch_template_and_two_immutable_sources(fault):
    prior, after, stored, parts = switches()
    uids = {p['PrimitiveId']:p['UniqueId'] for p in parts}
    if fault == 'wrong_saved_layer': stored['ATTR']['first29']['zIndex'] = 19
    if fault == 'wrong_reopened_layer': after['ATTR']['first29']['zIndex'] = 63
    if fault == 'changed_hidden':
        for doc in (prior, after, stored): doc['ATTR']['first28']['value'] = 'populated'
    if fault == 'visible':
        for doc in (prior, after, stored): doc['ATTR']['second15']['valueVisible'] = True
    if fault == 'missing':
        for doc in (prior, after, stored): del doc['ATTR']['first35']
    if fault == 'other_part': parts[0]['ManufacturerId'] = 'different'
    if fault == 'wrong_uid': uids['first'] = 'different'
    if fault == 'ordinary': uids.clear()
    if fault == 'strikeout': after['ATTR']['first18']['strikeout'] = True
    if fault == 'other_name':
        for doc in (prior, after, stored): doc['ATTR']['first31']['key'] = 'New field'
    if fault == 'missing_visibility':
        for doc in (prior, after, stored): del doc['ATTR']['first30']['keyVisible']
    if fault == 'unrelated': after['COMPONENT']['first']['x'] += 1
    if fault == 'visible_order': after['ATTR']['second47']['zIndex'] = 2
    if fault == 'cache': after['COMPONENT']['first']['attrs']['isSwitchClose'] = True
    args = source(prior), source(after), stored, parts
    original = deepcopy(args)
    if fault:
        with pytest.raises(ValueError):
            reload.verify(*args,switch_uids=uids)
    else:
        proof = reload.verify(*args,switch_uids=uids)
        assert proof['verified_switch_templates'] == ['first','second']
        assert len(proof['attributes']) == 78
    assert args == original


@pytest.mark.parametrize('fault',[None,'wrong_error','ack','wire','component','export','wrong_client',
                                  'wrong_window','wrong_backup','wrong_apply','previous','extra','lost','unstable'])
async def test_read_only_switch_receipt_review(monkeypatch, fault):
    prior, after, stored, parts = switches()
    original, current = source(prior), source(after)
    client = {'id':'owner'}
    session = dict(session='window',project_id='project',document_id='page')
    p = dict(session,_client=client)
    service = SimpleNamespace(extensions={'window':dict(transport='official-cli',instance_id='test')})
    params = dict(session,verification='project_export',exclusive_editor_control=True,
                  expected_fingerprint=original['fingerprint'], replacement_job_id='b'*32)
    chain = dict(replacement_receipt_verified=True,replacement_job_id='b'*32,edit_backup_id='edit',
                 verified_switch_ids=['first','second'],replacement_ids=['first','second'],
                 previous_switch_verified=True,previous_switch_job_id='a'*32,previous_switch_backup_id='old')
    digest = evidence.projection(original['source'],stored,parts)['exported_page_digest']
    progress = dict(chain, stage='reading_reopened_page',backup_id='backup',save_acknowledged=True,
                    saved_export_checked=True,saved_component_digest=component_digest(parts),
                    saved_export_digest=digest,saved_wire_digest='f'*64,close_acknowledged=True,
                    closed=True,reopen_acknowledged=True)
    job = dict(session,state='failed',operation='schematic.save_reopen_verify',owner=client,
               error='ValueError: Unconfirmed attribute change in project export',backup_id='backup',
               save_window_digest=review.window_key(service,p),progress=progress)
    group = dict(uuid='sch',parentProjectUuid='project',page=[dict(uuid='page')])
    w = SimpleNamespace(store=SimpleNamespace(get=lambda key:original),service=service,
                        api=AsyncMock(side_effect=[parts,group,parts]),capture=AsyncMock(return_value=current))
    pairs = {c['PrimitiveId']:dict(attributes={'Unique ID':c['UniqueId']}) for c in parts}
    monkeypatch.setattr(receipt,'validate',Mock(return_value=(chain,pairs)))
    checked = Mock()
    monkeypatch.setattr(receipt,'check_reopened_switches',checked)
    monkeypatch.setattr(evidence,'location',AsyncMock(return_value='index'))
    monkeypatch.setattr(evidence,'documents',AsyncMock(return_value={'SCH_PAGE':{'page':stored}}))
    monkeypatch.setattr(inventory,'sample',AsyncMock(side_effect=[({},[]),({},[1] if fault=='unstable' else [])]))
    def bindings(docs,doc,src,parts,pins,wires,**kw):
        return dict(wire_digest='f'*64,wire_count=len(wires),pin_count=8)
    monkeypatch.setattr(embedded_devices,'verify_bindings',bindings)
    if fault == 'wrong_error': job['error']='other'
    if fault == 'ack': progress['closed']=False
    if fault == 'wire': progress['saved_wire_digest']='0'*64
    if fault == 'component': progress['saved_component_digest']='0'*64
    if fault == 'export': progress['saved_export_digest']='0'*64
    if fault == 'wrong_client': job['owner']={'id':'other'}
    if fault == 'wrong_window': job['save_window_digest']='other'
    if fault == 'wrong_backup': progress['backup_id']='other'
    if fault == 'wrong_apply': params['replacement_job_id']='x'*32
    if fault == 'previous': progress['previous_switch_job_id']='x'*32
    if fault == 'extra': params['allow_schematic_save_all']=True
    if fault == 'lost': del progress['previous_switch_verified']
    before = deepcopy((job,original,current,params))
    call = review._review_export(w,p,job,params,current)
    if fault:
        with pytest.raises(ValueError):
            await call
    else:
        proof = await call
        assert proof['switch_contacts_verified'] and proof['saved_wire_digest_verified']
        assert proof['previous_switch_verified'] and proof['reopen_verified'] and not proof['replayed']
        checked.assert_called_once()
    assert (job,original,current,params)==before
