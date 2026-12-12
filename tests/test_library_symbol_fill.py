"""A requested body color must survive planning and independent native reads."""
from copy import deepcopy
import json

import pytest

from exiaor_eda_mcp.library_spec import validate_spec, commands, preview_svg
from exiaor_eda_mcp.library_workflows import verify_geometry
from exiaor_eda_mcp.library_export import _symbol


def fixture(color='#FFFFCC'):
    return {'kind': 'symbol', 'name': 'Fill fixture', 'source': 'Current EDA 4.1.99 rectangle API',
            'symbol': {'width': 80, 'height': 40, 'fill_color': color,
                       'pins': [{'number': '1', 'name': 'GPIO1', 'type': 'BI', 'side': 'left', 'offset': 0}]}}


def test_requested_color_reaches_native_solid_fill_and_preview():
    raw = fixture()
    original = deepcopy(raw)
    spec = validate_spec(raw)
    assert raw == original
    assert commands(spec, 'symbol')[0]['args'] == [-40, 20, 80, 40, 0, 0, None, '#ffffcc', None, None, 'Solid']
    assert 'fill="#ffffcc"' in preview_svg(spec)
    raw['symbol'].pop('fill_color')
    plain = validate_spec(raw)
    assert commands(plain, 'symbol')[0]['args'] == [-40, 20, 80, 40]
    assert 'fill="#fff8d5"' not in preview_svg(plain)


@pytest.mark.parametrize('bad', [None, True, '#ffc', '#ffffcc80', 'yellow', 'url(file:///x)', '#gggggg'])
def test_invalid_or_nonopaque_body_color_is_rejected(bad):
    with pytest.raises(ValueError, match='fill_color'):
        validate_spec(fixture(bad))


@pytest.mark.parametrize('color,style', [('#ffffff', 'Solid'), ('#ffffcc', 'None'), (None, 'Solid')])
def test_geometry_cannot_pass_if_host_ignored_color_or_fill_mode(color, style):
    spec = validate_spec(fixture())['symbol']
    response = {'items': [{'PinNumber': '1', 'PinName': 'GPIO1', 'X': -60, 'Y': 0,
                           'Rotation': 180, 'PinLength': 20, 'pinType': 'BI'}],
                'graphics': [{'PrimitiveId': 'r', 'TopLeftX': -40, 'TopLeftY': -20,
                              'Width': 80, 'Height': 40, 'Rotation': 0,
                              'FillColor': color, 'FillStyle': style}],
                'source': '{"type":"PART","id":"p"}||{"title":"part"}|\n'
                          '{"type":"RECT","id":"r"}||{"partId":"p","dotX1":-40,"dotX2":40,"dotY1":-20,"dotY2":20,"fillColor":"#ffffcc","fillStyle":"SOLID"}'}
    with pytest.raises(ValueError, match='fill differs'):
        verify_geometry('symbol', spec, response)
    response['graphics'][0].update(FillColor='#ffffcc', FillStyle='Solid')
    assert verify_geometry('symbol', spec, response)['verified']
    response['graphics'][0]['FillStyle'] = None
    assert verify_geometry('symbol', spec, response)['verified']
    response['source'] = response['source'].replace('"fillStyle":"SOLID"', '"fillStyle":null')
    with pytest.raises(ValueError, match='source fill differs'):
        verify_geometry('symbol', spec, response)


def test_saved_archive_exposes_body_fill_from_its_referenced_line_style():
    rows = [['DOCTYPE', 'SYMBOL', '1.1'], ['PART', 'unit', {'BBOX': [-40, -20, 40, 20]}],
            ['LINESTYLE', 'unused', '#000000', 0, '#ffffff', 1, 0],
            ['LINESTYLE', 'yellow', '#a00000', 0, '#ffffcc', 1, 1],
            ['RECT', 'body', -40, 20, 40, -20, 0, 0, 0, 'yellow', 0],
            ['PIN', 'p', 'N', 0, -60, 0, 20, 0],
            ['ATTR', 'a', 'p', 'NUMBER', '1'], ['ATTR', 'b', 'p', 'NAME', 'GPIO1'],
            ['ATTR', 'c', 'p', 'Pin Type', 'BI']]
    exported = _symbol({'SYMBOL/symbol.esym': '\n'.join(json.dumps(r) for r in rows).encode()}, 'symbol')
    assert exported['rectangles'] == [{'id': 'body', 'part': 'unit', 'fill_color': '#ffffcc', 'fill_style': 1}]
