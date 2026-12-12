"""Fixed-world SVG projection must preserve actual native engineering geometry."""
import pytest


def test_projection_matches_actual_six_wire_midpoints():
    from exiaor_eda_mcp.native_svg_render import projection

    result = projection({'left': -150, 'right': 1700, 'bottom': -50, 'top': 1250}, 3700, 2600)
    assert result['svg_view_box'] == [-150, -1250, 1850, 1300]
    assert result['scale'] == 2
    assert result['clip_rect'] == [0, 0, 3700, 2600]
    assert result['world_to_pixel'] == [2, 0, 0, -2, 300, 2500]
    # Expected pixels independently observed on the retained native export.
    for x, y, px, py in ((240, 300, 780, 1900), (525, 300, 1350, 1900),
                          (835, 300, 1970, 1900), (240, 750, 780, 1000),
                          (525, 750, 1350, 1000), (835, 750, 1970, 1000)):
        a, b, c, d, tx, ty = result['world_to_pixel']
        assert (a*x+c*y+tx, b*x+d*y+ty) == (px, py)


def test_projection_preserves_uniform_scale_with_letterbox():
    from exiaor_eda_mcp.native_svg_render import projection

    result = projection({'left': 0, 'right': 100, 'bottom': 0, 'top': 100}, 300, 200)
    assert result['scale'] == 2
    assert result['clip_rect'] == [50, 0, 200, 200]
    assert result['world_to_pixel'] == [2, 0, 0, -2, 50, 200]
    assert result['pixel_dimensions'] == [300, 200]


@pytest.mark.parametrize('region', [
    {'left': 0, 'right': 0, 'bottom': 0, 'top': 10},
    {'left': 0, 'right': 10, 'bottom': 10, 'top': 0},
    {'left': 0, 'right': float('inf'), 'bottom': 0, 'top': 10},
    {'left': float('nan'), 'right': 10, 'bottom': 0, 'top': 10},
    {'left': False, 'right': 10, 'bottom': 0, 'top': 10},
    {'left': 0, 'right': 10, 'bottom': 0, 'top': 10, 'x': 5},
])
def test_projection_rejects_unverifiable_world_region(region):
    from exiaor_eda_mcp.native_svg_render import projection

    with pytest.raises(ValueError):
        projection(region, 300, 200)


@pytest.mark.parametrize('dimensions', [(True, 200), (300.0, 200), (0, 200),
                                         (8193, 1), (8192, 8192)])
def test_projection_rejects_invalid_or_excessive_raster(dimensions):
    from exiaor_eda_mcp.native_svg_render import projection

    with pytest.raises(ValueError):
        projection({'left': 0, 'right': 100, 'bottom': 0, 'top': 100}, *dimensions)
