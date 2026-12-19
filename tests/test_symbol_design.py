from copy import deepcopy
import xml.etree.ElementTree as ET

import pytest

from exiaor_eda_mcp.library_spec import validate_spec, preview_svg, commands
from exiaor_eda_mcp.symbol_design import review_symbol, GUIDANCE


def spec(pins, **geometry):
    return {'kind': 'symbol', 'name': '规则验证', 'source': 'Isolated rules test',
            'symbol': {'pins': pins, **geometry}}


def codes(result):
    return {f['code'] for f in result['findings']}


def test_ground_nc_defaults_do_not_disconnect_unused_gpio_or_change_electrical_types():
    raw = spec([{'number': '1', 'name': 'GND 地', 'type': 'Ground'},
                {'number': '2', 'name': 'NC 未连接'},
                {'number': '3', 'name': 'GPIO_UNUSED'},
                {'number': '4', 'name': 'GND_SENSE', 'side': 'right', 'type': 'IN'}])
    original = deepcopy(raw)
    result = validate_spec(raw)
    pins = {p['number']: p for p in result['symbol']['pins']}
    assert raw == original
    assert result['classification'] == ['exiaor-eda-mcp', 'Custom']
    assert [pins[n]['side'] for n in ['1', '2', '3', '4']] == ['bottom', 'bottom', 'left', 'right']
    assert pins['2']['type'] == 'Passive' and pins['4']['type'] == 'IN'
    assert all(c['path'] != 'sch_PrimitivePin.modify' for c in commands(result, 'symbol'))


@pytest.mark.parametrize('pitch', [10, 15, 20, 25])
def test_groups_gain_a_gap_without_reordering_pin_numbers(pitch):
    result = validate_spec(spec([{'number': n, 'group': g} for n, g in
                                [('8', '供电'), ('1', '供电'), ('7', '通信'), ('2', '通信')]], pin_pitch=pitch))
    pins = result['symbol']['pins']
    assert [p['number'] for p in pins] == ['8', '1', '7', '2']
    assert [a['y']-b['y'] for a,b in zip(pins, pins[1:])] == [pitch, pitch+10, pitch]
    assert all(p['y'] % 5 == 0 and abs(p['y']) < result['symbol']['height']/2 for p in pins)


def test_explicit_dimensions_offsets_sides_are_authoritative_and_reasons_are_advisory():
    raw = spec([{'number': '1', 'name': 'VS', 'side': 'top', 'offset': 0},
                {'number': '2', 'name': 'OUT', 'side': 'bottom', 'offset': 0}], width=80, height=40)
    s = validate_spec(raw)
    before = deepcopy(s)
    review = review_symbol(s)
    assert {'top_reason_missing', 'bottom_signal'} <= codes(review)
    assert s == before and s['symbol']['width'] == 80 and s['symbol']['height'] == 40
    raw['symbol'].update(top_pin_reason='用户指定顶侧电源', bottom_pin_reason='用户指定输出朝下')
    explained = validate_spec(raw)
    assert not {'top_reason_missing', 'bottom_signal'} & codes(review_symbol(explained))
    assert commands(s, 'symbol') == commands(explained, 'symbol')


def test_chinese_opposing_labels_size_and_collision_warning():
    raw = spec([{'number': '1', 'name': 'VBUS 母线电压', 'side': 'left'},
                {'number': '2', 'name': '配置数据 CFG3/SDA', 'side': 'right'}])
    automatic = validate_spec(raw)
    assert 'opposing_labels_tight' not in codes(review_symbol(automatic))
    raw['symbol']['width'] = 80
    explicit = validate_spec(raw)
    assert explicit['symbol']['width'] == 80
    assert 'opposing_labels_tight' in codes(review_symbol(explicit))


def test_bottom_ground_label_warns_when_it_enters_side_pin_text():
    pins = [{'number': '1', 'name': 'MIC2N 麦克风2负', 'side': 'left'},
            {'number': '2', 'name': 'MIC1N/DMIC_SCL 麦克风1负/数麦时钟', 'side': 'left'},
            {'number': '3', 'name': 'EP 散热焊盘接地', 'side': 'bottom', 'type': 'Ground'}]
    narrow = validate_spec(spec(pins, width=240, height=120, pin_pitch=20))
    wide = validate_spec(spec(pins, width=480, height=120, pin_pitch=20))
    assert 'perpendicular_labels_tight' in codes(review_symbol(narrow))
    assert 'perpendicular_labels_tight' not in codes(review_symbol(wide))


def test_groups_and_excess_height_are_reported_without_geometry_mutation():
    result = validate_spec(spec([{'number': '1', 'group': '供电', 'offset': 20},
                                 {'number': '2', 'group': '通信', 'offset': 10},
                                 {'number': '3', 'group': '供电', 'offset': 0}], height=200))
    assert {'group_interleaved', 'group_gap_small', 'excess_height'} <= codes(review_symbol(result))
    assert review_symbol(result)['native_visual_verified'] is False


def test_preview_keeps_names_inside_and_numbers_separate():
    result = validate_spec(spec([{'number': '1', 'name': 'VS 供电', 'side': 'left'},
                                 {'number': '2', 'name': '告警 ALERT_N', 'side': 'right'}]))
    root = ET.fromstring(preview_svg(result))
    texts = {e.text: e for e in root.iter('{http://www.w3.org/2000/svg}text')}
    assert texts['VS 供电'].attrib['text-anchor'] == 'start'
    assert texts['告警 ALERT_N'].attrib['text-anchor'] == 'end'
    assert texts['VS 供电'].attrib['font-size'] == '8'
    assert '1' in texts and '2' in texts


def test_referenced_geometry_is_not_claimed_as_reviewed():
    assert review_symbol({'symbol_ref': {'uuid': 'x', 'libraryUuid': 'y'}})['state'] == 'not_measured'
    assert 'top_pin_reason' in GUIDANCE and 'one-off schematic TEXT' in GUIDANCE
