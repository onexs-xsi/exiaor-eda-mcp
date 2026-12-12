import pytest

from exiaor_eda_mcp.source_verify import materialization_overrides


def test_inherited_values_may_be_materialized_but_not_changed_or_shown():
    key = ('ATTR', 'a')
    added = {'parentId':'c', 'key':'Supplier Part', 'value':'C1523', 'x':None, 'y':None, 'valueVisible':None}
    assert materialization_overrides({}, {key:added}, {'c':{'Supplier Part':'C1523'}}, {}) == {key:added}
    with pytest.raises(ValueError, match='value'):
        materialization_overrides({}, {key:{**added,'value':'C999'}}, {'c':{'Supplier Part':'C1523'}}, {})
    with pytest.raises(ValueError, match='hidden'):
        materialization_overrides({}, {key:{**added,'valueVisible':True}}, {'c':{'Supplier Part':'C1523'}}, {})


def test_default_name_resolution_requires_matching_original_runtime_attribute():
    key = ('ATTR','label')
    before = {'parentId':'c','key':'Name','value':None,'rotation':None,'x':100,'y':200}
    after = {**before,'value':'={Value}','rotation':0}
    assert materialization_overrides({key:before},{key:after},{},{'label':{'Value':'={Value}','Rotation':0}}) == {key:after}
    with pytest.raises(ValueError, match='Unexpected attribute'):
        materialization_overrides({key:before},{key:{**after,'x':101}},{},{'label':{'Value':'={Value}','Rotation':0}})
    with pytest.raises(ValueError, match='not part'):
        materialization_overrides({key:before},{key:after},{},{})
