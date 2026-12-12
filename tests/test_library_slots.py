"""Two-sided connector footprints must preserve layer, slot and board geometry."""
from copy import deepcopy
import pytest
from exiaor_eda_mcp.library_spec import validate_spec,commands,pad_shape,hole_shape,MIL
from exiaor_eda_mcp.library_workflows import verify_geometry
from exiaor_eda_mcp.library_export import _footprint_path,LibraryExportError


def raw():
    return {'kind':'footprint','name':'Slot fixture','source':'Mechanical regression fixture',
            'footprint':{'pads':[{'number':'SH','x':5,'y':-1,'kind':'tht','shape':'oval',
                                  'width':2,'height':4,'slot':{'width':1.5,'length':3.4,'rotation':90}}],
                         'outlines':[{'layer':11,'width':.1,'points':[[-8,-4],[-4,-4],[-4,0],[4,0],[4,-4],[8,-4]]}]}}


def test_slot_commands_and_real_obround_geometry():
    spec=validate_spec(raw());p=spec['footprint']['pads'][0];cmd=commands(spec,'footprint')
    assert pad_shape(p).covers(hole_shape(p))
    assert cmd[0]['args'][5]==['OVAL',pytest.approx(2*MIL),pytest.approx(4*MIL)]
    assert cmd[0]['args'][7]==['SLOT',pytest.approx(1.5*MIL),pytest.approx(3.4*MIL)]
    assert cmd[0]['args'][10]==90
    assert len(cmd)==6 and all(c['args'][1]==11 for c in cmd[1:])


def test_slot_rotation_is_checked_against_copper_annular_ring():
    r=raw();r['footprint']['pads'][0]['slot']['rotation']=0
    with pytest.raises(ValueError,match='annular'):validate_spec(r)


def test_overlapping_smd_copper_is_allowed_only_on_opposite_sides():
    r=raw();r['footprint']['pads']=[{'number':str(i),'x':0,'y':0,'kind':'smd',
                                 'shape':'rect','width':1,'height':2,'side':side} for i,side in enumerate(['top','bottom'])]
    s=validate_spec(r);assert [x['args'][0] for x in commands(s,'footprint')[:2]]==[1,2]
    r['footprint']['pads'][1]['side']='top'
    with pytest.raises(ValueError,match='clearance'):validate_spec(r)


@pytest.mark.parametrize('patch',[
    {'slot':{'width':2,'length':1}}, {'slot':{'width':1,'length':3},'drill':1},
    {'slot':{'width':float('nan'),'length':3}}, {'side':'bottom'},
])
def test_invalid_slot_fields_are_rejected(patch):
    r=raw();r['footprint']['pads'][0].update(patch)
    with pytest.raises(ValueError):validate_spec(r)


def test_explicit_outline_rejects_self_intersection_and_unknown_layer():
    r=raw();r['footprint']['outlines'][0]['points']=[[0,0],[2,2],[0,2],[2,0]]
    with pytest.raises(ValueError,match='self-intersect'):validate_spec(r)
    r=raw();r['footprint']['outlines'][0]['layer']=1
    with pytest.raises(ValueError,match='layer'):validate_spec(r)


def test_rectangle_source_path_validates_dimensions():
    _footprint_path(['R',0,0,2,3,0,0])
    with pytest.raises(LibraryExportError):_footprint_path(['R',0,0,0,3,0,0])


def native_fixture():
    import json
    spec=validate_spec(raw())['footprint'];p=spec['pads'][0];slot=p['slot']
    item={'PrimitiveId':'pad','PadNumber':'SH','X':5*MIL,'Y':-MIL,'Rotation':0,
          'Pad':['OVAL',2,4*MIL],'Hole':['SLOT',1.5*MIL,3.4*MIL],'Metallization':True,'Layer':12}
    source={'num':'SH','centerX':5*MIL,'centerY':-MIL,'padAngle':0,'defaultPad':{'padType':'OVAL','width':2*MIL,'height':4*MIL},
            'hole':{'holeType':'SLOT','width':3.4*MIL,'height':1.5*MIL},'relativeAngle':90}
    graphics=[{'Layer':l['layer'],'LineWidth':l['width']*MIL,
               **dict(zip(['StartX','StartY','EndX','EndY'],[v*MIL for v in l['points']]))} for l in spec['lines']]
    return spec,{'items':[item],'source':json.dumps({'type':'PAD','id':'pad'})+'||'+json.dumps(source),'graphics':graphics}


def test_current_native_oval_getter_units_do_not_hide_source_or_outline_corruption():
    spec,response=native_fixture();assert verify_geometry('footprint',spec,response)['verified']
    rounded=deepcopy(response);rounded['items'][0]['X']=round(rounded['items'][0]['X'],1)
    rounded['items'][0]['Y']=round(rounded['items'][0]['Y'],1)
    assert verify_geometry('footprint',spec,rounded)['verified']
    bad=deepcopy(response);bad['source']=bad['source'].replace('"relativeAngle": 90','"relativeAngle": 0')
    with pytest.raises(ValueError,match='slot'):verify_geometry('footprint',spec,bad)
    bad=deepcopy(response);bad['graphics'][0]['Layer']=13
    with pytest.raises(ValueError,match='line geometry'):verify_geometry('footprint',spec,bad)
