import pytest
from shapely.geometry import LineString

from exiaor_eda_mcp import marker_contacts as M


def model(rotation=0):
    line = [20,0,30,0]
    return dict(segments=[dict(wire='one', shape=LineString([line[:2], line[2:]]))],
                pins={'a':[dict(PinNumber='1', X=0, Y=0, Rotation=rotation)]},
                wires={'one':dict(PrimitiveId='one', Net='GND', Line=line)},
                terms={'a1':dict(component_id='a', component_type='part', pin_number='1',
                                 point=[0,0], no_connect=False)})


def review(m, pos, net='GND', lead=None):
    return M.check(m, [(net,None,None,*pos,0,lead,'port','BI')], [dict(component_id='a', pin_number=1)])


def test_standalone_points_block_only_intersecting_marker_requests():
    from shapely.geometry import Point
    m = model(rotation=90)
    m['segments'].append(dict(wire='two', shape=Point(5,0)))
    m['wires']['two'] = dict(PrimitiveId='two', Net='GND', Line=[5,0,5,0])
    assert review(m, [0,10], lead=[0,0,0,10])
    with pytest.raises(ValueError, match='standalone wire point'):
        review(m, [5,0])
    with pytest.raises(ValueError, match='standalone wire point'):
        review(m, [10,0], lead=[0,0,10,0])


@pytest.mark.parametrize('fault',['wire','net','overlap','pin','coincident','slope','nc'])
def test_conflicting_marker_contacts_stop_before_dispatch(fault):
    m = model()
    if fault == 'coincident':
        m['terms']['x'] = m['terms']['a1']
    if fault == 'nc':
        m['terms']['a1']['no_connect'] = True
    if fault == 'overlap':
        m['segments'].append(dict(wire='two',shape=LineString([(25,0),(25,10)])))
    with pytest.raises(ValueError):
        if fault in ('net','overlap'):
            review(m, [25,0], 'OTHER' if fault == 'net' else 'GND')
        elif fault == 'pin':
            review(m, [0,0])
        else:
            end = [35,0] if fault == 'wire' else [5,5] if fault == 'slope' else [5,0]
            review(m, end, lead=[0,0,*end])


@pytest.mark.parametrize('with_lead', [True,False])
def test_marker_connection_must_retain_exact_wire_and_pin_identity(with_lead):
    start = model()
    end = [10,0] if with_lead else [25,0]
    targets = review(start, end, lead=[0,0,*end] if with_lead else None)
    after = model()
    after['terms']['m1'] = dict(component_id='m', point=end, no_connect=False)
    wires = []
    if with_lead:
        wires = [dict(PrimitiveId='w')]
        after['wires']['w'] = dict(PrimitiveId='w', Line=[0,0,*end])
        after['segments'].append(dict(wire='w', shape=LineString([(0,0), end])))
    args = (start, after, targets, [dict(PrimitiveId='m')], wires)
    contacts = M.verify(*args)
    assert contacts[0]['lead_pin_ids'] == (['a1'] if with_lead else [])
    assert contacts[0]['wire_ids'] == (['w'] if with_lead else ['one'])
    after['terms']['m1']['point'] = [99,20]
    with pytest.raises(ValueError, match='anchor'):
        M.verify(*args)
    after['terms']['m1']['point'] = end
    after['wires']['one']['Net'] = 'OTHER'
    with pytest.raises(ValueError, match='prior wire'):
        M.verify(*args)
