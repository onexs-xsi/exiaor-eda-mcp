import pytest

from exiaor_eda_mcp.schematic_topology import footprint, segments


def graph(*lines, budget=100):
    return segments(dict(WIRE={'a':{},'b':{}}, LINE={i:dict(lineGroup=group,startX=x,startY=y,endX=u,endY=v)
        for i,(group,x,y,u,v) in enumerate(lines)}),budget)


def test_segment_contacts_are_not_automatic_connections():
    left=('a',0,1,4,1)
    assert graph(left,('a',2,0,2,1))['branches']==[(2,1)]
    assert graph(left,('a',2,0,2,2))['crossing_count']==1
    result=graph(left,('b',2,0,2,1))
    assert result['contact_points']==[(2,1)] and result['branch_count']==0
    assert not graph(left,('a',2,0,2,1),budget=0)['complete']
    assert not graph(left,('a',2,0,3,1))['complete']


@pytest.mark.parametrize('pads,matched', [(['1','2'],True), (['1','2','2'],False), (['1','3'],False),([],False)])
def test_pin_pad_numbering(pads,matched):
    docs={'DEVICE':{'D':{'META':{'META':{'attributes':{'Footprint':'F'}}}}},
          'FOOTPRINT':{'F':{'PAD':{str(i):{'num':n} for i,n in enumerate(pads)}}}}
    part=dict(device='D',symbol='S',ref='R1',pins=[dict(number='1'),dict(number='2')])
    assert footprint(part,{},docs)['one_to_one'] is matched
    assert not footprint(part,{'Footprint':'invalid'},docs)['one_to_one']


def test_overlapping_and_clipped_pdf_glyphs_are_flagged():
    from exiaor_eda_mcp.schematic_text_review import measure
    boxes=[(1,(0,0,10,10)),(2,(5,5,10,10)),(3,(18,18,22,22))]
    result=measure(boxes,(20,20))
    assert result['overlapping_glyphs']==[(1,2)] and result['clipped_glyphs']==[3]
    assert measure([], (20,20))['review_required']
    assert measure(boxes,(20,20),budget=0)['pair_limit']
    assert not measure(boxes[:1], (20,20))['review_required']
