"""Schema fixtures derived from read-only official exporter inspection.

These are synthetic cases, not evidence that a live editor export succeeded.
"""
from copy import deepcopy

import pytest

from exiaor_eda_mcp.pcb_rules import (COPPER_CLEARANCES, EDGE_CLEARANCES,
                                        parse_autoroute_rules, routing_policy)


API='pcb_ManufactureData.getAutoRouteJsonFile'


def export():
    safe={key:.152 for key in COPPER_CLEARANCES}
    safe.update({key:.3 for key in EDGE_CLEARANCES})
    return dict(boardOutline=dict(bbox=[0,12,0,10]),
        layers=[dict(layerID=1,isRoute=True),dict(layerID=2,isRoute=True)],
        rules=dict(safeClearances={'safe':[dict(layers=[1,2],**safe)]},
                   trackWidths={'track':[dict(layers=[1,2],trackWidth=[.127,.254,2.54])]},
                   viaSizes={'via':[.61,.305]}),
        nets=[dict(net='SIGNAL',routing=True,safeClearance='safe',trackWidth='track',viaSize='via',
                   differentialPair='default-preset-also-assigned-to-ordinary-nets')],
        classes=dict(differentialPairClasses={}))


def parse(source,**kwargs):
    return parse_autoroute_rules(source,['SIGNAL'],source_api=API,**kwargs)


def policy(source,**kwargs):
    return routing_policy(source,['SIGNAL'],source_api=API,**kwargs)


def test_official_units_width_order_and_via_unknown_limits_are_explicit():
    parsed=parse(export())
    assert parsed['units']=='mm' and parsed['unit_evidence']=='official_export_conversion'
    net=parsed['nets']['SIGNAL']
    assert net['track_width']==dict(minimum_mm=.127,preferred_mm=.254,maximum_mm=2.54)
    assert net['via']==dict(preferred_diameter_mm=.61,preferred_hole_mm=.305,
                            minimums_known=False,maximums_known=False)
    assert net['differential_pair'] is None
    chosen=policy(export())
    assert chosen['widths_mm']=={'SIGNAL':.254}
    assert chosen['clearance_mm']==.152 and chosen['edge_clearance_mm']==.3
    assert chosen['via_diameter_mm']==.61 and chosen['via_hole_mm']==.305


def test_singular_layer_records_are_resolved_across_every_requested_layer():
    source=export()
    source['rules']['trackWidths']['track']=[dict(layer=1,trackWidth=[.127,.2,1]),
                                            dict(layer=2,trackWidth=[.3,.4,2])]
    source['rules']['safeClearances']['safe']=[{**source['rules']['safeClearances']['safe'][0],'layers':[1]},
        {**source['rules']['safeClearances']['safe'][0],'layers':[2],'trackToPad':.25}]
    result=policy(source)
    assert result['widths_mm']['SIGNAL']==.4 and result['clearance_mm']==.25
    assert result['rule_evidence']['nets']['SIGNAL']['track_width']['minimum_mm']==.3
    top=policy(source,layers=[1])
    assert top['widths_mm']['SIGNAL']==.2 and top['clearance_mm']==.152


def test_missing_or_ambiguous_layer_coverage_is_refused():
    source=export();source['rules']['trackWidths']['track'][0]['layers']=[1]
    with pytest.raises(ValueError,match='no rule for requested layers'):policy(source)
    source['rules']['trackWidths']['track'].append(dict(layer=1,trackWidth=[.1,.2,1]))
    with pytest.raises(ValueError,match='ambiguous coverage'):policy(source)


def test_nonoverlapping_per_layer_width_ranges_are_refused():
    source=export();source['rules']['trackWidths']['track']=[dict(layer=1,trackWidth=[.1,.2,.25]),
                                                                          dict(layer=2,trackWidth=[.3,.4,1])]
    with pytest.raises(ValueError,match='No common trace width'):policy(source)


@pytest.mark.parametrize('field',COPPER_CLEARANCES+EDGE_CLEARANCES)
def test_any_missing_clearance_field_cannot_silently_use_a_default(field):
    source=export();del source['rules']['safeClearances']['safe'][0][field]
    with pytest.raises(ValueError,match=field):parse(source)


@pytest.mark.parametrize('width',[.126,2.541,float('nan'),True,'0.2'])
def test_invalid_or_out_of_rule_width_overrides_are_refused(width):
    with pytest.raises(ValueError):policy(export(),widths_mm={'SIGNAL':width})


def test_valid_explicit_values_override_export_preferences():
    chosen=policy(export(),widths_mm={'SIGNAL':.2},clearance_mm=.2,via_diameter_mm=.7,via_hole_mm=.35)
    assert chosen['widths_mm']=={'SIGNAL':.2}
    assert chosen['clearance_mm']==.2
    assert chosen['via_diameter_mm']==.7 and chosen['via_hole_mm']==.35
    with pytest.raises(ValueError,match='below the official minimum'):
        policy(export(),clearance_mm=.15)
    with pytest.raises(ValueError,match='only the requested networks'):
        policy(export(),widths_mm={'misspelled-net':.2})


@pytest.mark.parametrize('override',[dict(via_diameter_mm=.6),dict(via_hole_mm=.3),
                                      dict(via_diameter_mm=.7,via_hole_mm=.5)])
def test_via_overrides_need_evidence_before_reducing_default_geometry(override):
    with pytest.raises(ValueError,match='native minimum evidence'):policy(export(),**override)


def test_global_via_geometry_preserves_each_net_annulus():
    source=export();source['nets'].append({**source['nets'][0],'net':'OTHER','viaSize':'other-via'})
    source['rules']['viaSizes']={'via':[.7,.3],'other-via':[.6,.4]}
    chosen=routing_policy(source,['SIGNAL','OTHER'],source_api=API)
    assert chosen['via_hole_mm']==.4
    assert chosen['via_diameter_mm']==pytest.approx(.8)


def test_actual_differential_pair_membership_requires_coupled_routing():
    source=export();source['classes']['differentialPairClasses']={'DP':['SIGNAL','OTHER']}
    assert parse(source)['nets']['SIGNAL']['differential_pair']=='DP'
    with pytest.raises(ValueError,match='coupled routing policy'):policy(source)


def test_unavailable_export_and_unproven_units_are_refused():
    with pytest.raises(ValueError,match='unavailable'):parse(None)
    with pytest.raises(ValueError,match='provenance'):
        parse_autoroute_rules(export(),['SIGNAL'],source_api='unknown')
    source=export();source['units']='mil'
    with pytest.raises(ValueError,match='Unit declaration'):parse(source)
    with pytest.raises(ValueError,match='routing layers'):
        parse({'kind':'pcb','units':'mm','rule':[]})


def test_both_export_layer_formats_and_disabled_layers_are_checked():
    source=export();source['layers']={'route':[1,2],'notRoute':[15,16]}
    assert parse(source)['layers']==[1,2]
    with pytest.raises(ValueError,match='disabled'):parse(source,layers=[15])
    source['layers']=[dict(layerID=1,isRoute=True),dict(layerID=2,isRoute=False)]
    assert parse(source)['layers']==[1]


def test_missing_unknown_and_duplicate_net_rule_mapping_is_refused():
    source=export();source['nets'][0]['safeClearance']='unknown'
    with pytest.raises(ValueError,match='rule is missing'):parse(source)
    source=export();source['nets'].append(deepcopy(source['nets'][0]))
    with pytest.raises(ValueError,match='Ambiguous official network'):parse(source)
    source=export();source['nets'][0]['routing']=False
    with pytest.raises(ValueError,match='disabled for routing'):parse(source)
    source=export();source['nets']=[]
    with pytest.raises(ValueError,match='Network missing'):parse(source)
