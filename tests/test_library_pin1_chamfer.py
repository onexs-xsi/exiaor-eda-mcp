from copy import deepcopy

import pytest
from shapely.geometry import LineString

from exiaor_eda_mcp.library_spec import MIL, commands, pad_shape, validate_spec


def fixture(corner='bottom_left', size=.8):
    return {'kind':'footprint','name':'QFP orientation fixture','source':'Isolated geometry fixture',
            'footprint':{'pads':[{'number':'1','x':-3.75,'y':-5.75,'width':.25,'height':1.1,'kind':'smd','shape':'rect'}],
                         'body':{'width':10,'height':10,'chamfer':{'corner':corner,'size':size}}}}


@pytest.mark.parametrize('corner,diagonal',[
    ('bottom_left',[-5,-4.2,-4.2,-5]),('bottom_right',[4.2,-5,5,-4.2]),
    ('top_right',[5,4.2,4.2,5]),('top_left',[-4.2,5,-5,4.2])])
def test_corner_is_unambiguous_and_emitted_in_native_mils(corner,diagonal):
    raw=fixture(corner);before=deepcopy(raw);spec=validate_spec(raw);fp=spec['footprint']
    assert raw==before
    assert any(line==pytest.approx(diagonal) for line in fp['silk'])
    assert fp['body']['width']==fp['body']['height']==10
    assert fp['pads'][0]['number']=='1'
    native=commands(spec,'footprint')
    assert any(row['path']=='pcb_PrimitiveLine.create' and row['args'][2:6]==pytest.approx([v*MIL for v in diagonal]) for row in native)
    for line in fp['silk']:
        segment=LineString([line[:2],line[2:]])
        assert segment.distance(pad_shape(fp['pads'][0]))>=fp['silk_clearance']+.075-1e-8


def test_chamfer_follows_nonzero_body_center():
    raw=fixture();raw['footprint']['body'].update(x=20,y=30)
    fp=validate_spec(raw)['footprint']
    assert any(line==pytest.approx([15,25.8,15.8,25]) for line in fp['silk'])


@pytest.mark.parametrize('chamfer',[{},[],{'corner':[],'size':.8},{'corner':'left','size':.8},
    {'corner':'bottom_left','size':True},{'corner':'bottom_left','size':float('nan')},
    {'corner':'bottom_left','size':.1},{'corner':'bottom_left','size':6}])
def test_invalid_orientation_spec_is_rejected(chamfer):
    raw=fixture();raw['footprint']['body']['chamfer']=chamfer
    with pytest.raises(ValueError):validate_spec(raw)


def test_clearance_clipping_must_not_erase_pin1_mark():
    raw=fixture();raw['footprint']['pads'][0].update(x=-4.6,y=-4.6,width=.5,height=.5)
    with pytest.raises(ValueError,match='Pin-1 chamfer conflicts'):validate_spec(raw)
