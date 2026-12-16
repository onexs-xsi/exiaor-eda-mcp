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
