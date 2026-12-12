import pytest

from test_component_selection import device, selection, install_pages


@pytest.mark.asyncio
async def test_aliases_show_original_parameter_and_converted_constraint_evidence(selection):
    install_pages(selection, [device(0, **{'额定电压': '3300mV', '容值': '100nF'})])
    result = await selection.component_search({'session': 's', 'keyword': 'Part', 'filters': [
        {'field': 'voltage_rating', 'op': 'gte', 'value': '3.3V'},
        {'field': 'capacitance', 'op': 'eq', 'value': '0.1uF'}]})
    assert result['returned'] == 1
    evidence = result['items'][0]['constraint_evidence']
    assert [row['state'] for row in evidence] == ['pass', 'pass']
    assert evidence[0]['source_keys'] == ['额定电压']
    assert evidence[0]['actual'] == '3300mV'
    assert evidence[0]['canonical_field'] == 'voltage_rating'


@pytest.mark.asyncio
async def test_every_condition_is_evaluated_even_after_failure_or_missing_value(selection):
    install_pages(selection, [device(0, **{'Rated Voltage': '1V'})])
    result = await selection.component_search({'session': 's', 'keyword': 'Part', 'filters': [
        {'field': 'voltage_rating', 'op': 'gte', 'value': '3.3V'},
        {'field': 'capacitance', 'op': 'eq', 'value': '100nF'},
        {'field': 'Current', 'op': 'gte', 'value': '0.4A'}]})
    assert result['returned'] == 0
    record = selection.store.get(result['search_id'])
    assert [row['state'] for row in record['assessments'][0]['constraint_evidence']] == ['fail', 'unknown', 'pass']
    assert result['condition_counts'] == [{'pass': 0, 'fail': 1, 'unknown': 0},
        {'pass': 0, 'fail': 0, 'unknown': 1}, {'pass': 1, 'fail': 0, 'unknown': 0}]


@pytest.mark.asyncio
async def test_conflicting_aliases_and_unqualified_voltage_do_not_prove_rating(selection):
    install_pages(selection, [device(0, **{'Rated Voltage': '3.3V', '额定电压': '5V'}),
                              device(1, Voltage='30V')])
    result = await selection.component_search({'session': 's', 'keyword': 'Part', 'filters': [
        {'field': 'voltage_rating', 'op': 'gte', 'value': '3V'}]})
    assert result['returned'] == 0 and result['excluded']['unknown'] == 2
    evidence = selection.store.get(result['search_id'])['assessments']
    assert evidence[0]['constraint_evidence'][0]['reason'] == 'conflicting_alias_values'
    assert evidence[1]['constraint_evidence'][0]['reason'] == 'missing_parameter'


@pytest.mark.asyncio
async def test_equivalent_aliases_match_and_comparison_uses_same_resolution(selection):
    install_pages(selection, [device(0, **{'额定电压': '3300mV', 'Rated Voltage': '3.3V'})])
    result = await selection.component_search({'session': 's', 'keyword': 'Part', 'filters': [
        {'field': 'voltage_rating', 'op': 'eq', 'value': '3.3V'}]})
    assert result['returned'] == 1
    compared = selection.component_compare({'search_id': result['search_id'], 'uuids': ['device-0'],
                                            'fields': ['voltage_rating']})
    assert compared['items'][0]['missing'] == []
    assert compared['items'][0]['values']['voltage_rating'] in ('3300mV', '3.3V')


@pytest.mark.asyncio
@pytest.mark.parametrize('actual', ['3.3', '3.3A'])
async def test_numeric_equality_without_parseable_same_unit_evidence_remains_unknown(selection, actual):
    install_pages(selection, [device(0, **{'Rated Voltage': actual})])
    result = await selection.component_search({'session': 's', 'keyword': 'Part', 'filters': [
        {'field': 'voltage_rating', 'op': 'eq', 'value': '3.3V'}]})
    assert result['returned'] == 0 and result['excluded'] == {'unknown': 1}
