import json

import pytest

from exiaor_eda_mcp.schematic_reopen_defaults import attribute_owners, serialized_defaults
from test_schematic_pose import snapshot


def source(rows):
    return snapshot('|\n'.join(json.dumps(dict(type='ATTR', id=k)) + '||' + json.dumps(v)
                               for k, v in rows.items()))


@pytest.fixture
def stored():
    owner = dict(PrimitiveId='r1', ComponentType='part', Component=dict(libraryUuid='public'))
    original = dict(
        a=dict(parentId='r1', key='Designator', x=0, y=-15, zIndex=2, value='R1', valueVisible=True),
        b=dict(parentId='r1', key='Name', x=0, y=10, zIndex=30, value=None, valueVisible=True),
        c=dict(parentId='r1', key='Group ID', x=None, y=None, zIndex=33, value=None))
    disk = dict(ATTR={k: dict(v, yAxisDirection='up', y=-v['y'] if v.get('y') else None)
                      for k, v in original.items()})
    observed = dict(a=dict(original['a'], strikeout=False, zIndex=9),
                    b=dict(original['b'], strikeout=False, zIndex=28),
                    c=dict(original['c'], zIndex=32))
    return original, observed, disk, attribute_owners([owner])


def test_first_reload_full_disk_match_relative_order_and_original_hash(stored):
    original, observed, disk, owners = stored
    saved, reopened = source(original), source(observed)
    proof = serialized_defaults(saved, reopened, disk, owners)
    assert len(proof['attributes']) == 3 and proof['default_strikeout'] is False
    assert proof['saved_fingerprint'] == saved['fingerprint'] != reopened['fingerprint']
    assert reopened == source(observed)


@pytest.mark.parametrize('case', ['owner', 'label', 'position', 'sort', 'tie', 'disk', 'direction',
                                  'strikeout', 'only_order', 'before', 'extra', 'missing', 'link',
                                  'unknown', 'other', 'font', 'visibility', 'non_numeric'])
def test_refuse_unproven_changes(stored, case):
    original, observed, disk, owners = stored
    if case == 'owner': owners.clear()
    if case == 'label': observed['a']['value'] = 'R2'
    if case == 'position': observed['b']['y'] += 1
    if case == 'sort': observed['a']['zIndex'] = 29
    if case == 'tie': observed['a']['zIndex'] = 28
    if case == 'disk': disk['ATTR']['b']['value'] = 'lost'
    if case == 'direction': disk['ATTR']['a'].pop('yAxisDirection')
    if case == 'strikeout': observed['b']['strikeout'] = True
    if case == 'only_order': observed['a'].pop('strikeout')
    if case == 'before': original['a']['strikeout'] = disk['ATTR']['a']['strikeout'] = False
    if case == 'extra': observed['d'] = dict(original['c'])
    if case == 'missing': observed.pop('a')
    if case == 'link': observed['a']['parentId'] = 'new'
    if case == 'unknown': observed['a']['unknown'] = True
    if case == 'other': observed['a']['key'] = 'Device'
    if case == 'font': observed['a']['fontSize'] = 20
    if case == 'visibility': observed['a']['valueVisible'] = False
    if case == 'non_numeric': observed['a']['zIndex'] = True
    with pytest.raises(ValueError):
        serialized_defaults(source(original), source(observed), disk, owners)


@pytest.mark.parametrize('field', [None, 'value', 'x', 'keyVisible', 'key', 'zIndex'])
def test_only_unpositioned_generated_identity_may_serialize_its_placeholder_as_null(field):
    from exiaor_eda_mcp.schematic_reopen_defaults import _disk_match
    old = dict(key='Unique ID', value='otool_'+'d'*32, zIndex=-5, x=None, y=None, keyVisible=None)
    if field:
        old[field] = dict(value='foreign', x=0, keyVisible=True, key='Name', zIndex=5)[field]
    stored = dict(old, zIndex=None, yAxisDirection='up')
    assert _disk_match(old, stored) is (field is None)
    stored.pop('zIndex')
    assert not _disk_match(old, stored)


@pytest.mark.parametrize('fault', ['none','reference','before','cache','after','disk','other','body','extra'])
def test_library_device_restored_from_exact_native_reference_and_two_caches(fault):
    ref = dict(uuid='6'*16, name='R0603', libraryUuid='public')
    attr = dict(parentId='p', key='Device', value='', x=None, y=None, zIndex=3)
    new = dict(attr, value=ref['uuid'], strikeout=False)
    old_cache = dict(uuid=ref['uuid'], name='R0603', source='')
    new_cache = dict(reversed(list(old_cache.items())))
    disk = dict(ATTR={'id':dict(attr, value=ref['uuid'], yAxisDirection='up')})
    records = dict(COMPONENT=dict(partId='unit', x=10))
    def capture(cache, field):
        props = dict(records['COMPONENT'], attrs=dict(DeviceName=json.dumps(cache)))
        return snapshot('|\n'.join([json.dumps(dict(type='COMPONENT', id='p')) + '||' + json.dumps(props),
                                     json.dumps(dict(type='ATTR', id='id')) + '||' + json.dumps(field)]))
    if fault == 'before': old_cache['source'] = 'wrong'
    if fault == 'cache': new_cache['name'] = 'other'
    if fault == 'extra': new_cache['not_understood'] = True
    if fault == 'reference': ref['uuid'] = '7'*16
    if fault == 'disk': disk['ATTR']['id']['value'] = 'wrong'
    if fault == 'other': new['x'] = 50
    if fault == 'after': new['value'] = '7'*16
    saved = capture(old_cache, attr)
    if fault == 'body': records['COMPONENT']['x'] = 12
    current = capture(new_cache, new)
    if fault == 'none':
        proof = serialized_defaults(saved, current, disk, {'p':{'Device'}}, {'p':ref})
        assert proof['materialized_device_ids'] == ['p']
        assert current['fingerprint'] != saved['fingerprint']
        with pytest.raises(ValueError, match='Device UUID'):
            serialized_defaults(saved, current, disk, {'p':{'Device'}})
    else:
        with pytest.raises(ValueError):
            serialized_defaults(saved, current, disk, {'p':{'Device'}}, {'p':ref})


@pytest.mark.parametrize('case', ['ok','no_receipt','unsupported_layer','disk_title','sort','disk_owner',
                                  'sink','missing_device','unknown_style','hidden','no_order'])
def test_replaced_device_template_layers_do_not_mask_other_changes(case):
    ref = dict(uuid='2'*16, name='R0603', libraryUuid='public')
    component = dict(partId='unit', attrs=dict(DeviceName=json.dumps(dict(uuid=ref['uuid'], name='R0603', source=''))))
    before = dict(dev=dict(key='Device', value='', zIndex=5), sym=dict(key='Symbol', value='6'*16, zIndex=8),
                  ref=dict(key='Designator', value='R1', x=20, y=-30, zIndex=9),
                  uid=dict(key='Unique ID', value='otool_'+'0'*32, zIndex=11),
                  name=dict(key='Name', value=None, x=20, y=-10, zIndex=10, strikeout=False))
    before = {k:dict(v, parentId='r') for k,v in before.items()}
    after = {k:dict(v, strikeout=False) for k,v in before.items()}
    after['dev']['value'] = ref['uuid']
    after['uid']['zIndex'], after['name']['zIndex'] = 10,11
    disk = {k:dict(v, yAxisDirection='up',zIndex=z) for (k,v), z in zip(before.items(),[-2,1,2,-5,27])}
    for k in ('ref','name'):
        disk[k]['y'] *= -1
    for k in ('sym','ref'):
        disk[k]['strikeout'] = False
    disk['dev']['value'] = ref['uuid']
    if case == 'unsupported_layer': disk['sym']['zIndex'] = 0
    if case == 'disk_title': disk['ref']['value'] = 'other'
    if case == 'sort': after['name']['zIndex'] = 8
    if case == 'disk_owner': disk['dev']['parentId'] = 'other'
    if case == 'sink': after['uid']['value'] = 'other'
    if case == 'missing_device': before['dev']['value'] = ref['uuid']
    if case == 'unknown_style': after['name']['fontSize'] = 15
    if case == 'hidden': disk['name']['valueVisible'] = False
    if case == 'no_order': disk['name']['zIndex'] = 2

    def capture(fields):
        return snapshot('|\n'.join([json.dumps(dict(type='COMPONENT',id='r')) + '||' + json.dumps(component),
                                     source(fields)['source']]))
    args = (capture(before), capture(after), {'ATTR':disk}, {'r':{v['key'] for v in before.values()}},
            {'r':ref}, [] if case == 'no_receipt' else ['r'])
    if case == 'ok':
        assert serialized_defaults(*args)['replacement_layers'] == ['r']
    else:
        with pytest.raises(ValueError):
            serialized_defaults(*args)


@pytest.mark.parametrize('fault', ['moved', 'visible', 'linked', 'old_layer', 'saved_layer', 'missing', None])
def test_empty_flag_relevance_layer_requires_explicit_saved_null(fault):
    old = dict(parentId='f', key='Relevance', value='[]', zIndex=0,
               x=None, y=None, rotation=None, keyVisible=None, valueVisible=None)
    if fault == 'visible': old['keyVisible'] = True
    if fault == 'linked': old['value'] = '["foreign"]'
    if fault == 'moved': old['x'] = 0
    if fault == 'old_layer': old['zIndex'] = 5
    changed = dict(old, strikeout=False, zIndex=12)
    disk = dict(old, yAxisDirection='up', zIndex=2 if fault == 'saved_layer' else None)
    if fault == 'missing': disk.pop('zIndex')
    args = (source({'r': old}), source({'r': changed}), {'ATTR': {'r': disk}}, {'f': {'Relevance'}})
    if fault:
        with pytest.raises(ValueError):
            serialized_defaults(*args)
    else:
        assert serialized_defaults(*args)['attributes'][0]['new_z'] == 12
