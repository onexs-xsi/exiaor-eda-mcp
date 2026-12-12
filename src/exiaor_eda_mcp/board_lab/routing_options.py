"""Options shared by manual tooling, background iterations and the workbench."""
from typing import Literal

from .layout import finite_number
from .manufacturing import profile_enabled, via_size_allowed


RoutingMode = Literal['line_45', 'line_90', 'arc_45', 'arc_90', 'arc_free', 'line_free', 'mixed_45']
ROUTING_MODES = {
    'line_45': '线条 45°',
    'line_90': '线条 90°',
    'arc_45': '圆弧 45°',
    'arc_90': '圆弧 90°',
    'arc_free': '圆弧自由角度',
    'line_free': '线条自由角度',
    'mixed_45': '线条圆弧混合',
}


def routing_mode(mode=None, corners=45):
    if mode is None:
        if type(corners) is not int or corners not in (45, 90):
            raise ValueError('拐角须为 45° 或 90°')
        return f'line_{corners}'
    if not isinstance(mode, str) or mode not in ROUTING_MODES:
        raise ValueError('请选择有效的布线模式')
    return mode


def grid_corners(mode):
    return 90 if mode.endswith('_90') else 45


def via_dimensions(diameter_mm, hole_mm, manufacturing_profile=None):
    if diameter_mm is None and hole_mm is None:
        return None
    if diameter_mm is None or hole_mm is None:
        raise ValueError('请同时填写过孔外径和孔径')
    diameter = finite_number(diameter_mm, '过孔外径')
    hole = finite_number(hole_mm, '过孔孔径')
    if not 0 < hole < diameter:
        raise ValueError('过孔孔径须大于 0 且小于外径')
    if profile_enabled(manufacturing_profile) and not via_size_allowed(diameter, hole):
        raise ValueError('过孔外径、孔径或环宽低于所选制板工艺下限')
    return diameter, hole
