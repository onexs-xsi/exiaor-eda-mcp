import base64
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace

from PIL import Image, ImageDraw
import pytest

from exiaor_eda_mcp.pcb_saved_view import frame_key, inspect_frame, verify_export, _saved
from exiaor_eda_mcp.visual_workflows import VisualWorkflows


def component(uid, x, y, n):
    return dict(Designator=uid, PrimitiveId=uid, bbox=dict(minX=x-10, minY=y-10, maxX=x+30*n, maxY=y+10),
                pad_geometry=[dict(PrimitiveId=uid+str(i), X=x+i*30, Y=y, Layer=1, Pad=['RECT', 14, 14, 0])
                              for i in range(n)])


def fixture():
    doc = dict(id='board', project_id='p', type=3, tab_id='board@p')
    fixed = [component('A', 40, 40, 5), component('B', 40, 80, 5)]
    previous = [component('C', 40, 120, 2), component('D', 40, 160, 2)]
    moved = [component('C', 40, 200, 6), component('D', 40, 240, 6)]
    scene = dict(devices=fixed+moved, fingerprint='new', document=doc, records=[])
    old = dict(devices=fixed+previous, fingerprint='old', document=doc)
    return old, scene


def frame(parts, red=(255, 0, 0)):
    _, scene = fixture()
    surface = Image.new('RGB', (320, 320), 'black')
    pen = ImageDraw.Draw(surface)
    for c in parts:
        for a in c['pad_geometry']:
            x, y = a['X'], 320-a['Y']
            pen.rectangle((x-5, y-5, x+5, y+5), fill=red)
    stream = BytesIO()
    surface.save(stream, 'PNG')
    return dict(document=scene['document'], fingerprint='new', mime='image/png', kind='file',
                base64=base64.b64encode(stream.getvalue()).decode('ascii'),
                positioning=dict(state='bounds_cover_request', bounds_mil=dict(left=0, right=320, top=320, bottom=0)))


def test_stale_bitmap_requires_calibration_at_fixed_and_previously_occupied_sites():
    old, scene = fixture()
    moved = {'C', 'D'}
    evidence = inspect_frame(frame(old['devices']), old, scene, moved)
    assert evidence['state'] == 'suspected_stale' and evidence['current']['empty'] == 12
    assert evidence['fixed']['hits'] == 10 and evidence['previous']['hits'] == 4
    for f in [frame(scene['devices']), frame(old['devices'][:2]), frame(old['devices'][2:]),
              frame(old['devices'], (0, 255, 0)), dict(frame(old['devices']), positioning=None)]:
        result = inspect_frame(f, old, scene, moved)
        assert result['state'] == 'inconclusive' and not result['frame_verified']
    for invalid in [dict(frame([]), fingerprint='wrong'), dict(frame([]), document={})]:
        with pytest.raises(ValueError):
            inspect_frame(invalid, old, scene, moved)


@pytest.mark.parametrize('kind', ['COMPONENT', 'PAD_NET', 'ATTR', 'POLY', 'FILL', 'LAYER', 'new'])
def test_project_export_must_match_the_board(kind):
    rows = {('COMPONENT', 'C'): dict(x=1, y=2), ('PAD_NET', 'n'): dict(padNet='A'),
            ('POLY', 'o'): dict(layerId=11), ('FILL', 'f'): dict(layerId=12),
            ('ATTR', 'a'): dict(value='C'), ('LAYER', 'l'): dict(layerType='OUTLINE', layerId=11)}
    scene = dict(devices=[component('C', 0, 0, 1)],
                 records=[dict(type=t, id=k, properties=v) for (t, k), v in rows.items()])
    export = deepcopy(rows)
    export['META', 'project'] = {}
    assert verify_export(scene, export)['record_counts']['COMPONENT'] == 1
    if kind == 'new':
        export['LINE', 'other'] = {}
    else:
        key = next(k for k in rows if k[0] == kind)
        del export[key]
    with pytest.raises(ValueError):
        verify_export(scene, export)


class Host(VisualWorkflows):
    def __init__(self, folder):
        self.old, self.scene = fixture()
        self.store = self
        self.service = SimpleNamespace(settings=SimpleNamespace(directory=folder))
        self.frames = {}
        self.read = []
        self.changed = False

    def save(self, kind, value):
        self.frames[kind] = value
        return kind

    def get(self, key):
        return self.scene

    def operation_receipt(self, key):
        return self.frames.get(key)

    async def pcb_scene(self, p):
        assert p['include_pads']
        return dict(snapshot_id='s')

    async def pcb_capture(self, p):
        return dict(self.scene, fingerprint='unexpected') if self.changed else self.scene

    async def capture(self, p):
        return self.scene

    async def api(self, p, path, args=None):
        assert path == 'dmt_EditorControl.getCurrentRenderedAreaImage'
        self.read.append(path)
        return frame(self.old['devices'])


@pytest.mark.asyncio
async def test_explicit_geometry_has_no_camera_calls_and_refuses_drift(tmp_path):
    w = Host(tmp_path)
    p = dict(kind='pcb', capture_mode='geometry', region=dict(left=-30, right=350, top=350, bottom=0))
    result = await w.visual_image(p, standalone=True)
    assert result['capture_method'] == 'geometry' and not result['native_viewport'] and not w.read
    assert base64.b64decode(result['base64']).startswith(b'\x89PNG')
    w.changed = True
    with pytest.raises(ValueError, match='changed'):
        await w.visual_image(p, standalone=True)


@pytest.mark.asyncio
async def test_only_exact_board_and_frame_match_warns(tmp_path):
    w = Host(tmp_path)
    result = await w.visual_image(dict(kind='pcb'), standalone=True)
    assert not result['frame_verified'] and result['state'] == 'needs_review'
    w.frames[frame_key(w.scene['document'], 'new', result['sha256'])] = {'review_id': 'R'}
    again = await w.visual_image(dict(kind='pcb'), standalone=True)
    assert again['render_state'] == 'suspected_stale'
    w.scene['fingerprint'] = 'different'
    assert (await w.visual_image(dict(kind='pcb'), standalone=True))['render_state'] != 'suspected_stale'


def test_mismatched_owner_cannot_request_a_saved_layout():
    svc = SimpleNamespace(coordinator=SimpleNamespace(current=lambda: dict(client={'id': 'other'})))
    w = SimpleNamespace(service=svc, store=SimpleNamespace(job=lambda _: dict(id='job', operation='pcb.placement_apply',
        state='finished', owner=dict(id='owner'), result=dict(state='completed', stage='save_only', changed_ids=[]))))
    with pytest.raises(ValueError, match='original caller'):
        _saved(w, dict(save_job_id='job'))
