from copy import deepcopy
import pytest
from exiaor_eda_mcp.lab_workflows import verify_saved_view


def test_saved_view_preserves_copper_and_only_accepts_observed_display_defaults():
    before={'document':{'id':'pcb','project_id':'test'},'records':[
        {'type':'LAYER','id':'layer','properties':{'inactiveColor':'#a.492f','name':'Top'}},
        {'type':'RULE_SELECTOR','id':'["RULE_SELECTOR",["NET",""]]','properties':{'ruleKeyValue':{}}},
        {'type':'LINE','id':'trace','properties':{'netName':'NET','startX':1,'endX':10}}]}
    after=deepcopy(before)
    after['records'][0]['properties']['inactiveColor']='#0a492f'
    after['records'][1]['properties']['ruleKeyValue']={'NET_LENGTH_TOLERANCE':['default',None]}
    assert len(verify_saved_view(before,after))==2
    after['records'][2]['properties']['netName']='WRONG'
    with pytest.raises(ValueError,match='unapproved'):verify_saved_view(before,after)


def schematic():
    return {'document':{'id':'page','project_id':'test'},'records':[
        {'type':'COMPONENT','id':'component','properties':{'x':610,'y':-495,'rotation':0,'zIndex':300}},
        {'type':'ATTR','id':'designator','properties':{'parentId':'component','key':'Designator','value':'IC1',
            'keyVisible':False,'valueVisible':True,'zIndex':0}},
        {'type':'ATTR','id':'name','properties':{'parentId':'component','key':'Name','value':'RH850',
            'keyVisible':False,'valueVisible':True,'zIndex':71}},
        {'type':'ATTR','id':'hidden','properties':{'parentId':'component','key':'Device','value':'exact-device',
            'keyVisible':False,'valueVisible':False,'zIndex':-3}},
        {'type':'WIRE','id':'wire','properties':{'x':610,'y':-495,'net':'P10[3]'}},
    ]}


def props(snapshot,identity):
    return next(row['properties'] for row in snapshot['records'] if row['id']==identity)


def test_reopen_accepts_only_bounded_component_xy_and_no_strike_materialization():
    before=schematic();after=deepcopy(before)
    props(after,'component').update(x=609.9999999999999,y=-495.00000000000006)
    props(after,'designator')['strikeout']=False
    result=verify_saved_view(before,after)
    assert {v['field'] for v in result}=={'x','y','strikeout'}
    assert all(v.get('absolute_tolerance',1e-6)==1e-6 for v in result)
    assert props(before,'component')['x']==610 and 'strikeout' not in props(before,'designator')


@pytest.mark.parametrize('identity,field,value',[
    ('component','x',610.000002),('component','y',-494.999998),
    ('component','rotation',.0000001),('component','zIndex',301),
    ('component','x',True),('component','x',float('nan')),('component','x',float('inf')),
    ('wire','x',609.9999999999999),('designator','x',.0000001),
    ('designator','strikeout',True),('designator','strikeout',0),('designator','value','different'),
])
def test_reopen_rejects_geometry_metadata_or_nonfalse_strike_changes(identity,field,value):
    before=schematic();after=deepcopy(before);props(after,identity)[field]=value
    with pytest.raises(ValueError,match='unapproved'):verify_saved_view(before,after)


@pytest.mark.parametrize('old,new',[(None,False),(False,None)])
def test_explicit_null_false_strikeout_is_equivalent(old,new):
    before=schematic();after=deepcopy(before)
    props(before,'designator')['strikeout']=old;props(after,'designator')['strikeout']=new
    assert verify_saved_view(before,after)[0]['field']=='strikeout'


def test_component_attribute_renumbering_preserves_visible_order_and_hidden_values():
    before=schematic();after=deepcopy(before)
    props(after,'designator')['zIndex']=67
    props(after,'name')['zIndex']=71
    props(after,'hidden')['zIndex']=77
    result=verify_saved_view(before,after)
    assert len(result)==2 and all(v['field']=='zIndex' for v in result)
    assert all(v['parent_id']=='component' for v in result)
    assert all(v['potentially_visible_order']==['designator','name'] for v in result)


def test_unknown_visibility_is_included_in_order_proof_not_assumed_hidden():
    before=schematic();after=deepcopy(before)
    for value in [before,after]:props(value,'hidden').update(keyVisible=None,valueVisible=None)
    # Same monotonic order is still provable even if the inherited attribute is visible.
    props(after,'hidden')['zIndex']=64;props(after,'designator')['zIndex']=67
    result=verify_saved_view(before,after)
    assert result[0]['potentially_visible_order']==['hidden','designator','name']
    assert result[0]['inherited_visibility_ids']==['hidden']
    # The actual IC1 pattern moves the unknown-visibility Unique ID past Name.
    props(after,'hidden')['zIndex']=77
    with pytest.raises(ValueError,match='Cannot prove visible ATTR stacking order'):
        verify_saved_view(before,after)


@pytest.mark.parametrize('change',[
    lambda v:props(v,'designator').update(zIndex=80),
    lambda v:props(v,'designator').update(zIndex=71),
    lambda v:props(v,'name').update(valueVisible=False),
    lambda v:props(v,'hidden').update(value='different-device'),
    lambda v:props(v,'name').update(parentId='another-component'),
    lambda v:props(v,'name').update(zIndex=None),
    lambda v:props(v,'designator').update(zIndex=True),
])
def test_renumbering_rejects_reversal_ties_visibility_or_other_child_changes(change):
    before=schematic();after=deepcopy(before);props(after,'designator')['zIndex']=67;change(after)
    with pytest.raises(ValueError):verify_saved_view(before,after)


def test_renumbering_requires_component_parent_and_no_unchecked_non_attribute_child():
    before=schematic();after=deepcopy(before);props(after,'designator')['zIndex']=67
    for value in [before,after]:
        value['records'].append({'type':'TEXT','id':'nested-text','properties':{'parentId':'component','value':'unknown stacking','zIndex':30}})
    with pytest.raises(ValueError,match='non-attribute component children'):verify_saved_view(before,after)
    for value in [before,after]:
        value['records']=[r for r in value['records'] if r['id'] not in ('component','nested-text')]
    with pytest.raises(ValueError,match='component parent'):verify_saved_view(before,after)


def test_unchanged_second_reopen_and_duplicate_records_are_distinct():
    before=schematic()
    assert verify_saved_view(before,deepcopy(before))==[]
    before['records'].append(deepcopy(before['records'][1]))
    with pytest.raises(ValueError,match='ambiguous'):verify_saved_view(before,deepcopy(before))


def test_hidden_library_style_materialization_keeps_visible_order_check():
    before=schematic();after=deepcopy(before)
    props(after,'hidden').update(fontFamily=None,fontWeight=None,italic=None,underline=None,zIndex=77)
    props(after,'designator')['zIndex']=67
    result=verify_saved_view(before,after)
    assert {'fontFamily','fontWeight','italic','underline','zIndex'} <= {r['field'] for r in result}
    props(after,'designator')['zIndex']=80
    with pytest.raises(ValueError,match='stacking order'):verify_saved_view(before,after)


def hidden_pin_name():
    before=schematic()
    before['records'].append({'type':'ATTR','id':'pinname','properties':{
        'parentId':'component-pin1','key':'Pin Name','value':'1','x':610,'y':-495,
        'keyVisible':False,'valueVisible':False,'rotation':0,'zIndex':1}})
    return before


def test_hidden_pin_name_can_resolve_library_text_position_without_moving_pin():
    before=hidden_pin_name();after=deepcopy(before)
    props(after,'pinname').update(x=622,y=-484.08502,fontFamily=None,fontWeight=False,italic=False,underline=False,strikeout=False)
    assert {r['field'] for r in verify_saved_view(before,after)}=={'x','y','fontFamily','fontWeight','italic','underline','strikeout'}
    assert props(after,'component')==props(before,'component')


@pytest.mark.parametrize('mutation',[
    {'value':'wrong'}, {'parentId':'wrong-pin'}, {'key':'NET'}, {'rotation':90},
    {'valueVisible':True}, {'x':True}, {'x':float('nan')}, {'x':1e8}, {'fontWeight':True},
])
def test_hidden_pin_defaults_never_accept_semantic_or_visibility_changes(mutation):
    before=hidden_pin_name();after=deepcopy(before)
    props(after,'pinname').update({'x':622,'fontFamily':None,**mutation})
    with pytest.raises(ValueError):verify_saved_view(before,after)


@pytest.mark.parametrize('visibility',[None,True])
def test_inherited_or_visible_pin_text_positions_remain_exact(visibility):
    before=hidden_pin_name();props(before,'pinname')['valueVisible']=visibility;after=deepcopy(before)
    props(after,'pinname').update(x=622,fontFamily=None)
    with pytest.raises(ValueError):verify_saved_view(before,after)
