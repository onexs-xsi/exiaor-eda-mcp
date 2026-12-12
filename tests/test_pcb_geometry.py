import pytest
from exiaor_eda_mcp.pcb_geometry import rectangle, verify_rectangle, placement_issues, translated_box, mil
from exiaor_eda_mcp.pcb_geometry import text_positions
from exiaor_eda_mcp.pcb_geometry import transformed_point, electrical_metrics
from exiaor_eda_mcp.pcb_optimize import optimize


def test_metric_outline_and_reversed_edges():
    board = rectangle(50, 50, -12.5, 7)
    lines = [dict(zip(('StartX','StartY','EndX','EndY'), e[2:]+e[:2]), Layer=11) for e in reversed(board['edges'])]
    result = verify_rectangle(lines, board)
    assert result['width_mm'] == pytest.approx(50, abs=1e-7)
    assert result['height_mm'] == pytest.approx(50, abs=1e-7)
    with pytest.raises(ValueError): verify_rectangle(lines+[lines[0]], board)
    lines[0]['StartX'] += 1
    with pytest.raises(ValueError): verify_rectangle(lines, board)
    for v in (float('nan'), True, 0, -50):
        with pytest.raises(ValueError): rectangle(v, 50)


def test_placement_accounts_for_stationary_parts_and_board_edges():
    box = translated_box({'X': mil(10), 'Y': mil(20)},
                         {k:mil(v) for k,v in dict(minX=8,maxX=12,minY=19,maxY=21).items()}, 5, 6)
    assert box == pytest.approx(dict(minX=3,maxX=7,minY=5,maxY=7))
    board = rectangle(50,50)
    assert not placement_issues({'U1':box}, board)
    assert placement_issues({'U1':box,'C1':box}, board)[0]['rule'] == 'footprint_envelope_spacing'
    assert placement_issues({'U1':dict(box,minX=-1)},board)[0]['rule'] == 'board_envelope'


def test_text_moves_off_pad_envelope_and_respects_bounded_search():
    t={'id':'a','ref':'R1','x':mil(10),'y':mil(10),'bbox_mm':dict(minX=10,maxX=12,minY=10,maxY=11)}
    body={'U1':dict(minX=9,maxX=13,minY=9,maxY=12)}
    changes,unresolved=text_positions([t],body,rectangle(50,50))
    assert not unresolved and len(changes)==1
    assert t['x']==mil(10)
    assert text_positions([t],body,rectangle(50,50),max_shift_mm=.5)[1]==['R1']


def test_rotation_and_net_constraint_identity():
    c=dict(Designator='R1',X=mil(10),Y=mil(10),Rotation=0,pad_geometry=[dict(PadNumber='1',X=mil(9),Y=mil(10),Net='A')])
    assert transformed_point(c,mil(9),mil(10),dict(x_mm=20,y_mm=20,rotation=90)) == pytest.approx((mil(20),mil(19)),abs=1e-7)
    with pytest.raises(ValueError):transformed_point(c,0,0,dict(x_mm=20,y_mm=20,rotation=45))
    d=dict(c,Designator='R2',pad_geometry=[dict(PadNumber='1',X=mil(10),Y=mil(10),Net='B')])
    rule=dict(from_ref='R1',from_pad='1',to_ref='R2',to_pad='1',max_mm=3)
    with pytest.raises(ValueError,match='same net'):electrical_metrics([c,d],[],[rule])


def test_optimizer_preserves_anchor_and_moves_conflicting_part():
    def device(ref,x):
        return dict(Designator=ref,X=mil(x),Y=mil(10),Rotation=0,
                    bbox={k:mil(v) for k,v in dict(minX=x-1,maxX=x+1,minY=9,maxY=11).items()},
                    pad_geometry=[dict(PadNumber='1',X=mil(x),Y=mil(10),Net='A')])
    result=optimize([device('U1',10),device('R1',11)],
                    [dict(ref='U1',x_mm=10,y_mm=10),dict(ref='R1',x_mm=11,y_mm=10)],rectangle(50,50),[],['U1'])
    assert not result['issues']
    assert result['placements'][0]==dict(ref='U1',x_mm=10,y_mm=10)


def test_preferred_label_slot_is_guarded_and_retains_horizontal_style():
    t={'id':'a','ref':'R1','x':mil(10),'y':mil(10),'bbox_mm':dict(minX=10,maxX=11,minY=10,maxY=11),
       'preferred':dict(x_mm=12,y_mm=10),'style':{'rotation':0,'alignMode':3}}
    changes,issues=text_positions([t],{},rectangle(50,50))
    assert not issues and changes[0]['after']==pytest.approx(dict(x=mil(12),y=mil(10),rotation=0,alignMode=3))
    bodies={'U1':dict(minX=12,maxX=13,minY=10,maxY=11)}
    assert text_positions([t],bodies,rectangle(50,50))[1]==['R1']
