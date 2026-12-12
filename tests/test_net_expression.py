"""Ports-only checks must inspect complete wire-owned NET display records."""
import json

import pytest


def source(*rows):
    return '|\n'.join(json.dumps(header) + '||' + json.dumps(props)
                       for header, props in rows) + '|\n'


def record(kind, identity, **props):
    return ({'type': kind, 'id': identity}, props)


def check(raw):
    from exiaor_eda_mcp.net_expression import wire_net_display_violations
    return wire_net_display_violations(raw)


@pytest.mark.parametrize(('flags', 'reported'), [
    ({}, True),
    ({'valueVisible': True}, True),
    ({'valueVisible': None}, True),
    ({'valueVisible': False}, False),
    ({'valueVisible': False, 'keyVisible': False}, False),
    ({'valueVisible': False, 'keyVisible': True}, True),
    ({'valueVisible': True, 'keyVisible': False}, True),
])
def test_nonempty_wire_net_is_rejected_only_when_value_or_key_is_visible(flags, reported):
    raw = source(record('WIRE', 'w1', dots=[[0, 0, 10, 0]]),
                 record('ATTR', 'a1', parentId='w1', key='NET', value='WAKE_INT_N', **flags))
    result = check(raw)
    assert [r['attribute_id'] for r in result] == (['a1'] if reported else [])


@pytest.mark.parametrize('value', ['', None])
@pytest.mark.parametrize('flags', [{}, {'valueVisible': True}, {'valueVisible': None},
                                 {'valueVisible': False}, {'keyVisible': False}])
def test_empty_net_value_does_not_become_a_label_from_default_value_visibility(value, flags):
    raw = source(record('WIRE', 'w1'), record('ATTR', 'a1', parentId='w1', key='NET', value=value, **flags))
    assert check(raw) == []


@pytest.mark.parametrize('value', ['', None])
def test_visible_net_key_is_reported_even_when_its_value_is_empty_or_hidden(value):
    raw = source(record('WIRE', 'w1'), record('ATTR', 'a1', parentId='w1', key='NET',
                                                   value=value, valueVisible=False, keyVisible=True))
    result = check(raw)
    assert [(r['attribute_id'], r['wire_id'], r['value']) for r in result] == [('a1', 'w1', value)]


def test_component_net_and_wire_name_attributes_are_not_wire_net_labels():
    raw = source(record('WIRE', 'w1'), record('COMPONENT', 'c1'),
                 record('ATTR', 'component_net', parentId='c1', key='NET', value='WAKE_INT_N', keyVisible=True),
                 record('ATTR', 'wire_name', parentId='w1', key='Name', value='WAKE_INT_N', valueVisible=True))
    assert check(raw) == []


def test_every_visible_net_attribute_on_the_same_wire_keeps_its_own_evidence():
    raw = source(record('WIRE', 'w1'),
                 record('ATTR', 'a1', parentId='w1', key='NET', value='WAKE||INT|N', valueVisible=True, x=7),
                 record('ATTR', 'hidden', parentId='w1', key='NET', value='HIDDEN', valueVisible=False),
                 record('ATTR', 'a2', parentId='w1', key='NET', value='', keyVisible=True))
    result = check(raw)
    assert [(r['attribute_id'], r['wire_id'], r['value']) for r in result] == [
        ('a1', 'w1', 'WAKE||INT|N'), ('a2', 'w1', '')]
    assert result[0]['valueVisible'] is True
    assert result[0]['keyVisible'] is None
    assert result[0]['record'] == {
        'header': {'type': 'ATTR', 'id': 'a1'},
        'properties': {'parentId': 'w1', 'key': 'NET', 'value': 'WAKE||INT|N', 'valueVisible': True, 'x': 7}}
    assert 'keyVisible' not in result[0]['record']['properties']


def test_ports_only_assertion_lists_each_real_attribute_and_owner_without_clearing_net():
    from exiaor_eda_mcp.net_expression import assert_ports_only_source
    raw = source(record('WIRE', 'w1'), record('WIRE', 'w2'),
                 record('ATTR', 'net_a', parentId='w1', key='NET', value='SCL'),
                 record('ATTR', 'net_b', parentId='w2', key='NET', value='SDA', keyVisible=True))
    with pytest.raises(ValueError) as error:
        assert_ports_only_source(raw)
    for identity in ['net_a', 'net_b', 'w1', 'w2']:
        assert identity in str(error.value)
    assert [r['value'] for r in check(raw)] == ['SCL', 'SDA']


def test_ports_only_assertion_accepts_hidden_nonempty_nets_and_default_empty_net():
    from exiaor_eda_mcp.net_expression import assert_ports_only_source
    raw = source(record('WIRE', 'w1'),
                 record('ATTR', 'a1', parentId='w1', key='NET', value='SCL', valueVisible=False),
                 record('ATTR', 'a2', parentId='w1', key='NET', value='', valueVisible=True))
    assert assert_ports_only_source(raw) is None


@pytest.mark.parametrize('raw', ['', 'not native source', '["WIRE","w1"]|',
                                 '{"type":"WIRE","id":"w1"}||{"x":0}garbage|',
                                 '{"type":"WIRE","id":"w1"}||{"x":NaN}|',
                                 '{"type":"WIRE","id":"w1"}||{"x":0,"x":1}|'])
def test_malformed_or_unparsed_source_is_not_a_clean_ports_only_result(raw):
    with pytest.raises(ValueError):
        check(raw)


@pytest.mark.parametrize(('kind', 'identity'), [('WIRE', None), ('WIRE', ''), ('WIRE', 12),
                                             ('ATTR', None), ('ATTR', ''), ('ATTR', 12)])
def test_wire_and_attribute_records_require_unambiguous_native_ids(kind, identity):
    with pytest.raises(ValueError):
        check(source(record(kind, identity)))


@pytest.mark.parametrize('rows', [
    [record('WIRE', 'same'), record('WIRE', 'same')],
    [record('ATTR', 'same', key='Name'), record('ATTR', 'same', key='Name')],
    [record('WIRE', 'same'), record('ATTR', 'same', parentId='same', key='NET', value='SCL')],
    [record('WIRE', 'same'), record('COMPONENT', 'same')],
    [record('ATTR', 'same', key='Name'), record('TEXT', 'same')],
])
def test_duplicate_or_cross_type_wire_and_attribute_identity_is_rejected(rows):
    with pytest.raises(ValueError):
        check(source(*rows))


@pytest.mark.parametrize('parent', ['missing', None, ''])
def test_unknown_net_attribute_owner_is_rejected_instead_of_silently_ignored(parent):
    raw = source(record('WIRE', 'w1'), record('ATTR', 'a1', parentId=parent, key='NET', value='SCL'))
    with pytest.raises(ValueError, match='a1'):
        check(raw)
