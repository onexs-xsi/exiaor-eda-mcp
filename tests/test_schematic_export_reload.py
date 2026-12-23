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


@pytest.mark.parametrize('fault', [None, 'retained_empty', 'uuid', 'name', 'other_supplier', 'source',
                                   'layout', 'missing_uid', 'moved', 'wrong_symbol', 'export'])
def test_switch_cache_name_needs_matching_source_native_and_export(fault):
    from exiaor_eda_mcp.switch_replacement import TARGET
    ref = dict(name=TARGET, libraryUuid='public', uuid='e'*16)
    symbol = dict(ref, uuid='b'*16)
    part = dict(PrimitiveId='s', ComponentType='part', Component=ref, Symbol=symbol,
                SupplierId='C2826937', ManufacturerId=TARGET, SubPartName=TARGET+'.1',
                UniqueId='native-uid', Designator='K1', Rotation=180, Mirror=False)
    cache = dict(name='', uuid=ref['uuid'], source='')
    if fault == 'uuid': cache['uuid'] = 'f'*16
    if fault == 'name': cache['name'] = 'Other'
    if fault == 'source': cache['source'] = 'other'
    row = dict(partId=part['SubPartName'], x=30, y=40, attrs=dict(DeviceName=json.dumps(cache)))
    attrs = {'Device':'','Symbol':symbol['uuid'],'Unique ID':part['UniqueId'],'Designator':'K1',
             'Supplier Part':'C2826937','Manufacturer Part':TARGET,'Name':'={Manufacturer Part}'}
    if fault == 'other_supplier': attrs['Supplier Part']='other'
    if fault == 'wrong_symbol': attrs['Symbol']='other'
    prior = dict(COMPONENT={'s':row}, ATTR={k:dict(key=k, parentId='s', value=v, zIndex=i+12)
                                          for i,(k,v) in enumerate(attrs.items())})
    after, exported = deepcopy(prior), deepcopy(prior)
    if fault != 'retained_empty':
        after['COMPONENT']['s']['attrs']['DeviceName'] = json.dumps(dict(cache, name=TARGET))
    if fault == 'moved': after['COMPONENT']['s']['x'] = 31
    if fault == 'export': exported['COMPONENT']['s']['attrs']['DeviceName'] = json.dumps(dict(cache, uuid='f'*16))
    if fault == 'layout': after['ATTR']['Name']['x']=12
    after['ATTR']['Name']['zIndex'] = 30
    def run():
        return reload.verify(source(prior), source(after), exported, [part],
                             switch_uids={} if fault == 'missing_uid' else {'s':'native-uid'})
    if fault in (None, 'retained_empty'):
        assert run()['verified_placements'] == ['s']
        if fault is None:
            saved = deepcopy(after)
            saved['ATTR'] = prior['ATTR']
            assert reload.verify_saved_placement(source(prior),source(saved),exported,[part],['s'],
                                                 switch_uids={'s':'native-uid'})['attributes'][0]['key']=='DeviceName'
    else:
        with pytest.raises(ValueError):
            run()


@pytest.mark.parametrize('fault', [None, 'switch', 'wrong_switch_uid', 'not_placed', 'wrong_uid', 'subpart', 'other_device', 'foreign_cache',
                                    'value', 'strikeout', 'moved', 'reordered', 'tie', 'export', 'z', 'removed'])
def test_exported_library_template_renumbering_requires_native_identity_and_label_order(fault):
    ref = dict(libraryUuid='public', uuid='a'*16, name='Capacitor')
    uid = 'exiaor_eda_mcp_' + 'c'*32
    if fault in ('switch', 'wrong_switch_uid'):
        uid = 'native-uid'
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
    kwargs = {}
    if fault in ('switch', 'wrong_switch_uid'):
        component.update(SupplierId='C2826937', Rotation=180, Mirror=False)
        ids = []
        kwargs['switch_uids'] = {'c': uid if fault == 'switch' else 'other'}
    args = source(prior), source(after), exported, [component], ids
    if fault and fault != 'switch':
        with pytest.raises(ValueError):
            reload.verify(*args, **kwargs)
    else:
        original = deepcopy(args)
        result = reload.verify(*args, **kwargs)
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


@pytest.mark.parametrize('fault', [None, 'multi', 'bool', 'wrong_layer', 'old_number', 'missing', 'link_only',
                                    'net_only', 'visible_link', 'nonempty', 'link_layer', 'hidden_net', 'blank',
                                    'renamed', 'moved', 'style', 'other_layer', 'other_owner', 'no_wire',
                                    'second_net', 'geometry', 'native_line', 'native_name', 'stored', 'no_null',
                                    'different_page', 'source_digest', 'unrelated'])
def test_wire_layer_pair_at_save_requires_export_geometry_and_both_explicit_nulls(fault):
    net = dict(parentId='w', key='NET', value='SIGNAL', x=15, y=-10, zIndex=None,
               keyVisible=False, valueVisible=True)
    link = dict(parentId='w', key='Relevance', value='[]', zIndex=None, rotation=None, x=None, y=None,
                keyVisible=None, valueVisible=None)
    prior = dict(WIRE={'w':dict(zIndex=12)}, ATTR={'n':net, 'r':link},
                 LINE={'l':dict(lineGroup='w', startX=10, startY=-10, endX=20, endY=-10)})
    wire = dict(PrimitiveId='w', Net='SIGNAL', Line=[10,10,20,10])
    if fault == 'multi':
        prior['LINE']['b'] = dict(lineGroup='w', startX=20, startY=-10, endX=20, endY=-30)
        wire['Line'].extend([20,10,20,30])
    if fault == 'old_number': net['zIndex'] = 1
    if fault == 'missing': link.pop('zIndex')
    if fault == 'visible_link': link['x'] = 10
    if fault == 'nonempty': link['value'] = '[1]'
    if fault == 'hidden_net': net['valueVisible'] = False
    if fault == 'blank': net['value'] = wire['Net'] = ''
    if fault == 'other_owner': link['parentId'] = 'other'
    if fault == 'no_wire': del prior['WIRE']['w']
    if fault == 'second_net': prior['ATTR']['other'] = dict(net)
    after, exported = deepcopy(prior), deepcopy(prior)
    labels = after['ATTR']
    if fault != 'link_only': labels['n']['zIndex'] = len(prior['LINE']) + 1
    if fault != 'net_only': labels['r']['zIndex'] = 0
    if fault == 'bool': labels['r']['zIndex'] = False
    if fault == 'wrong_layer': labels['n']['zIndex'] = 4
    if fault == 'link_layer': labels['r']['zIndex'] = 1
    if fault == 'renamed': labels['n']['value'] = 'GND'
    if fault == 'moved': labels['n']['x'] += 1
    if fault == 'style': labels['n']['strikeout'] = False
    if fault == 'other_layer': after['WIRE']['w']['zIndex'] += 1
    if fault == 'geometry': after['LINE']['l']['endX'] += 1
    if fault == 'native_line': wire['Line'][2] += 1
    if fault == 'native_name': wire['Net'] = 'GND'
    if fault == 'stored': exported['ATTR']['n']['zIndex'] = 2
    if fault == 'no_null': exported['ATTR']['r'].pop('zIndex')
    if fault == 'unrelated': after['TEXT'] = {'t': dict(value='new')}
    before, current = source(prior), source(after)
    if fault == 'different_page': current['document'] = dict(id='elsewhere')
    if fault == 'source_digest': before['fingerprint'] = '0'*64
    args = before, current, exported, [], [wire]
    if fault in (None, 'multi'):
        original = deepcopy(args)
        result = reload.verify_saved_layers(*args)
        assert args == original and len(result['attributes']) == 2
        assert result['reviewed_fingerprint'] != result['saved_fingerprint']
    else:
        with pytest.raises(ValueError):
            reload.verify_saved_layers(*args)


@pytest.mark.parametrize('fault', ['stage', 'ack', 'backup', 'other', 'placement', 'owner', 'closed', 'export'])
def test_save_only_review_requires_the_original_single_page_boundary(fault):
    target = dict(session='s', project_id='p', document_id='d')
    params = dict(target, verification='project_export', exclusive_editor_control=True)
    progress = dict(stage='checking_saved_source', backup_id='backup', save_acknowledged=True)
    job = dict(target, operation='schematic.save_reopen_verify', state='failed', progress=progress, backup_id='backup')
    assert _export_review_allowed(job, params)
    if fault == 'stage': progress['stage'] = 'waiting_for_persistence'
    if fault == 'ack': progress['save_acknowledged'] = False
    if fault == 'backup': progress['backup_id'] = 'other'
    if fault == 'other': params['session'] = 'other'
    if fault == 'placement': params['placement_job_id'] = 'other'
    if fault == 'owner': params['exclusive_editor_control'] = False
    if fault == 'closed': progress['closed'] = True
    if fault == 'export': progress['saved_export_checked'] = True
    assert not _export_review_allowed(job, params)
