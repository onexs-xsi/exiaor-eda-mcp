"""Non-folder reload checks use exported coordinates and preserve the original receipt."""
from copy import deepcopy
import json

import pytest

from exiaor_eda_mcp import schematic_export_reload as reload
from exiaor_eda_mcp.schematic_persistence_review import _export_review_allowed
from test_schematic_pose import snapshot


def source(data):
    return snapshot('|\n'.join(json.dumps(dict(type=kind, id=key)) + '||' + json.dumps(value)
                               for kind, rows in data.items() for key, value in rows.items()))


@pytest.mark.parametrize('fault', [None, 'not_placed', 'wrong_uid', 'subpart', 'other_device', 'foreign_cache',
                                    'value', 'strikeout', 'moved', 'reordered', 'tie', 'export', 'z', 'removed'])
def test_exported_library_template_renumbering_requires_native_identity_and_label_order(fault):
    ref = dict(libraryUuid='public', uuid='a'*16, name='Capacitor')
    uid = 'exiaor_eda_mcp_' + 'c'*32
    component = dict(PrimitiveId='c', ComponentType='part', Component=ref, Designator='C1',
                     SubPartName='cap', UniqueId=uid, Symbol=dict(uuid='b'*16))
    fields = {
        'Unique ID': (-5, 32, uid), 'Device': (-2, 5, ref['uuid']), 'Symbol': (1, 8, 'b'*16),
        'Designator': (2, 9, 'C1'), 'Name': (30, 28, None), 'Group ID': (33, 34, None),
        'Tolerance': (23, 21, '10%'), 'Manufacturer': (14, 12, 'Example')}
    prior = dict(COMPONENT={'c': dict(partId='cap', x=20, y=-40, attrs={'DeviceName': None})}, ATTR={})
    for key, (before, _, value) in fields.items():
        placed = key in ('Designator', 'Name')
        prior['ATTR'][key] = dict(parentId='c', key=key, value=value, zIndex=before, rotation=None,
                                  keyVisible=None, valueVisible=True if placed else None,
                                  x=30 if placed else None, y=-40 if placed else None)
    exported, after = deepcopy(prior), deepcopy(prior)
    exported['ATTR']['Unique ID']['zIndex'] = None
    cache = dict(uuid=ref['uuid'], name=ref['name'], source='')
    if fault == 'foreign_cache': cache['name'] = 'Different'
    after['COMPONENT']['c']['attrs'] = dict(DeviceName=json.dumps(cache), isSwitchClose=False)
    for key, (_, observed, _) in fields.items():
        after['ATTR'][key]['zIndex'] = observed
        if key not in ('Group ID', 'Tolerance'):
            after['ATTR'][key]['strikeout'] = False
    ids = ['c']
    if fault == 'not_placed': ids = []
    if fault == 'wrong_uid': component['UniqueId'] = 'other'
    if fault == 'subpart': component['SubPartName'] = 'other'
    if fault == 'other_device': ref['uuid'] = 'd'*16
    if fault == 'value': after['ATTR']['Tolerance']['value'] = '1%'
    if fault == 'strikeout': after['ATTR']['Device']['strikeout'] = True
    if fault == 'moved': after['ATTR']['Name']['y'] = -45
    if fault == 'reordered': after['ATTR']['Name']['zIndex'] = 3
    if fault == 'tie': after['ATTR']['Name']['zIndex'] = 9
    if fault == 'export': exported['ATTR']['Name']['y'] = 40
    if fault == 'z': exported['ATTR']['Manufacturer']['zIndex'] = 99
    if fault == 'removed': del after['ATTR']['Group ID']
    args = source(prior), source(after), exported, [component], ids
    if fault:
        with pytest.raises(ValueError):
            reload.verify(*args)
    else:
        original = deepcopy(args)
        result = reload.verify(*args)
        assert len(result['attributes']) == len(fields) and result['verified_placements'] == ['c']
        assert args == original


@pytest.mark.parametrize('fault', [None, 'empty', 'explicit', 'hidden', 'renamed', 'foreign', 'point',
                                    'new_layer', 'lost', 'second', 'missing', 'type', 'unconfirmed', 'shape'])
def test_new_wire_net_only_allows_default_layer_or_style(fault):
    label = dict(parentId='w', key='NET', value='' if fault == 'empty' else 'POWER', x=20, y=-15,
                 zIndex=16, valueVisible=True, keyVisible=False)
    prior = dict(WIRE={'w':dict(zIndex=16)}, ATTR={'net':label},
                 LINE={'edge':dict(lineGroup='w',startX=10,startY=-15,endX=30,endY=-15)})
    if fault == 'second': prior['ATTR']['other'] = dict(label, value='')
    after = deepcopy(prior)
    after['ATTR']['net'].update(zIndex=1, strikeout=False)
    exported = deepcopy(prior)
    if fault != 'explicit': exported['ATTR']['net']['zIndex'] = None
    if fault == 'hidden': after['ATTR']['net']['valueVisible'] = False
    if fault == 'renamed': after['ATTR']['net']['value'] = 'GND'
    if fault == 'foreign': after['ATTR']['net']['parentId'] = 'other'
    if fault == 'point': after['ATTR']['net']['x'] += 1
    if fault == 'new_layer': after['ATTR']['net']['zIndex'] = 2
    if fault == 'lost': after['ATTR'].clear()
    if fault == 'missing': exported['ATTR']['net'].pop('zIndex')
    if fault == 'type': after['ATTR']['net']['zIndex'] = True
    if fault == 'unconfirmed': exported['ATTR']['net']['zIndex'] = 7
    if fault == 'shape': after['LINE']['edge']['endX'] += 10
    if fault in (None, 'empty', 'explicit'):
        result = reload.verify(source(prior), source(after), exported, [])
        assert result['attributes'] == [dict(primitive_id='net',parent_id='w',key='NET',old_z=16,new_z=1)]
    else:
        with pytest.raises(ValueError):
            reload.verify(source(prior), source(after), exported, [])


@pytest.mark.parametrize('field', ['backup_id','save_acknowledged','saved_export_checked','close_acknowledged',
                                    'closed','reopen_acknowledged','placement_receipt_verified','placement_job_id'])
def test_recovery_needs_all_original_confirmations_and_the_exact_request(field):
    target = dict(session='s', project_id='p', document_id='d')
    params = dict(target, verification='project_export', placement_job_id='placement')
    progress = dict(stage='reading_reopened_page', placement_job_id='placement', placement_receipt_verified=True,
                    backup_id='backup', save_acknowledged=True, saved_export_checked=True,
                    close_acknowledged=True, closed=True, reopen_acknowledged=True)
    job = dict(target, operation='schematic.save_reopen_verify', state='failed', progress=progress, backup_id='backup')
    assert _export_review_allowed(job, params)
    assert not _export_review_allowed(job, dict(params, verification='folder'))
    assert not _export_review_allowed(job, dict(params, document_id='other'))
    assert not _export_review_allowed(job, dict(params, allow_schematic_save_all=True))
    del progress[field]
    assert not _export_review_allowed(job, params)
