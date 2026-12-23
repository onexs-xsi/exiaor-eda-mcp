"""PCB measurement render. No camera movement, editing or native repaint."""
import asyncio
import base64
from hashlib import sha256
from io import BytesIO

from PIL import Image, ImageDraw

from .pcb_geometry import number
from .pcb_partial_geometry import rect
from .schematic_geometry_preview import _font
from .visual_workflows import image_region


def _draw(scene, region):
    parts = scene['devices']
    if not 1 <= len(parts) <= 1500 or sum(len(c['pad_geometry']) for c in parts) > 30000:
        raise ValueError('PCB preview exceeds the supported measurement range or lacks devices')
    outlines, fills = [], []
    for row in scene['records']:
        v = row.get('properties') or {}
        if row.get('type') == 'POLY' and v.get('layerId') == 11:
            outlines.append(rect(v['path']))
        if row.get('type') == 'FILL' and v.get('layerId') == 12 and len(v.get('path') or []) == 1:
            fills.append(rect(v['path'][0]))
    boxes = [(number(c['bbox']['minX']), number(c['bbox']['maxX']),
              number(c['bbox']['maxY']), number(c['bbox']['minY'])) for c in parts]
    if region:
        left, right, top, bottom = image_region(region)
    else:
        bounds = boxes+[(x, x+w, y, y-h) for x, y, w, h in outlines+fills]
        left, right = min(b[0] for b in bounds), max(b[1] for b in bounds)
        top, bottom = max(b[2] for b in bounds), min(b[3] for b in bounds)
    width, height = 2240, 1220
    if not (0.1 < right-left < 1e7 and 0.1 < top-bottom < 1e7):
        raise ValueError('Invalid PCB preview extents')
    scale = min((width-128)/(right-left), (height-216)/(top-bottom))
    ox, oy = width/2-(left+right)*scale/2, height/2+18+(top+bottom)*scale/2

    def pixel(x, y):
        return tuple(round(max(-20000, min(20000, v))) for v in (ox+scale*number(x), oy-scale*number(y)))

    canvas = Image.new('RGB', (width, height), '#f3f7fa')
    pen = ImageDraw.Draw(canvas)
    for x, y, w, h in outlines:
        pen.rectangle([pixel(x, y), pixel(x+w, y-h)], fill='#14364a', outline='#278c91', width=4)
    for x, y, w, h in fills:
        pen.rectangle([pixel(x, y), pixel(x+w, y-h)], fill='#647888', outline='#384959', width=2)
    labels = []
    for part, (x, u, y, v) in zip(parts, boxes, strict=True):
        x1, y1 = pixel(x, y)
        x2, y2 = pixel(u, v)
        if x2 <= x1 or y2 <= y1:
            continue
        pen.rectangle((x1, y1, x2, y2), fill='#24566c', outline='#7bd8d3', width=2)
        for pad in part['pad_geometry']:
            i, j = pixel(pad['X'], pad['Y'])
            radius = 2 if x2-x1 < 72 else 4
            pen.ellipse((i-radius, j-radius, i+radius, j+radius), fill='#ffbf53')
        ref = str(part['Designator'])[:32]
        size = min(23, int((x2-x1-3)*1.5/max(1, len(ref))), y2-y1-3)
        if size >= 10:
            labels.append(((x1+x2)//2, (y1+y2)//2, ref, size))
    for x, y, ref, size in labels:
        pen.text((x, y), ref, font=_font(size), anchor='mm', fill='white', stroke_width=1, stroke_fill='#14364a')
    pen.rectangle((0, 0, width, 84), fill='#f3f7fa')
    pen.rectangle((0, height-58, width, height), fill='#f3f7fa')
    chinese = 'msyh' in str(getattr(_font(34), 'path', '')).lower()
    title = 'PCB   /   器件实测布局' if chinese else 'PCB   /   Measured placement'
    pad_count = sum(len(c['pad_geometry']) for c in parts)
    counts = (f"{len(parts)} 个器件    /    {pad_count} 个焊盘" if chinese
              else f"{len(parts)} components    /    {pad_count} pads")
    pen.text((64, 20), title, fill='#16394d', font=_font(34))
    pen.text((width-64, 46), counts,
             font=_font(23), anchor='rm', fill='#286878')
    legend = ('青框表示器件包围盒，黄点表示焊盘中心。独立预览不显示走线和丝印。' if chinese else
              'Footprint bounds and pad centers only. No tracks, silkscreen or native viewport.')
    pen.text((64, height-44), legend,
             fill='#335c70', font=_font(20))
    pen.text((width-64, height-44), 'Source   '+scene['fingerprint'][:16], font=_font(20),
             anchor='ra', fill='#335c70')
    stream = BytesIO()
    canvas.save(stream, 'PNG')
    return stream.getvalue()


async def preview(w, p, scene=None):
    if scene is None:
        info = await w.pcb_scene({**p, 'kind': 'pcb', 'include_pads': True})
        scene = w.store.get(info['snapshot_id'])
    raw = await asyncio.to_thread(_draw, scene, p.get('region'))
    current = await w.pcb_capture(p)
    if current['document'] != scene['document'] or current['fingerprint'] != scene['fingerprint']:
        raise ValueError('PCB or active tab changed during preview')
    result = dict(kind='file', capture_method='geometry', native_viewport=False, state='needs_review',
                  scope='Measured PCB bounds and pad centers. No routing, silk, DRC or native frame verification.',
                  mime='image/png', base64=base64.b64encode(raw).decode('ascii'), size=len(raw),
                  document=scene['document'], fingerprint=scene['fingerprint'], sha256=sha256(raw).hexdigest(),
                  requested_region=p.get('region'))
    key = w.store.save('pcb-geometry-image', result)
    path = w.service.settings.directory/'visual'/(key+'.png')
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(raw)
    return dict(result, artifact_id=key, path=str(path))
