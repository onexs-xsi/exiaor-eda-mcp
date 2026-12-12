import pytest

from exiaor_eda_mcp.component_selection import constraint_evidence, normalize, resolve_field


def test_resistor_value_and_description_have_explicit_sources():
    item = normalize({'uuid': 'r', 'libraryUuid': 'lib', 'name': 'R',
                      'description': '电阻类型:厚膜电阻;功率:100mW;最大工作电压:75V;',
                      'property': {'otherProperty': {'Value': '1kΩ', 'Tolerance': '±1%'}}})
    resistance = resolve_field(item, '阻值')
    power = resolve_field(item, '功率')
    assert resistance['actual'] == '1kΩ' and resistance['sources'][0]['source'] == 'eda_value'
    assert power['actual'] == '100mW' and power['sources'][0]['source'] == 'eda_description'
    assert resolve_field(item, '额定功率')['reason'] == 'missing_parameter'


def test_description_conflict_never_overrides_structured_attribute():
    item = normalize({'uuid': 'r', 'libraryUuid': 'lib', 'description': '阻值:2kΩ;',
                      'otherProperty': {'Resistance': '1kΩ'}})
    assert resolve_field(item, '阻值')['reason'] == 'conflicting_alias_values'


def test_unclassified_ohmic_value_does_not_invent_dc_resistance():
    item = normalize({'uuid': 'rf', 'libraryUuid': 'lib', 'description': 'RF connector',
                      'otherProperty': {'Value': '50Ω'}})
    assert resolve_field(item, 'resistance')['reason'] == 'missing_parameter'


@pytest.mark.parametrize(('field', 'actual', 'op', 'wanted', 'state'), [
    ('工作电压', '2V~3.6V', 'covers', '3.3V', 'pass'),
    ('工作电压', '2~3.6V', 'covers', '3.3V', 'pass'),
    ('工作电压', '2V~3.6V', 'covers', '5V', 'fail'),
    ('工作温度', '-40℃~+85℃', 'covers', '-20℃~+70℃', 'pass'),
    ('工作温度', '-40℃~+85℃', 'within', '-55℃~+125℃', 'pass'),
    ('工作电压', '2V~3.6V', 'gte', '3V', 'fail'),
    ('工作电压', '2V~3.6V', 'lte', '4V', 'pass'),
    ('Tolerance', '±1%', 'lte', '1%', 'pass'),
    ('Tolerance', '±5%', 'lte', '1%', 'fail'),
    ('工作电压', '2V~3.6V', 'covers', '3.3A', 'unknown'),
    ('工作电压', '2~3.6', 'covers', '3.3V', 'unknown'),
])
def test_explicit_interval_and_tolerance_constraints(field, actual, op, wanted, state):
    item = normalize({'uuid': 'part', 'libraryUuid': 'lib', 'otherProperty': {field: actual}})
    evidence = constraint_evidence(item, [{'field': field, 'op': op, 'value': wanted}], {})
    assert evidence[0]['state'] == state
