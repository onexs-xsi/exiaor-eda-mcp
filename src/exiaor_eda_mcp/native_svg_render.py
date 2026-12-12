"""Explicit fixed-world projection for native SVG exports, separate from viewport.

Geometry validation stays independent of Qt and the service. The eventual
offscreen worker can reject invalid captures before initializing a GUI runtime.
"""
import math
import base64
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET


MAX_IMAGE_EDGE = 8192
MAX_IMAGE_PIXELS = 32 * 1024 * 1024
VERIFIED_FONT_PROPERTIES = {'font-family', 'font-size', 'font-weight', 'font-style'}


def projection(region: dict, width: int, height: int) -> dict:
    """Describe a uniform world-to-pixel transform with centered letterboxing."""
    if (type(width) is not int or type(height) is not int
            or min(width, height) < 1 or max(width, height) > MAX_IMAGE_EDGE
            or width * height > MAX_IMAGE_PIXELS):
        raise ValueError('Raster requires integer positive dimensions within edge/pixel budgets')
    if not isinstance(region, dict) or set(region) != {'left', 'right', 'bottom', 'top'}:
        raise ValueError('Projection region requires exactly left/right/bottom/top')
    if any(type(value) not in (int, float) or not math.isfinite(value) for value in region.values()):
        raise ValueError('Projection coordinates must be finite numbers')
    left, right, bottom, top = (region[key] for key in ('left', 'right', 'bottom', 'top'))
    span_x, span_y = right - left, top - bottom
    if (span_x <= 0 or span_y <= 0 or not math.isfinite(span_x) or not math.isfinite(span_y)):
        raise ValueError('Projection requires finite left < right and bottom < top')
    scale = min(width / span_x, height / span_y)
    draw_width, draw_height = span_x * scale, span_y * scale
    offset_x, offset_y = (width - draw_width) / 2, (height - draw_height) / 2
    affine = [scale, 0, 0, -scale, offset_x - left * scale, offset_y + top * scale]
    if scale <= 0 or any(not math.isfinite(value) for value in affine):
        raise ValueError('Projection transform exceeds finite numeric range')
    return {'region': dict(region), 'svg_view_box': [left, -top, span_x, span_y],
            'pixel_dimensions': [width, height], 'scale': scale,
            'clip_rect': [offset_x, offset_y, draw_width, draw_height],
            'world_to_pixel': affine}


def svg_text_segments(raw: bytes, *, _depth=0) -> list[dict]:
    """Validate supported native resources; inspect without rewriting SVG bytes."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 8 * 1024 * 1024:
        raise ValueError('Native SVG exceeds the byte budget')
    if _depth > 4:
        raise ValueError('Nested native SVG resource depth exceeds the budget')
    if re.search(rb'<!DOCTYPE|<!ENTITY', raw, re.I):
        raise ValueError('Native SVG declarations are unsupported')
    root = ET.fromstring(raw)
    if root.tag != '{http://www.w3.org/2000/svg}svg':
        raise ValueError('A complete native SVG document is required')
    allowed = {'svg', 'g', 'defs', 'style', 'pattern', 'mask', 'rect', 'path', 'polyline',
               'polygon', 'circle', 'ellipse', 'line', 'text', 'tspan', 'image', 'clipPath',
               'symbol', 'linearGradient', 'radialGradient', 'stop', 'title', 'desc'}
    initial = {}
    resource_segments = []
    for node in root.iter():
        tag = node.tag.rsplit('}', 1)[-1]
        if tag not in allowed:
            raise ValueError('Unverified native SVG feature: ' + tag)
        if tag == 'style':
            css = node.text or ''
            rules = re.findall(r'([^{}]+)\{([^{}]*)\}', css)
            if ''.join(a+'{'+b+'}' for a, b in rules).replace(' ', '') != css.strip().replace(' ', ''):
                raise ValueError('Unverified native SVG stylesheet')
            for selector, declarations in rules:
                if selector.strip() != '*':
                    raise ValueError('Unverified native SVG CSS selector')
                initial.update(_declarations(declarations))
            _local_style_resources(css)
        for name, value in node.attrib.items():
            local = name.rsplit('}', 1)[-1]
            _check_text_property(local)
            if local.lower().startswith('on') or local == 'filter':
                raise ValueError('Unverified native SVG attribute: ' + local)
            if local == 'href' and not value.startswith('#'):
                if tag != 'image' or not re.match(r'^data:image/(?:png|jpeg|webp|svg\+xml);base64,', value):
                    raise ValueError('Only pinned inline image SVG resources are supported')
                blob = base64.b64decode(value.split(',', 1)[1], validate=True)
                if value.startswith('data:image/svg+xml;'):
                    resource_segments.extend(svg_text_segments(blob, _depth=_depth+1))
                else:
                    from PIL import Image
                    with Image.open(BytesIO(blob)) as image:
                        if image.width * image.height > MAX_IMAGE_PIXELS:
                            raise ValueError('SVG raster resource exceeds pixel budget')
                        image.verify()
            _local_style_resources(value)
    segments = resource_segments

    def text_segment(text, style):
        if not text or not text.strip():
            return
        family = style.get('font-family', '').strip(' \"\'')
        if not family or ',' in family:
            raise ValueError('SVG text requires an explicit verified font family')
        weight = {'normal': 400, 'bold': 700}.get(style.get('font-weight', 'normal'))
        if weight is None:
            weight = int(style['font-weight'])
        font_style = style.get('font-style', 'normal')
        if weight not in range(100, 1000, 100) or font_style not in ('normal', 'italic'):
            raise ValueError('Unverified native font style')
        segments.append({'text': text, 'family': family, 'weight': weight, 'italic': font_style == 'italic'})

    def visit(node, inherited, in_text=False):
        tag = node.tag.rsplit('}', 1)[-1]
        # Presentation attributes have specificity zero. The supported universal
        # stylesheet applies directly to every node, above attributes/inheritance;
        # normal inline declarations then win over that stylesheet.
        style = {**inherited, **{key: value for key, value in node.attrib.items() if key.startswith('font-')},
                 **initial,
                 **_declarations(node.attrib.get('style', ''))}
        in_text = in_text or tag in ('text', 'tspan')
        if in_text:
            text_segment(node.text, style)
        for child in node:
            visit(child, style, in_text)
            if in_text:
                text_segment(child.tail, style)
    visit(root, {})
    return segments


def _local_style_resources(value):
    for reference in re.findall(r'url\(([^)]*)\)', value, re.I):
        if not reference.strip(' \"\'').startswith('#'):
            raise ValueError('External native SVG style resource is unsupported')


def _declarations(value):
    result = {}
    for item in value.split(';'):
        if item.strip():
            key, separator, text = item.partition(':')
            if not separator:
                raise ValueError('Invalid native SVG declaration')
            key = key.strip().casefold()
            _check_text_property(key)
            result[key] = text.strip()
    return result


def _check_text_property(name):
    name = name.casefold()
    if (name in ('font', 'textlength', 'lengthadjust')
            or name.startswith('font-') and name not in VERIFIED_FONT_PROPERTIES):
        raise ValueError('Unverified native SVG font/text property: ' + name)


def render_contract(contract_path: Path) -> dict:
    """Private offscreen CLI entry: no token, configuration or service lifecycle."""
    from .native_svg_fonts import verified_font_bytes, load_qt_fonts, verify_text_runs
    contract_path = Path(contract_path).resolve()
    value = json.loads(contract_path.read_text(encoding='utf8'))
    if value.get('schema') != 1:
        raise ValueError('Unsupported render contract')
    geometry = projection(value['region'], *value['pixel_dimensions'])
    outputs = {}
    for key in ('output_png', 'output_json'):
        name = value[key]
        if not isinstance(name, str) or Path(name).name != name or name in ('', '.', '..'):
            raise ValueError('Render outputs must be new files beside the contract')
        outputs[key] = contract_path.parent / name
        if outputs[key].exists():
            raise ValueError('Render output already exists; no overwrite or replay')
    if outputs['output_png'] == outputs['output_json']:
        raise ValueError('Render image and metadata must be distinct')
    raw = Path(value['svg_path']).read_bytes()
    if sha256(raw).hexdigest() != value['svg_sha256']:
        raise ValueError('Native SVG bytes changed')
    segments = svg_text_segments(raw)
    profile = value['font_profile']
    font_bytes = verified_font_bytes(profile)
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QRectF, qInstallMessageHandler, qVersion
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    if QGuiApplication.instance() is not None:
        raise ValueError('Native SVG rendering requires its own isolated CLI process')
    font_directory = contract_path.parent / 'font-discovery'
    font_directory.mkdir(exist_ok=False)
    os.environ['QT_QPA_FONTDIR'] = str(font_directory)
    warnings = []
    previous = qInstallMessageHandler(lambda kind, context, message: warnings.append(str(message)))
    try:
        app = QGuiApplication(['render-svg', '-platform', 'offscreen'])
        load_qt_fonts(profile, font_bytes)
        runs = verify_text_runs(profile, segments)
        renderer = QSvgRenderer(QByteArray(raw))
        if not renderer.isValid():
            raise ValueError('Qt rejected the complete native SVG')
        renderer.setViewBox(QRectF(*geometry['svg_view_box']))
        image = QImage(*geometry['pixel_dimensions'], QImage.Format.Format_ARGB32_Premultiplied)
        if image.isNull():
            raise ValueError('Native SVG raster allocation failed')
        image.fill(0xffffffff)
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            clip = QRectF(*geometry['clip_rect'])
            painter.setClipRect(clip)
            renderer.render(painter, clip)
        finally:
            painter.end()
        if warnings:
            raise ValueError('Qt rendering warnings: ' + '; '.join(warnings))
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, 'PNG'):
            raise ValueError('Could not encode the native SVG projection')
        png = bytes(buffer.data())
        result = {'state': 'rendered', 'capture_method': 'native_svg_projection', 'viewport_verified': False,
                  'metadata_path': str(outputs['output_json']),
                  'svg_sha256': value['svg_sha256'], 'svg_bytes': len(raw), 'projection': geometry,
                  'font_profile_id': profile['id'], 'renderer': {'engine': 'QtSvg', 'version': qVersion(),
                     'background': '#ffffff', 'antialiasing': True, 'text_antialiasing': True,
                     'font_discovery': 'isolated_empty_directory'},
                  'text_runs': runs, 'gui_window_count': len(app.topLevelWindows()),
                  'image': {'path': str(outputs['output_png']), 'mime': 'image/png',
                            'bytes': len(png), 'sha256': sha256(png).hexdigest()}}
        with outputs['output_png'].open('xb') as stream:
            stream.write(png)
        with outputs['output_json'].open('x', encoding='utf8') as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        return result
    finally:
        qInstallMessageHandler(previous)
