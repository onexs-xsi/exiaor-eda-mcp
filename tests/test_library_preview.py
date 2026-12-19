"""Exercise Qt offscreen font and SVG text rendering in its own process."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows offscreen font regression')
def test_offscreen_preview_renders_latin_cjk_and_subpixel_pad_labels(tmp_path):
    if not (Path(os.environ.get('SystemRoot', r'C:\Windows'))/'Fonts'/'msyh.ttc').is_file():
        pytest.skip('Microsoft YaHei system font is not installed')
    script = tmp_path/'render_preview.py'
    script.write_text(r'''
import json
from pathlib import Path
import sys
from PySide6.QtGui import QFont, QFontDatabase, QFontMetrics, QGuiApplication, QImage
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service

root=Path(sys.argv[1])
(root/'profile').mkdir()
service=Service(Settings(root/'profile',18799,'fixture-only'))
raw={
    'kind':'device','name':'exiaor-eda-mcp ABC 123 自建器件','source':'Isolated font fixture',
    'symbol':{'pins':[{'number':'1','name':'信号'},{'number':'2','name':'GND'}]},
    'footprint':{'pads':[
        {'number':'1','x':-1.27,'y':0,'width':2,'height':2,'drill':1},
        {'number':'2','x':1.27,'y':0,'width':2,'height':2,'drill':1}],
        'body':{'width':7,'height':4}},
}
try:
    plan=service.workflows.library_plan({'library_uuid':'personal','spec':raw})
    response=service.workflows.library_preview({'plan_id':plan['plan_id']})
    app=QGuiApplication.instance()
    family=app._exiaor_eda_mcp_library_preview_family
    metrics=QFontMetrics(QFont(family))
    glyphs={letter:metrics.inFont(letter) for letter in 'Aa12自建器件信号'}
    image=QImage(response['path'])
    assert not image.isNull() and image.width()==1100 and image.height()==560

    def dark_count(x0,y0,x1,y1):
        return sum(max(image.pixelColor(x,y).getRgb()[:3])<130
            for y in range(y0,y1) for x in range(x0,x1))

    # Pad centres are at ~755/885,300. The 2 mm rings stay outside these
    # boxes: only correctly rendered dark pin numbers can populate them.
    counts={
        'title':dark_count(25,15,420,45),
        'symbol_labels':dark_count(103,265,155,312),
        'pad_1':dark_count(743,280,768,320),
        'pad_2':dark_count(872,280,897,320),
    }
    families_before=QFontDatabase.families()
    repeated=service.workflows.library_preview({'plan_id':plan['plan_id']})
    assert repeated['path']==response['path']
    assert QFontDatabase.families()==families_before
    print(json.dumps({'family':family,'glyphs':glyphs,'counts':counts},ensure_ascii=True))
finally:
    service.store.db.close()
''', encoding='utf-8')
    result = subprocess.run(
        [sys.executable, str(script), str(tmp_path)],
        env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout+result.stderr
    evidence = json.loads(result.stdout)
    assert all(evidence['glyphs'].values()), evidence
    assert evidence['counts']['title'] > 500, evidence
    assert evidence['counts']['symbol_labels'] > 30, evidence
    assert evidence['counts']['pad_1'] > 10, evidence
    assert evidence['counts']['pad_2'] > 10, evidence
