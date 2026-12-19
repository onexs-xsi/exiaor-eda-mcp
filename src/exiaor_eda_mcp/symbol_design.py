"""Advisory symbol layout rules; never alter existing electrical geometry."""
import re
import unicodedata


RULES_VERSION = '2026-09-23'
GUIDANCE = '''Advisory symbol style: explicit user side/position choices override these defaults, and missing top_pin_reason/bottom_pin_reason does not block geometry creation. Pin identities and pin/pad mapping still require validation. Custom symbol defaults: use left/right sides as the main wiring interfaces and group pins by circuit function, not package-number order. Leave the top unused unless the user requests it or it materially simplifies external circuitry; record top_pin_reason. Reserve the bottom for confirmed ground and datasheet NC pins; document other uses in bottom_pin_reason. An unused GPIO is not a datasheet NC and must not be renamed or electrically disconnected automatically.
Keep readable labels, useful group gaps and the smallest practical body width AND height; a larger rectangle is not a better design. Use short Chinese function labels inside the reusable library symbol: left English-name then Chinese explanation extending rightward, right Chinese explanation then English-name extending leftward. Keep real pin names/numbers and active-low meaning. Do not substitute one-off schematic TEXT for persistent library annotations or shrink text to hide collisions.
Provide pin.group and order related pins together; omitted offsets gain a 10-unit gap between groups. Explicit dimensions/offsets are preserved. symbol_design_review is advisory and estimates label extents; it does not certify native typography. Check native saved/reopened geometry and actual newly placed copies, including labels and pin/pad mapping. When replacing an existing instance, preserve designator, Unique ID, manufacturer, supplier, footprint and nets; plan connected wires before moving pins. Defaults never override an explicit user layout constraint.
Use the personal classification exiaor-eda-mcp (lowercase) unless the user names another. Keep description/source concise enough for native library fields, and inspect saved metadata for truncation. A saved symbol UUID or preview alone does not prove copy/placement fidelity.'''


def ground_or_nc(pin):
    """Conservative label hint for layout only, never an NC electrical flag."""
    if pin.get('type') == 'Ground':
        return True
    name = pin.get('name', '')
    if not isinstance(name, str):
        return False
    name = name.strip()
    return bool(re.match(r'^(?:[ADP]?GND|VSS|NC|N/C)(?=$|[\s/(]|[\u3400-\u9fff])', name, re.I))


def label_width(name, font_size=8):
    # CJK full-width glyphs need materially more room than ASCII letters.
    return sum(0 if unicodedata.combining(c) else
               font_size if unicodedata.east_asian_width(c) in {'W', 'F'} else
               font_size * (.33 if c.isspace() else .56) for c in name)


def group_steps(pins, pitch):
    return [pitch + (10 if a.get('group') and b.get('group') and a['group'] != b['group'] else 0)
            for a, b in zip(pins, pins[1:])]


def review_symbol(spec):
    s = spec.get('symbol')
    if not s:
        return {'state': 'not_measured', 'rules_version': RULES_VERSION,
                'reason': 'No generated symbol geometry; inspect referenced/copied native assets separately.'}
    sides = {side: [p for p in s['pins'] if p['side'] == side]
             for side in ('left', 'right', 'top', 'bottom')}
    findings = []

    def warn(code, message, pins=()):
        findings.append({'code': code, 'message': message, 'pins': [p['number'] for p in pins]})

    if sides['top'] and not s.get('top_pin_reason'):
        warn('top_reason_missing', '顶部默认不用；记录用户指定或外围电路收益。', sides['top'])
    bottom_signals = [p for p in sides['bottom'] if not ground_or_nc(p)]
    if bottom_signals and not s.get('bottom_pin_reason'):
        warn('bottom_signal', '底部默认接地/NC；其他信号需说明布局原因。', bottom_signals)
    misplaced = [p for p in s['pins'] if ground_or_nc(p) and p['side'] != 'bottom']
    if misplaced:
        warn('ground_nc_side', '默认将确认的接地/NC放在底部；显式布局保持不变。', misplaced)
    ungrouped = [p for p in sides['left'] + sides['right'] if not p.get('group')]
    if len(s['pins']) >= 6 and ungrouped:
        warn('functional_groups_missing', '补充 pin.group，按供电、采样、通信、配置等功能组织。', ungrouped)
    for side, pins in sides.items():
        axis = 'y' if side in {'left', 'right'} else 'x'
        ordered = sorted(pins, key=lambda p: -p[axis])
        seen, previous = set(), None
        for p in ordered:
            group = p.get('group')
            if group and group != previous and group in seen:
                warn('group_interleaved', f'{side} 同一功能组被其他组拆开。', [p])
            if group:
                seen.add(group)
            previous = group
        for a, b in zip(ordered, ordered[1:]):
            if a.get('group') and b.get('group') and a['group'] != b['group'] and a[axis]-b[axis] < s['pin_pitch']+10:
                warn('group_gap_small', f'{side} 功能组间建议比组内多留10单位。', [a, b])
    for left in sides['left']:
        for right in sides['right']:
            if abs(left['y']-right['y']) < 10 and label_width(left['name'])+label_width(right['name'])+16 > s['width']:
                warn('opposing_labels_tight', '相对引脚的标签可能挤压；先缩短中文解释，再调整宽度或错行。', [left, right])
    # Bottom/top pin names are rotated into the symbol body. Their vertical
    # extent can cross the final rows of side labels even when opposite side
    # labels fit. Keep this advisory: native font metrics still need inspection.
    for vertical_side in ('bottom', 'top'):
        edge = -s['height']/2 if vertical_side == 'bottom' else s['height']/2
        for vertical in sides[vertical_side]:
            reach = label_width(vertical['name']) + 2
            vx = (vertical['x']-5, vertical['x']+5)
            vy = (edge, edge+reach) if vertical_side == 'bottom' else (edge-reach, edge)
            for side in ('left', 'right'):
                for horizontal in sides[side]:
                    width = label_width(horizontal['name']) + 2
                    hx = (-s['width']/2, -s['width']/2+width) if side == 'left' else (s['width']/2-width, s['width']/2)
                    hy = (horizontal['y']-5, horizontal['y']+5)
                    if max(vx[0], hx[0]) < min(vx[1], hx[1]) and max(vy[0], hy[0]) < min(vy[1], hy[1]):
                        warn('perpendicular_labels_tight', '底部/顶部竖排标签可能侵入侧边引脚说明；调整宽度、偏移或缩短说明。', [vertical, horizontal])
    for p in s['pins']:
        span = s['width'] if p['side'] in {'left', 'right'} else s['height']
        if label_width(p['name'])+8 > span:
            warn('label_exceeds_body', '标签估计超出本体，须检查原生图像。', [p])
    # Only flag obvious excess when vertical labels cannot consume the space.
    used = max((abs(p['y']) for p in sides['left']+sides['right']), default=0)*2+20
    if not sides['top'] and not sides['bottom'] and sides['left']+sides['right'] and s['height'] > max(80, used*1.6):
        warn('excess_height', '上下留白明显偏大；保持字号和功能间隔后可缩小高度。')
    return {'state': 'advisory_findings' if findings else 'advisory_clear', 'rules_version': RULES_VERSION,
            'side_counts': {k: len(v) for k, v in sides.items()},
            'body': {'width': s['width'], 'height': s['height'], 'area': s['width']*s['height'], 'units': '10mil'},
            'findings': findings, 'native_visual_verified': False,
            'limitations': ['Estimated font metrics only; native labels, bottom/top text intersections and saved copies require visual inspection.']}
