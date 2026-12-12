from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from exiaor_eda_mcp.review_followup import compare_reviews, focus_finding


def report(items, **extra):
    return {'document': {'id': 'd', 'project_id': 'p'}, 'rule_set_version': 1,
            'constraints': {'pins': []}, 'findings': items, 'fingerprint': 'f',
            'state': 'needs_attention', 'graph_id': 'g', **extra}


def issue(rule='REQUIRED_PIN', **extra):
    return {'id': 'F0001', 'rule': rule, 'ref': 'U1', 'pin': '1', 'net': '',
            'severity': 'error', 'primitive_id': 'u', **extra}


def test_compare_uses_stable_rule_target_not_sequential_finding_id():
    old = report([issue(), issue('VOLTAGE_RANGE', id='F0002', pin='2')])
    new = report([issue(id='F0999'), issue('BIAS_MISSING', pin='3')])
    result = compare_reviews(old, new)
    assert result['counts'] == {'resolved': 1, 'persisting': 1, 'new': 1, 'undetermined': 0}
    assert next(r for r in result['items'] if r['status'] == 'persisting')['after']['id'] == 'F0999'


def test_unknown_or_changed_context_cannot_be_reported_as_resolved():
    before = report([issue(), issue('VOLTAGE_UNKNOWN', severity='unknown')])
    after = report([], state='incomplete')
    assert compare_reviews(before, after)['counts']['resolved'] == 0
    after = report([], constraints={'pins': ['different']})
    assert compare_reviews(before, after)['counts']['undetermined'] == 2
    with pytest.raises(ValueError, match='same'):
        compare_reviews(before, report([], document={'id': 'other', 'project_id': 'p'}))


@pytest.mark.asyncio
async def test_focus_rejects_stale_before_selection_and_handles_net_targets():
    review = report([issue('OUTPUT_CONTENTION', ref='', pin='', net='DATA', primitive_id=None)])
    graph = {'parts': {'a': {'primitive_id': 'a'}, 'b': {'primitive_id': 'b'}},
             'nets': {'DATA': [{'id': 'a'}, {'id': 'b'}]}}
    w = SimpleNamespace(store=SimpleNamespace(get=lambda key: review if key == 'r' else graph),
                        check_target=AsyncMock(), capture=AsyncMock(return_value={'fingerprint': 'stale'}),
                        api=AsyncMock(return_value=True))
    p = {'review_id': 'r', 'finding_id': 'F0001', 'project_id': 'p', 'document_id': 'd'}
    with pytest.raises(ValueError, match='changed'):
        await focus_finding(w, p)
    w.api.assert_not_awaited()
    w.capture.return_value = {'fingerprint': 'f'}
    w.api.side_effect = [True, {'left': 0, 'right': 10, 'top': 10, 'bottom': 0}]
    result = await focus_finding(w, p)
    assert result['primitive_ids'] == ['a', 'b'] and result['state'] == 'focused'


def test_native_count_only_changes_are_explicit_and_paginated():
    old = report([issue(pin=str(n)) for n in range(15)], native_drc={'state': 'counts_available', 'raw': [{'type': 'error', 'count': 2}]})
    new = deepcopy(old); new['native_drc']['raw'][0]['count'] = 0
    result = compare_reviews(old, new)
    assert len(result['items']) == 10 and result['next_offset'] == 10
    assert result['native_drc']['itemized_resolution'] == 'unknown'


def test_unknown_voltage_plus_unrelated_warning_does_not_resolve_old_error():
    old = report([issue('VOLTAGE_RANGE')])
    new = report([issue('VOLTAGE_UNKNOWN', severity='unknown'), issue('BIAS_MISSING', pin='2', severity='warning')])
    result = compare_reviews(old, new)
    assert result['counts']['resolved'] == 0 and result['counts']['undetermined'] == 1
