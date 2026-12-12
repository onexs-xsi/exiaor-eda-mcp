import math
import pytest
from exiaor_eda_mcp.visual_workflows import image_region


def test_editor_image_region_has_explicit_order_and_finite_bounds():
    assert image_region({'left': 2, 'right': 10, 'top': 15, 'bottom': -10}) == [2, 10, 15, -10]
    for value in [{'left':0}, {'left':0,'right':1,'top':0,'bottom':1,'tab_id':'another'},
                  {'left':0,'right':1,'top':0,'bottom':math.inf},
                  {'left':True,'right':2,'top':0,'bottom':1},
                  {'left':0,'right':1,'top':0,'bottom':1}]:
        with pytest.raises(ValueError):image_region(value)
