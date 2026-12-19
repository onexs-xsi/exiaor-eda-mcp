"""Exercise actual isolated rendering; never connect to an EDA service."""
import hashlib
import base64
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from PIL import Image


@pytest.fixture
def fonts():
    paths = [Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / name
             for name in ('arial.ttf', 'simsun.ttc')]
    assert all(path.is_file() for path in paths), 'Tests require the current installed Windows font baseline'
    return paths


def profile(fonts):
    from exiaor_eda_mcp.native_svg_fonts import create_font_profile
    return create_font_profile(fonts, aliases={'宋体': 'SimSun'}, fallbacks={'Arial': ['SimSun']})


def contract(tmp_path, raw, font_profile):
    tmp_path.mkdir(exist_ok=True)
    source = tmp_path / 'native.svg'
    source.write_bytes(raw)
    value = {'schema': 1, 'svg_path': str(source), 'svg_sha256': hashlib.sha256(raw).hexdigest(),
             'region': {'left': 0, 'right': 100, 'bottom': 0, 'top': 100},
             'pixel_dimensions': [300, 200], 'font_profile': font_profile,
             'output_png': 'rendered.png', 'output_json': 'render-result.json'}
    path = tmp_path / 'render-contract.json'
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf8')
    return path, value


def run_worker(path, **kwargs):
    return subprocess.run([sys.executable, '-B', '-m', 'exiaor_eda_mcp', 'render-svg',
                           '--render-contract', str(path)], capture_output=True, text=True,
                          encoding='utf8', timeout=20, **kwargs)


SHAPES = ('<rect x="10" y="-60" width="20" height="20" fill="#ff0000"/>'
          '<rect x="-50" y="-60" width="20" height="20" fill="#00ff00"/>'
          '<text x="40" y="-50" font-family="Arial" font-size="10">R1验证</text>')


def svg(root='viewBox="-100 -200 400 400" width="400" height="400"', shapes=SHAPES):
    return f'<svg xmlns="http://www.w3.org/2000/svg" {root}>{shapes}</svg>'.encode()


def test_real_worker_preserves_world_pixels_and_source_under_page_bbox_change(tmp_path, fonts):
    saved_profile = profile(fonts)
    first, first_contract = contract(tmp_path / 'a', svg(), saved_profile)
    second, _ = contract(tmp_path / 'b', svg('viewBox="-1000 -3000 4000 5000" width="800" height="1000"'), saved_profile)
    before = (first.parent / 'native.svg').read_bytes()
    for path in (first, second):
        result = run_worker(path)
        assert result.returncode == 0, result.stderr
    assert (first.parent / 'native.svg').read_bytes() == before
    assert (first.parent / 'rendered.png').read_bytes() == (second.parent / 'rendered.png').read_bytes()
    with Image.open(first.parent / 'rendered.png') as image:
        assert image.size == (300, 200)
        assert image.getpixel((90, 100))[:3] == (255, 0, 0)
        assert image.getpixel((40, 100))[:3] == (255, 255, 255)
    metadata = json.loads((first.parent / 'render-result.json').read_text(encoding='utf8'))
    assert metadata['capture_method'] == 'native_svg_projection'
    assert metadata['viewport_verified'] is False
    assert metadata['projection']['world_to_pixel'] == [2, 0, 0, -2, 50, 200]
    assert metadata['svg_sha256'] == first_contract['svg_sha256']
    assert metadata['font_profile_id'] == saved_profile['id']
    assert metadata['gui_window_count'] == 0
    assert any(run['family'] == 'SimSun' for run in metadata['text_runs'])


def test_profile_rejects_alias_to_unrelated_face(fonts):
    from exiaor_eda_mcp.native_svg_fonts import create_font_profile
    with pytest.raises(ValueError, match='alias'):
        create_font_profile(fonts, aliases={'MadeUpFont': 'Arial'})


def test_worker_matches_font_family_case_using_exact_face_tables(tmp_path, fonts):
    saved = profile(fonts)
    path, _ = contract(tmp_path, svg(shapes='<text x="20" y="-50" font-family="simsun" font-size="10">验证</text>'), saved)
    result = run_worker(path)
    assert result.returncode == 0, result.stderr
    metadata = json.loads((tmp_path / 'render-result.json').read_text(encoding='utf8'))
    simsun = next(face for font in saved['fonts'] for face in font['faces'] if 'SimSun' in face['family_names'])
    assert metadata['text_runs'][0]['font_tables'] == simsun['tables']


def test_svg_css_external_reference_rejected_before_renderer():
    from exiaor_eda_mcp.native_svg_render import svg_text_segments
    with pytest.raises(ValueError, match='resource'):
        svg_text_segments(svg(shapes='<style>*{fill:url(file:///C:/outside.png)}</style>'))


def test_css_font_cascade_matches_actual_qt_pixels_and_recorded_face(tmp_path, fonts):
    saved = profile(fonts)
    # A stylesheet declaration overrides a presentation attribute at every node,
    # including tspan; an inline style then overrides that normal stylesheet.
    css = ('<style>*{font-family:SimSun}</style>'
           '<text x="20" y="-50" font-family="Arial" font-size="20"><tspan font-family="Arial">WWWW</tspan></text>')
    explicit = '<text x="20" y="-50" font-family="SimSun" font-size="20">WWWW</text>'
    first, _ = contract(tmp_path / 'css', svg(shapes=css), saved)
    second, _ = contract(tmp_path / 'explicit', svg(shapes=explicit), saved)
    for path in (first, second):
        result = run_worker(path)
        assert result.returncode == 0, result.stderr
    assert (first.parent / 'rendered.png').read_bytes() == (second.parent / 'rendered.png').read_bytes()
    metadata = json.loads((first.parent / 'render-result.json').read_text(encoding='utf8'))
    assert {run['family'].casefold() for run in metadata['text_runs']} == {'simsun'}
    assert {run['requested_family'] for run in metadata['text_runs']} == {'SimSun'}


@pytest.mark.parametrize('content', [
    '<style>*{font-family:UnknownUnpinnedFont}</style><text font-family="Arial">WWWW</text>',
    '<text style="font:italic 20px Arial" font-family="Arial">WWWW</text>',
    '<text style="font-stretch:condensed" font-family="Arial">WWWW</text>',
    '<text style="font-variant:small-caps" font-family="Arial">WWWW</text>',
    '<text font-family="Arial" textLength="20" lengthAdjust="spacingAndGlyphs">WWWW</text>',
    '<g font-family="Arial"><defs><text id="label" font-size="20">WWWW</text></defs><use href="#label" font-family="SimSun"/></g>',
])
def test_unverified_css_font_selection_is_rejected_before_success(tmp_path, fonts, content):
    path, _ = contract(tmp_path, svg(shapes=content), profile(fonts))
    result = run_worker(path)
    assert result.returncode != 0
    assert not (tmp_path / 'render-result.json').exists()
    assert not (tmp_path / 'rendered.png').exists()


def test_worker_renders_native_embedded_svg_logo(tmp_path, fonts):
    logo = base64.b64encode(svg(shapes='<rect x="0" y="0" width="20" height="20" fill="#0000ff"/>',
                               root='viewBox="0 0 20 20" width="20" height="20"')).decode()
    content = f'<image x="10" y="-60" width="20" height="20" href="data:image/svg+xml;base64,{logo}"/>'
    path, _ = contract(tmp_path, svg(shapes=content), profile(fonts))
    result = run_worker(path)
    assert result.returncode == 0, result.stderr
    with Image.open(tmp_path / 'rendered.png') as image:
        assert image.getpixel((90, 100))[:3] == (0, 0, 255)


def test_nested_svg_cannot_introduce_external_resource():
    from exiaor_eda_mcp.native_svg_render import svg_text_segments
    logo = base64.b64encode(svg(shapes='<image href="file:///C:/outside.png"/>')).decode()
    with pytest.raises(ValueError, match='resource'):
        svg_text_segments(svg(shapes=f'<image href="data:image/svg+xml;base64,{logo}"/>'))


def test_worker_renders_rotation_and_actual_bold_face(tmp_path, fonts):
    from exiaor_eda_mcp.native_svg_fonts import create_font_profile
    saved = create_font_profile([*fonts, fonts[0].with_name('arialbd.ttf')],
                                aliases={'宋体': 'SimSun'}, fallbacks={'Arial': ['SimSun']})
    content = ('<rect x="60" y="-50" width="20" height="5" fill="#ff0000" transform="rotate(90,50,-50)"/>'
               '<text x="50" y="-70" font-family="Arial" font-size="10" font-weight="bold" '
               'fill="#0000ff" transform="rotate(90,50,-50)">R1</text>')
    path, _ = contract(tmp_path, svg(shapes=content), saved)
    result = run_worker(path)
    assert result.returncode == 0, result.stderr
    with Image.open(tmp_path / 'rendered.png') as image:
        assert image.getpixel((145, 140))[:3] == (255, 0, 0)
        blue = sum(b > r + 30 and b > g + 30 for r, g, b, *_ in image.crop((180, 80, 220, 140)).get_flattened_data())
        assert blue > 10
    metadata = json.loads((tmp_path / 'render-result.json').read_text(encoding='utf8'))
    assert any(run['family'] == 'Arial' and run['weight'] == 700 for run in metadata['text_runs'])


def test_worker_rejects_font_bytes_changed_after_profile_freeze(tmp_path, fonts):
    copied = tmp_path / 'arial.ttf'
    copied.write_bytes(fonts[0].read_bytes())
    saved = profile([copied, fonts[1]])
    path, _ = contract(tmp_path / 'case', svg(), saved)
    copied.write_bytes(b'not the approved font')
    result = run_worker(path)
    assert result.returncode != 0
    assert 'font' in result.stderr.lower()
    assert not (path.parent / 'rendered.png').exists()


@pytest.mark.parametrize('content', [
    '<image href="file:///C:/outside.png" width="10" height="10"/>',
    '<image href="https://invalid.example/asset.png" width="10" height="10"/>',
    '<filter id="unproven"><feGaussianBlur stdDeviation="5"/></filter>',
    '<text x="10" y="-10" font-family="MadeUpFont">A</text>',
    '<text x="10" y="-10" font-family="Arial" font-weight="bold">A</text>',
])
def test_worker_rejects_unverified_resources_features_or_font_faces(tmp_path, fonts, content):
    path, _ = contract(tmp_path, svg(shapes=content), profile(fonts))
    result = run_worker(path)
    assert result.returncode != 0
    assert not (tmp_path / 'rendered.png').exists()
    assert not (tmp_path / 'render-result.json').exists()


def test_worker_runs_without_profile_token_config_or_network(tmp_path, fonts):
    path, _ = contract(tmp_path / 'case', svg(), profile(fonts))
    forbidden = tmp_path / 'must-not-create-profile'
    env = {**os.environ, 'EXIAOR_EDA_MCP_DATA_DIR': str(forbidden), 'EXIAOR_EDA_MCP_PORT': '1'}
    code = '''import os,sys
from pathlib import Path
forbidden=Path(os.environ['EXIAOR_EDA_MCP_DATA_DIR']).resolve()
def audit(event,args):
    if event in ('socket.connect','socket.bind'):
        raise RuntimeError('Rendering cannot connect to a service')
    if event=='open' and isinstance(args[0],str):
        p=Path(args[0]).resolve()
        if p==forbidden or forbidden in p.parents:
            raise RuntimeError('Rendering cannot read/write the normal profile')
sys.addaudithook(audit)
from exiaor_eda_mcp.cli import main
sys.argv=['exiaor-eda-mcp','render-svg','--render-contract',sys.argv[1]]
main()
'''
    result = subprocess.run([sys.executable, '-B', '-c', code, str(path)], capture_output=True,
                            text=True, encoding='utf8', timeout=20, env=env)
    assert result.returncode == 0, result.stderr
    assert not forbidden.exists()


def test_worker_stdout_is_bounded_reference_to_complete_metadata(tmp_path, fonts):
    labels = ''.join(f'<text x="10" y="{-10-i*2}" font-family="Arial" font-size="8">R{i}</text>'
                     for i in range(30))
    path, _ = contract(tmp_path, svg(shapes=labels), profile(fonts))
    result = run_worker(path)
    assert result.returncode == 0, result.stderr
    assert len(result.stdout.encode('utf8')) < 2048
    brief = json.loads(result.stdout)
    metadata = json.loads(Path(brief['metadata_path']).read_text(encoding='utf8'))
    assert len(metadata['text_runs']) == 30
    assert brief['image']['sha256'] == hashlib.sha256((tmp_path / 'rendered.png').read_bytes()).hexdigest()


def test_installed_profile_discovers_localized_faces_and_explicit_cjk_fallback():
    from exiaor_eda_mcp.native_svg_fonts import create_installed_font_profile
    raw = svg(shapes='<text font-family="Arial">R1验证</text><text font-family="宋体">测试</text>')
    saved = create_installed_font_profile(raw)
    families = {name for font in saved['fonts'] for face in font['faces'] for name in face['family_names']}
    assert {'Arial', 'SimSun', '宋体'} <= families
    assert saved['aliases']['宋体'] == 'SimSun'
    assert saved['fallbacks']['Arial'] == ['SimSun']


def test_installed_profile_does_not_substitute_unknown_requested_family():
    from exiaor_eda_mcp.native_svg_fonts import create_installed_font_profile
    with pytest.raises(ValueError, match='font|Font'):
        create_installed_font_profile(svg(shapes='<text font-family="DefinitelyMissingExiaorFont">R1</text>'))
