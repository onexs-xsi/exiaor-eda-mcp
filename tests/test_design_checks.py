from copy import deepcopy

import pytest

from exiaor_eda_mcp import project_checks as checks, project_delivery as delivery, project_proof
from test_jlc_review import demo
from test_project_delivery import project

INTENT = dict(schematic_id='s', pins={'U1.1': 'VCC', 'U1.2': ''}, exact=True,
              devices={'U1': dict(supplier='C1', pin_names={'1': 'VDD'}, bom=True, footprint='SOP8')})
GROUP = dict(pins=INTENT['pins'], excluded=[])


def test_exact_intent_does_not_equate_missing_with_unconnected():
    catalog = INTENT['devices']
    assert checks.evaluate(INTENT, {'s': GROUP}, catalog, None)['matched']
    actual = {'s': dict(pins={'U1.1': 'GND', 'U1.3': ''}, excluded=['X2'])}
    result = checks.evaluate(INTENT, actual, {}, None)
    assert not result['matched']
    assert {x['field'] for x in result['issues']} == {
        'net', 'excluded_device', 'extra_pin', 'supplier', 'bom', 'pin_name', 'footprint'}
    assert result['mismatches'] == 8


def test_strict_native_unknown_never_passes():
    intent = dict(INTENT, native_drc='clean')
    unknown = dict(complete=False, state='incomplete')
    groups = {'s': GROUP}
    assert not checks.evaluate(intent, groups, INTENT['devices'], unknown)['matched']
    assert checks.evaluate(dict(intent,native_drc='report'),groups,INTENT['devices'],unknown)['matched']
    with pytest.raises(ValueError, match='Missing native'):
        checks.evaluate(intent, groups, {}, None)
    assert checks.evaluate(intent,groups,INTENT['devices'],dict(complete=True,state='no_violations'))['matched']


def test_port_names_do_not_link_independent_schematics():
    a = dict(document_id='a', schematic_id='alpha', pins={'U1.1':'TX'},
             markers=[dict(kind='port', name='TX', direction='OUT')])
    b = dict(a, document_id='b')
    c = dict(b, schematic_id='beta', markers=[dict(kind='port',name='TX',direction='IN')])
    first, second = checks.signals([a,b,c])
    assert first['review'] == ['multiple_output_ports']
    assert 'input_without_observed_source' in second['review']
    assert second['manufacturing_pages'] == ['b']


def test_blocked_review_has_no_token_or_publication(project, monkeypatch, tmp_path):
    profile, source, request, _ = project
    measure = project_proof.measure
    def measured(*args, intent=None, **kw):
        result = measure(*args, **kw)
        if intent:
            result['checks'] = dict(matched=False, mismatches=1)
        return result
    monkeypatch.setattr(project_proof, 'measure', measured)
    request = dict(request, checks=deepcopy(INTENT))
    preview = delivery.deliver(profile, source, request)
    assert preview['state'] == 'blocked' and 'review_token' not in preview and preview['source_unchanged']


@pytest.mark.parametrize('data',[{}, {'schematic_id':'s'}, dict(INTENT,pins={'U1':'GND'}),
                                 dict(INTENT,native_drc='ignore'), dict(INTENT,exact=1)])
def test_unvalidated_intent_is_rejected(data):
    with pytest.raises(ValueError):
        delivery.validate(dict(checks=data))
