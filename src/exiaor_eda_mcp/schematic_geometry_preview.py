"""Bounded read-only schematic geometry preview. Never native viewport evidence."""
import asyncio
import base64
from collections import Counter
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import math
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .native_svg_render import projection
from .visual import valid_box


@lru_cache(maxsize=20)
def _font(size):
    if os.name == 'nt':
        path = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / 'msyh.ttc'
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default(size=size)


def _draw(items, region):
    bounds = [o[1] for o in items]
    if not bounds or any(type(v) not in (float, int) or not math.isfinite(v) or abs(v) > 1e8
                         for box in bounds for v in box):
        raise ValueError('No usable schematic geometry or coordinates out of range')
    if region is None:
        region = dict(left=min(min(x, u) for x,y,u,v in bounds)-20,
                      right=max(max(x, u) for x,y,u,v in bounds)+20,
                      bottom=min(min(y, v) for x,y,u,v in bounds)-20,
                      top=max(max(y, v) for x,y,u,v in bounds)+20)
    width, height = 1600, 1040
    view = projection(region, width, height)
    scale, _, _, _, ox, oy = view['world_to_pixel']
    if scale > 500:
        raise ValueError('Requested preview area is too small')
    def pixel(x, y):
        return tuple(round(max(-1e6, min(1e6, v))) for v in (ox+scale*x, oy-scale*y))
    surface = Image.new('RGB', (width, height), 'white')
    draw = ImageDraw.Draw(surface)
    colors = {'wire':'#16805c', 'pin':'#64748b', 'part':'#94550d', 'netport':'#0369a1',
              'netflag':'#0369a1', 'graphic':'#94a3b8', 'graphic_line':'#94a3b8', 'label':'#312e81'}
    rendered = Counter()
    for kind, (x,y,u,v), label, angle in items:
        if (max(x,u) < region['left'] or min(x,u) > region['right']
                or max(y,v) < region['bottom'] or min(y,v) > region['top']):
            continue
        a,b = pixel(x,y)
        c,d = pixel(u,v)
        color = colors[kind]
        rendered[kind] += 1
        if kind in ('pin','wire','graphic_line'):
            draw.line((a,b,c,d), fill=color, width=2)
            if kind == 'pin' or (a,b) == (c,d):
                draw.ellipse((a-2,b-2,a+2,b+2), fill=color)
            continue
        left, top, right, bottom = min(a,c), min(b,d), max(a,c), max(b,d)
        if kind != 'label':
            draw.rectangle((left,top,right,bottom), outline=color, width=2)
        if not label:
            continue
        vertical = angle % 180 == 90
        available = (bottom-top, right-left) if vertical else (right-left, bottom-top)
        size = max(8, min(22, available[1]))
        font = _font(size)
        text = label[:100].replace('\n',' ')
        box = font.getbbox(text)
        tile = Image.new('RGBA', (max(1,box[2]-box[0]), max(1,box[3]-box[1])))
        ImageDraw.Draw(tile).text((-box[0],-box[1]), text, fill=color, font=font)
        if vertical:
            tile = tile.transpose(Image.Transpose.ROTATE_90 if angle % 360 == 90 else Image.Transpose.ROTATE_270)
        tile.thumbnail((max(1,right-left), max(1,bottom-top)), Image.Resampling.LANCZOS)
        surface.paste(tile, ((left+right-tile.width)//2,(top+bottom-tile.height)//2), tile)
    if not rendered:
        raise ValueError('No measured objects in the requested schematic region')
    x,y,w,h = view['clip_rect']
    result = Image.new('RGB', (width,height+40), '#e2e8f0')
    clip = (round(x),round(y),round(x+w),round(y+h))
    if clip[0] >= clip[2] or clip[1] >= clip[3]:
        raise ValueError('Requested region cannot be represented at preview resolution')
    result.paste(surface.crop(clip), clip[:2])
    banner = ImageDraw.Draw(result)
    banner.rectangle((0,height,width,height+40), fill='#102a43')
    banner.text((16,height+6), 'GEOMETRY PREVIEW    /    Symbol bounds, pins and wires    /    Native viewport unavailable or skipped',
                fill='white', font=_font(18))
    data = BytesIO()
    result.save(data, format='PNG')
    return data.getvalue(), view, dict(rendered)


async def preview(w, target, page, unchanged, invalid):
    if page['document'].get('type') != 1:
        raise ValueError('Geometry preview requires the exact schematic tab')
    parts = await w.api(target, 'sch_PrimitiveComponent.getAll')
    native = {p['PrimitiveId']:p for p in parts}
    if (len(native) != len(parts) or set(native) != {r['id'] for r in page['component']}
            or len(native) > 500 or len(page['records']) > 30000):
        raise ValueError('Incomplete or oversized component inventory for preview')
    objects, labels, skipped = [], [], Counter()
    ids = [key for key,c in native.items() if c['ComponentType'] != 'sheet']
    for row in page['records']:
        kind, a = row['type'], row['properties']
        if kind == 'LINE':
            objects.append(('wire' if a.get('lineGroup') else 'graphic_line',
                            (a['startX'],-a['startY'],a['endX'],-a['endY']), '', 0))
        elif kind == 'RECT':
            objects.append(('graphic',(a['dotX1'],-a['dotY1'],a['dotX2'],-a['dotY2']), '', 0))
        elif kind == 'TEXT' or kind == 'ATTR' and (a.get('keyVisible') or a.get('valueVisible')):
            owner = native.get(a.get('parentId'), {})
            if owner.get('ComponentType') == 'sheet':
                continue
            value = a.get('text') if kind == 'TEXT' else a.get('value') if a.get('valueVisible') else ''
            if kind == 'ATTR' and isinstance(value, str) and value.startswith('={') and value.endswith('}'):
                value = (owner.get('OtherProperty') or {}).get(value[2:-1])
            text = (str(a.get('key'))+' ' if a.get('keyVisible') else '') + str(value or '')
            if text.strip():
                labels.append((row['id'], text, a.get('rotation') or 0))
            elif kind == 'ATTR':
                skipped['unresolved_attribute'] += 1
        elif kind not in {'ATTR', 'WIRE', 'COMPONENT', 'CANVAS', 'DOCHEAD'}:
            skipped[kind] += 1
    boxes = ids + [k for k,_,_ in labels]
    if len(boxes) > 1500 or len(objects) > 10000:
        raise ValueError('Schematic exceeds geometry preview budget')
    calls = [('sch_Primitive.getPrimitivesBBox', [[k]]) for k in boxes]
    calls.extend(('sch_PrimitiveComponent.getAllPinsByPrimitiveId', [k]) for k in ids)
    values = await w.api_reads(target, calls)
    if len(values) != len(calls):
        raise ValueError('Incomplete geometry preview measurements')
    measured = dict(zip(boxes, values[:len(boxes)], strict=True))
    def bounds(k):
        box = measured[k]
        if not valid_box(box):
            raise ValueError('Missing native bounds for geometry preview')
        return tuple(box[field] for field in ('minX','minY','maxX','maxY'))
    for k, pins in zip(ids, values[len(boxes):], strict=True):
        c = native[k]
        kind = c['ComponentType']
        rect = bounds(k)
        label = c.get('Net') if kind in ('netflag','netport') else c.get('Designator')
        objects.append((kind if kind in ('netflag','netport') else 'part',rect,str(label or ''),0))
        for pin in pins:
            x, y, length = pin['X'], pin['Y'], pin['PinLength']
            angle = math.radians(pin['Rotation'])
            dx, dy = length*math.cos(angle), -length*math.sin(angle)
            def distance(pt):
                a,b = pt
                return max(0,rect[0]-a,a-rect[2]) + max(0,rect[1]-b,b-rect[3])
            u,v = min([(x+dx,y+dy),(x-dx,y-dy)],key=distance)
            objects.append(('pin',(x,y,u,v),'',0))
    if len(objects) > 20000:
        raise ValueError('Schematic exceeds geometry preview object limit')
    objects.extend(('label',bounds(k),text,angle) for k,text,angle in labels)
    await unchanged()
    raw, view, counts = await asyncio.to_thread(_draw, objects, target.get('region'))
    await unchanged()
    result = dict(state='needs_review', capture_method='measured_geometry', viewport_verified=False,
                  scope='原理图几何预览，仅表示包围框、引脚、连线和部分文字。原生画面及视觉验收未确认。',
                  reason='transparent_viewport' if invalid else 'requested_geometry',
                  fingerprint=page['fingerprint'], requested_region=target.get('region'),
                  drawing_projection=view, legend_height=40, drawn=counts, omitted=dict(skipped),
                  render_attempts=len(invalid), invalid_image_attempts=invalid,
                  mime='image/png', kind='file', sha256=sha256(raw).hexdigest(),
                  base64=base64.b64encode(raw).decode('ascii'))
    key = w.store.save('schematic-geometry-preview', dict(document=page['document'], **result))
    folder = w.service.settings.directory / 'visual'
    folder.mkdir(exist_ok=True)
    path = folder / (key+'.png')
    path.write_bytes(raw)
    return dict(artifact_id=key, path=str(path), **result)
