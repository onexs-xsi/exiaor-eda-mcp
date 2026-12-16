from copy import deepcopy
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp.schematic_placement_receipt import validate
from exiaor_eda_mcp.schematic_persistence_review import window_key


def fixture():
    service = SimpleNamespace(extensions={'s': dict(transport='official-cli', instance_id='first')})
    target = dict(session='s', project_id='p', document_id='page')
    p = dict(target, placement_job_id='a'*32, _client={'id':'client'})
    edited = dict(document=dict(id='page', project_id='p'), fingerprint='after')
    row = dict(PrimitiveId='r', ComponentType='part', Component=dict(libraryUuid='library', uuid='device'),
               Designator='R1', UniqueId='id1')
    before = dict(edited, source='before', component=[dict(id='c')], fingerprint='before')
    native = [dict(PrimitiveId='c'), dict(row, **{'$handle':'another'})]
    status = dict(target, owner={'id':'client'}, state='finished', operation='component.place',
                  placement_window_digest=window_key(service, p), created_ids=['r'], backup={'backup_id':'original'},
                  result=dict(state='needs_layout', after_fingerprint='after', fingerprint='before',
                              created=[deepcopy(row)], backup_id='original'))
    service.jobs = SimpleNamespace(status=lambda k: status if k == 'a'*32 else {})
    service.store = SimpleNamespace(get=lambda k: before if k == 'original' else {})
    return service, p, edited, native, status, before


def test_verified_receipt_preserves_layout_advisory():
    service, p, edited, native, status, _ = fixture()
    proof = validate(service, p, edited, native)
    assert proof['placement_receipt_verified'] and proof['placement_ids'] == ['r']
    assert proof['placement_layout_review_required']
    status['result']['state'] = 'completed'
    assert not validate(service, p, edited, native)['placement_layout_review_required']


@pytest.mark.parametrize('case', ['owner', 'page', 'window', 'operation', 'job_id', 'state', 'partial',
                                  'fingerprint', 'backup', 'prior', 'ids', 'extra', 'missing',
                                  'same_ref', 'library', 'duplicate', 'lost'])
def test_receipt_refuses_cross_client_windows_and_reused_ids(case):
    service, p, edited, native, status, before = fixture()
    if case == 'owner': p['_client']['id'] = 'new'
    if case == 'page': p['document_id'] = 'other'
    if case == 'window': service.extensions['s']['instance_id'] = 'second'
    if case == 'operation': status['operation'] = 'component.transform_apply'
    if case == 'job_id': p['placement_job_id'] = 'wrong'
    if case == 'state': status['state'] = 'failed'
    if case == 'partial': status['result']['state'] = 'partial'
    if case == 'fingerprint': edited['fingerprint'] = 'next'
    if case == 'backup': before['fingerprint'] = 'different'
    if case == 'prior': before['component'].append(dict(id='r'))
    if case == 'ids': status['created_ids'] = ['other']
    if case == 'extra': native.append(dict(PrimitiveId='new'))
    if case == 'missing': native.pop()
    if case == 'lost': native.pop(0)
    if case == 'same_ref': native[1]['UniqueId'] = 'swapped'
    if case == 'library': status['result']['created'][0]['Component']['libraryUuid'] = ''
    if case == 'duplicate': status['result']['created'] *= 2
    with pytest.raises(ValueError):
        validate(service, p, edited, native)
