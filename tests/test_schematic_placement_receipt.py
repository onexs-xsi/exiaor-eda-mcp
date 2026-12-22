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


@pytest.mark.parametrize('fault', [None, 'positive', 'client', 'window', 'prior', 'receipt', 'missing',
                                   'value', 'visible', 'before_save', 'closed', 'reused', 'unknown_layer'])
def test_only_acknowledged_same_window_placements_can_prove_later_reload(fault):
    from contextlib import closing
    import sqlite3
    import json
    from exiaor_eda_mcp.document_source import content_fingerprint
    from exiaor_eda_mcp.schematic_placement_receipt import pending_reload_ids

    service, p, edited, native, status, before = fixture()
    uid = 'exiaor_eda_mcp_' + 'e'*32
    native[1]['UniqueId'] = status['result']['created'][0]['UniqueId'] = uid
    row = dict(type='ATTR', id='a', properties=dict(key='Unique ID', parentId='r', value=uid,
               zIndex=None, x=None, y=None, rotation=None, keyVisible=None, valueVisible=None))
    edited.update(attr=[row], records=[row], component=[dict(id='c'),dict(id='r')])
    edited['fingerprint'] = status['result']['after_fingerprint'] = content_fingerprint(edited)
    progress = dict(validate(service, p, edited, native), backup_id='save', stage='checking_saved_source',
                    save_acknowledged=True)
    target = dict(session='s', project_id='p', document_id='page')
    params = dict(target, verification='project_export', exclusive_editor_control=True,
                  placement_job_id='a'*32, expected_fingerprint=edited['fingerprint'])
    failed = dict(target, state='failed', operation='schematic.save_reopen_verify', owner={'id':'client'},
                  progress=progress, save_window_digest=window_key(service,p), input_artifact_id='inputs',
                  backup_id='save')
    saved = deepcopy(edited)
    attr = saved['records'][0]['properties']
    attr['zIndex'] = 1 if fault == 'positive' else -5
    native.append(dict(PrimitiveId='newer'))
    if fault == 'value': attr['value'] = 'different'
    if fault == 'visible': attr['valueVisible'] = True
    if fault == 'client': p['_client']['id'] = 'other'
    if fault == 'window': service.extensions['s']['instance_id'] = 'other'
    if fault == 'prior': edited['fingerprint'] = 'stale'
    if fault == 'receipt': progress['placement_ids'] = ['c']
    if fault == 'before_save': progress['save_acknowledged'] = False
    if fault == 'closed': progress['closed'] = True
    if fault == 'reused': native[1]['UniqueId'] = 'other'
    if fault == 'unknown_layer': attr['zIndex'] = -4
    items = dict(inputs=dict(parameters=params), save=edited, original=before)
    if fault == 'missing': del items['save']
    with closing(sqlite3.connect(':memory:')) as db:
        db.execute('CREATE TABLE jobs(state TEXT, value TEXT)')
        db.execute('INSERT INTO jobs VALUES (?,?)', ('failed', json.dumps(failed)))
        service.store = SimpleNamespace(db=db, get=items.__getitem__)
        p.pop('placement_job_id')
        found = pending_reload_ids(service, p, saved, native)
        assert found == (['r'] if fault in (None, 'positive') else [])


@pytest.mark.parametrize('fault', [None, 'layer', 'visible', 'rotation', 'other_edit', 'uid', 'missing'])
def test_new_hidden_uid_placeholder_requires_exact_original_page(fault):
    from exiaor_eda_mcp.document_source import content_fingerprint
    service, p, edited, native, status, _ = fixture()
    uid = 'exiaor_eda_mcp_' + 'a' * 32
    status['result']['created'][0]['UniqueId'] = native[1]['UniqueId'] = uid
    attr = dict(key='Unique ID', value=uid, parentId='r', x=None, y=None, rotation=None,
                keyVisible=None, valueVisible=None, zIndex=None)
    edited['records'] = [dict(type='ATTR', id='a', properties=attr),
                         dict(type='COMPONENT', id='c', properties=dict(x=10))]
    status['result']['after_fingerprint'] = content_fingerprint(edited)
    attr['zIndex'] = -5
    if fault == 'layer': attr['zIndex'] = -4
    if fault == 'visible': attr['valueVisible'] = True
    if fault == 'rotation': attr['rotation'] = 90
    if fault == 'other_edit': edited['records'][1]['properties']['x'] += 1
    if fault == 'uid': attr['value'] = 'exiaor_eda_mcp_' + 'b' * 32
    if fault == 'missing': edited['records'].pop(0)
    edited['fingerprint'] = content_fingerprint(edited)
    if fault:
        with pytest.raises(ValueError):
            validate(service, p, edited, native)
    else:
        original = deepcopy(edited)
        assert validate(service, p, edited, native)['placement_uid_layers_reconciled']
        assert edited == original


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
