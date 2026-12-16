from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp import schematic_replacement_receipt as receipt
from exiaor_eda_mcp.schematic_persistence_review import window_key
from exiaor_eda_mcp.schematic_reopen import component_digest


def source(ids):
    rows = []
    for key in ids:
        rows.append(('COMPONENT', key, dict(partId='old'+key)))
        for k, v in {'Designator':'R'+key, 'Device':'device', 'Symbol':'symbol', 'Unique ID':'id'+key}.items():
            rows.append(('ATTR', key+k, dict(parentId=key, key=k, value=v)))
    return '|\n'.join(json.dumps(dict(type=t, id=i)) + '||' + json.dumps(data) for t, i, data in rows)


def sample(remapped=False):
    service = SimpleNamespace(extensions={'s': dict(transport='official-cli', instance_id='first')})
    location = dict(session='s', project_id='p', document_id='page')
    p = dict(location, replacement_job_id='a'*32, _client={'id':'client'})
    document = dict(id='page', project_id='p')
    edited = dict(document=document, fingerprint='done')
    native = []
    items, selections = [], []
    ids = ['1','2']
    data = {}
    previous = 'first'
    for n, old in enumerate(['1','2']):
        before = 'b'+old
        data[before] = dict(document=document, source=source(ids), fingerprint=previous)
        new = old + 'n' if remapped else old
        ids[n] = new
        original = dict(Designator='R'+old, UniqueId='id'+old, X=20, Y=30, Mirror=False, Rotation=0,
                        AddIntoBom=True, AddIntoPcb=True)
        dev = dict(libraryUuid='lib', uuid='inst'+old, name='resistor')
        pack = dict(name='R0603')
        part = dict(original, PrimitiveId=new, ComponentType='part', Component=dev, Footprint=pack,
                    SupplierId='C1', SubPartName='R.1')
        native.append(part)
        target = dict(library_uuid='lib', name='resistor', subpart='R.1', identity_properties={'SupplierId':'C1'})
        selections.append(dict(primitive_id=old, original=original, target=target))
        now = 'next' if n == 0 else 'done'
        items.append(dict(state='replaced', primitive_id=new, original_primitive_id=old, connectivity_verified=True,
                          backup_id=before, device=deepcopy(dev), footprint=pack, fingerprint=now, before_fingerprint=previous))
        previous = now
    data['plan'] = dict(document=document, fingerprint='first', items=selections)
    result = dict(state='replaced', plan_id='plan', after_fingerprint='done', backup_id='b1', items=items,
                  planned_count=2, completed_count=2, current_state_verified=True, connectivity_verified=True)
    status = dict(location, owner={'id':'client'}, state='finished', operation='schematic.component_replace.apply',
                  replacement_window_digest=window_key(service,p), replacement_plan_id='plan', backup={'backup_id':'b1'},
                  replacement_component_digest=component_digest(native), result=result)
    service.jobs = SimpleNamespace(status=lambda k: status if k == 'a'*32 else {})
    service.store = SimpleNamespace(get=lambda key, **kw: data[key])
    return service, p, edited, native, status, data


@pytest.mark.parametrize('remapped', [True, False])
def test_batch_proves_all_before_and_after_identities(remapped):
    service, p, edited, native, status, data = sample(remapped)
    checks, pairs = receipt.validate(service, p, edited, native)
    assert checks['replacement_receipt_verified'] and checks['edit_backup_id'] == 'b1'
    assert set(checks['replacement_ids']) == {c['PrimitiveId'] for c in native}
    assert [v['original_id'] for v in pairs.values()] == ['1', '2']
    assert pairs[native[0]['PrimitiveId']]['attributes']['Unique ID'] == 'id1'


@pytest.mark.parametrize('case', ['window','plan','owner','session','state','unfinished','attention','old',
                                  'fp','edited','chain','no_proof','plan_item','lost','overlap','device',
                                  'target','native','backup','bad_id','pin_proof','footprint','part'])
def test_invalid_history_cannot_authorize_saving(case):
    service, p, edited, native, status, data = sample(True)
    result = status['result']
    items = result['items']
    if case == 'window': service.extensions['s']['instance_id'] = 'new'
    if case == 'plan': status['replacement_plan_id'] = 'other'
    if case == 'owner': p['_client']['id'] = 'other'
    if case == 'session': status['session'] = 'other'
    if case == 'state': result['state'] = 'partial'
    if case == 'unfinished': status['state'] = 'running'
    if case == 'attention': result['requires_attention'] = True
    if case == 'old': data['b1']['source'] = source(['2'])
    if case == 'fp': result['after_fingerprint'] = 'stale'
    if case == 'edited': edited['fingerprint'] = 'other'
    if case == 'chain': data['b2']['fingerprint'] = 'drift'
    if case == 'no_proof': del status['replacement_component_digest']
    if case == 'plan_item': data['plan']['items'][0]['original']['UniqueId'] = 'other'
    if case == 'lost': items.pop()
    if case == 'overlap': items[1]['primitive_id'] = items[0]['primitive_id']
    if case == 'device': items[0]['device']['uuid'] = 'other'
    if case == 'target': data['plan']['items'][0]['target']['identity_properties']['SupplierId'] = 'other'
    if case == 'native': native.append({'PrimitiveId':'other'})
    if case == 'backup': result['backup_id'] = 'b2'
    if case == 'bad_id': p['replacement_job_id'] = 'bad'
    if case == 'pin_proof': items[1]['connectivity_verified'] = False
    if case == 'footprint': items[0]['footprint'] = {'name':'other'}
    if case == 'part': data['plan']['items'][1]['target']['subpart'] = 'other'
    with pytest.raises(ValueError):
        receipt.validate(service,p,edited,native)


@pytest.mark.asyncio
async def test_staged_old_instance_must_disappear_from_disk(monkeypatch):
    service, p, edited, native, *_ = sample(True)
    _, pairs = receipt.validate(service,p,edited,native)
    service.cli_host = SimpleNamespace(active_index=AsyncMock(return_value='index'))
    w = SimpleNamespace(service=service)
    page = dict(COMPONENT={'1n':{},'2n':{}}, ATTR={'a':{'parentId':'1'}})
    monkeypatch.setattr(receipt.embedded_devices, '_saved', lambda *args: {'SCH_PAGE':{'page':page}})
    with pytest.raises(ValueError, match='obsolete'):
        await receipt.check_disk(w,p,'g',native,pairs)
    page['ATTR'].clear()
    await receipt.check_disk(w,p,'g',native,pairs)
