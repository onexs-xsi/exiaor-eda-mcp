"""Geometry invariants checked before a custom library asset can be created."""
from copy import deepcopy
import math

import pytest

from exiaor_eda_mcp.library_spec import validate_spec


def symbol_spec(count=4, side='left', **geometry):
    return {
        'kind': 'symbol', 'name': 'Grid fixture', 'source': 'Isolated geometry test',
        'symbol': {
            'pins': [{'number': str(i+1), 'side': side} for i in range(count)],
            **geometry,
        },
    }


@pytest.mark.parametrize('side', ['left', 'right', 'top', 'bottom'])
@pytest.mark.parametrize('pitch', [10, 15, 25, 35, 95, 100])
@pytest.mark.parametrize('count', [1, 2, 3, 4, 7])
def test_symbol_preserves_pitch_grid_and_body_margin(side, pitch, count):
    raw = symbol_spec(count, side, pin_pitch=pitch)
    original = deepcopy(raw)
    geometry = validate_spec(raw)['symbol']
    assert raw == original
    assert geometry['pin_pitch'] == pitch
    assert geometry['width'] % 10 == geometry['height'] % 10 == 0
    vertical = side in {'left', 'right'}
    offsets = [pin['y' if vertical else 'x'] for pin in geometry['pins']]
    assert all(a-b == pitch for a, b in zip(offsets, offsets[1:]))
    assert len(set(offsets)) == count
    assert abs((offsets[0]+offsets[-1])/2) <= 2.5
    span = geometry['height' if vertical else 'width']
    assert all(abs(offset) < span/2 for offset in offsets)
    for pin in geometry['pins']:
        assert pin['x'] % 5 == pin['y'] % 5 == 0
        rotation = math.radians(pin['rotation'])
        end_x = pin['x']+pin['length']*math.cos(rotation)
        end_y = pin['y']+pin['length']*math.sin(rotation)
        assert abs(end_x if vertical else end_y) == pytest.approx(
            geometry['width' if vertical else 'height']/2)


def test_odd_five_unit_pitch_rounds_automatic_body_size_up():
    assert validate_spec(symbol_spec(pin_pitch=15))['symbol']['height'] == 80
    assert validate_spec(symbol_spec(6, 'top', pin_pitch=15))['symbol']['width'] == 110


def test_empty_sides_do_not_constrain_explicit_body_dimensions():
    geometry = validate_spec(symbol_spec(1, pin_pitch=100, width=20))['symbol']
    assert geometry['width'] == 20
    assert geometry['pins'][0]['y'] == 0


@pytest.mark.parametrize('geometry, message', [
    ({'pin_pitch': 12}, '5-unit grid'),
    ({'pin_length': 12}, '5-unit grid'),
    ({'height': 75}, 'multiples of 10'),
    ({'pin_pitch': 15, 'height': 70}, 'too small'),
    ({'height': 5010}, 'finite'),
    ({'width': float('inf')}, 'finite'),
    ({'pin_pitch': float('nan')}, 'finite'),
    ({'pin_length': True}, 'finite'),
])
def test_invalid_explicit_symbol_geometry_is_not_silently_rounded(geometry, message):
    with pytest.raises(ValueError, match=message):
        validate_spec(symbol_spec(**geometry))


def test_automatic_symbol_size_still_respects_bounds():
    with pytest.raises(ValueError, match='finite'):
        validate_spec(symbol_spec(256, pin_pitch=100))


@pytest.mark.parametrize('asset', ['symbol', 'footprint'])
@pytest.mark.parametrize('value', [{}, [], '', False, 0])
def test_false_like_geometry_is_rejected_before_workflow_key_checks(asset, value):
    raw = {
        'kind': 'device', 'name': 'Reference fixture', 'source': 'Isolated test',
        'symbol_ref': {'uuid': 'existing-symbol', 'libraryUuid': 'personal'},
        asset: value,
    }
    with pytest.raises(ValueError, match='nonempty geometry object'):
        validate_spec(raw)


def test_optional_null_geometry_is_absent_in_normalized_spec():
    raw = {
        'kind': 'device', 'name': 'Reference fixture', 'source': 'Isolated test',
        'symbol_ref': {'uuid': 'existing-symbol', 'libraryUuid': 'personal'},
        'symbol': None, 'footprint': None,
    }
    normalized = validate_spec(raw)
    assert 'symbol' not in normalized and 'footprint' not in normalized
    assert normalized['symbol_ref'] == raw['symbol_ref']
    assert raw['symbol'] is None and raw['footprint'] is None


def test_classification_rejects_unsupported_third_level():
    raw = symbol_spec()
    raw['classification'] = ['exiaor-eda-mcp', 'Custom', 'Unsupported third level']
    with pytest.raises(ValueError, match='at most two names'):
        validate_spec(raw)


@pytest.mark.parametrize('side', ['left', 'right', 'top', 'bottom'])
def test_functional_groups_preserve_explicit_offsets(side):
    from exiaor_eda_mcp.library_spec import commands
    raw = symbol_spec(4, side)
    for pin, offset in zip(raw['symbol']['pins'], [150, 130, -40, -110]):
        pin['offset'] = offset
    spec = validate_spec(raw)
    axis = 'y' if side in {'left','right'} else 'x'
    assert [p[axis] for p in spec['symbol']['pins']] == [150,130,-40,-110]
    assert len(commands(spec,'symbol')) == 5
    assert all(abs(p[axis]) <= spec['symbol']['height' if axis == 'y' else 'width']/2-10 for p in spec['symbol']['pins'])

@pytest.mark.parametrize('offsets, extra, message', [
    ([20,20], {}, 'separation'),
    ([20,15], {}, 'separation'),
    ([20,7], {}, '5-unit grid'),
    ([float('nan'),0], {}, 'finite'),
    ([True,0], {}, 'finite'),
    ([50,0], {'height':100}, 'corner clearance'),
])
def test_bad_functional_offsets_rejected(offsets, extra, message):
    raw = symbol_spec(2, **extra)
    for pin, offset in zip(raw['symbol']['pins'], offsets):
        pin['offset'] = offset
    with pytest.raises(ValueError, match=message): validate_spec(raw)
