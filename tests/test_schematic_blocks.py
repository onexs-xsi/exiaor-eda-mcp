from copy import deepcopy
import pytest

from exiaor_eda_mcp.schematic_blocks import optimize_blocks
from exiaor_eda_mcp import visual
from test_connected_workflows import geometry


def fixture():
    source,components,pins=geometry()
    for key in components:components[key].update(UniqueId='uid'+key,Designator='U1' if key=='a' else 'R1')
    source['project_netlist']={'components':{'uid'+key:{'pinInfoMap':{'1':{'net':'SIGNAL'}}} for key in components}}
    objects=[{'id':key,'kind':'body','bbox':{'minX':c['X']-5,'maxX':c['X']+5,'minY':c['Y']-5,'maxY':c['Y']+5}} for key,c in components.items()]
    objects += [{'id':'w:l1','kind':'wire','points':[[0,0],[40,0]]},{'id':'w:l2','kind':'wire','points':[[40,0],[40,40]]}]
    scene={'objects':objects,'conflicts':visual.conflicts(objects)}
    return source,scene,components,pins


def test_wired_anchor_participates_in_search_and_shortens_connection():
    args=fixture();before=deepcopy(args)
    result=optimize_blocks(*args,[{'id':'block','anchor':'U1','members':['R1']}],passes=1,max_evaluations=4)
    assert result['evaluations']==4
    assert result['geometry']['changes'][0]['primitive_id']=='a'
    assert result['after']['wire_length']<result['before']['wire_length']
    assert result['after']['cost']<result['before']['cost']
    assert result['after']['conflicts']==0 and args==before


def test_blocks_reject_ambiguous_or_out_of_scope_members():
    for members in [['U1'],['missing']]:
        with pytest.raises(ValueError):optimize_blocks(*fixture(),[{'id':'block','anchor':'U1','members':members}])
