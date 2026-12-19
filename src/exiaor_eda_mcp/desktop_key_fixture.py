"""Read a self-contained mechanical reference. It has no EDA source binding."""
import json
from pathlib import Path
import re

from shapely.geometry import Polygon
from shapely.affinity import translate

from .board_lab.ir import Contour, Feature, Geometry, Layer, Oval
from .board_lab.keyboard import KeyBoard, xy, fingerprint
from .desktop_key_mapping import SwitchMesh

TOP = ('copper:0',)


def _rect(x, y, width, height):
    a, b = width/2, height/2
    return Geometry((Contour((x-a, y-b), ((x+a, y-b), (x+a, y+b), (x-a, y+b)), True),), filled=True)


def _name(value):
    if not isinstance(value, str) or not re.fullmatch(r'[-A-Za-z0-9_.+]{1,96}', value):
        raise ValueError('样板位号或型号无效')
    return value


def match_sample(board, selected, sample, meshes, keys, tolerance=.025):
    """Compare board frame, holes and per-number lands before offering any moves."""
    if board.outline.hausdorff_distance(sample.outline) > tolerance:
        raise ValueError('样板与设计板框不符，不能直接套用绝对坐标')
    def holes(b):
        return [s for label, s in b.obstacles.values() if label == '安装孔']
    if len(holes(board)) != len(holes(sample)) or any(
            not any(h.hausdorff_distance(other) <= tolerance for other in holes(board)) for h in holes(sample)):
        raise ValueError('安装孔与样板不符')
    by_ref = {board.name(u):u for u in board.parts}
    if len(by_ref) != len(board.parts) or set(map(board.name, selected)) != set(keys):
        raise ValueError('请核对所选按键的位号与样板是否一一对应')
    matched, edits = {}, {}
    for ref, part in sample.parts.items():
        uid = by_ref.get(ref)
        if uid is None or uid not in board.switches:
            raise ValueError(f'{ref} 未找到完整封装')
        current = board.parts[uid]
        actual, target = board.pin_shapes[uid], sample.pin_shapes[ref]
        x, y = (a-b for a,b in zip(part.anchor_mm,current.anchor_mm))
        if (current.rotation_deg % 360 or set(actual) != set(target)
                or len(actual) != len(board.pads[uid]) or len(target) != len(sample.pads[ref])
                or any(translate(s,x,y).hausdorff_distance(target[n]) > tolerance for n,s in actual.items())):
            raise ValueError(f'{ref} 焊盘编号、位置、形状或角度不符')
        if max(abs(x),abs(y)) > .00001:
            if ref not in keys or uid in board.locked:
                raise ValueError(f'{ref} 固定参照位置不符')
            edits[uid] = part.anchor_mm
        matched[uid] = meshes[ref]
    return matched, edits


def read_fixture(path):
    with Path(path).open('rb') as stream:
        data = stream.read(16*1024*1024 + 1)
    if len(data) > 16*1024*1024:
        raise ValueError('样板大于 16 MiB')
    try:
        return build_fixture(json.loads(data))
    except (TypeError, AttributeError, KeyError, OverflowError, RecursionError, IndexError) as exc:
        raise ValueError('请选择包含板框、封装和内嵌 OBJ 的 .keypcb.json 样板') from exc


def build_fixture(doc):
    if (doc['schema'] != 'keypcb/1' or doc['units'] != 'mm' or not 1 <= len(doc['parts']) <= 250
            or len(doc['holes']) > 256 or not 3 <= len(doc['outline']) <= 2048):
        raise ValueError('无效的机械样板或单位')
    ring = tuple(xy(p) for p in doc['outline'])
    outline = Polygon(ring)
    if not outline.is_valid or outline.area <= 0:
        raise ValueError('板框需由不自交的多边形构成')
    rows = [Feature(':outline', 'outline', ('outline',), (Geometry((Contour(ring[0], ring[1:], True),)),))]
    for i, (x, y, diameter) in enumerate(doc['holes']):
        if type(diameter) not in (int, float) or not 0 < diameter <= 100:
            raise ValueError('孔径无效')
        shape = Geometry(oval=Oval(xy((x, y)), diameter, diameter))
        rows.append(Feature(f':hole{i}', 'npth', TOP, (shape,), hole=shape))
    cache, meshes, selection = {}, {}, []
    for part in doc['parts']:
        uid, code = _name(part['ref']), _name(part['model'])
        if uid in meshes or type(part['fixed']) is not bool:
            raise ValueError('位号重复或锁定状态无效')
        x, y = xy(part['at'])
        item = doc['models'][code]
        if code not in cache:
            cache[code] = SwitchMesh.parse(code+'.obj', item['obj'].encode('utf8'))
        mesh = meshes[uid] = cache[code]
        if not part['fixed']:
            selection.append(uid)
        pads = item['pads']
        if len(rows)+len(pads) > 5000 or not pads:
            raise ValueError('样板缺少焊盘或焊盘过多')
        a, b, c, d = Polygon(mesh.hull).bounds
        rows.append(Feature(uid, 'component', TOP, (_rect(x+(a+c)/2, y+(b+d)/2, c-a, d-b),),
                            ref=uid, label=_name(item['name']), locked=part['fixed'], anchor_mm=(x,y),
                            footprint_ref=_name(item['footprint']), device_ref=code))
        for i, (pin, dx, dy, w, h, kind) in enumerate(pads):
            xy((dx, dy), 1000)
            xy((w, h), 1000)
            if min(w, h) <= 0 or kind not in ('RECT', 'ELLIPSE'):
                raise ValueError('仅支持正尺寸的矩形或椭圆焊盘')
            at = x+dx, y+dy
            pad = _rect(*at, w, h) if kind == 'RECT' else Geometry(oval=Oval(at, w, h))
            rows.append(Feature(f'{uid}:{i}', 'pad', TOP, (pad,), owner_id=uid, number=_name(pin), anchor_mm=at))
    if not selection:
        raise ValueError('样板没有可调整的按键')
    board = KeyBoard(rows, [Layer(TOP[0], '顶层', 'copper', True, 0)])
    board.attach({u:m.evidence() for u,m in meshes.items()})
    board.saved_pins = set(doc.get('pinned', []))
    board.gap = doc.get('gap_mm', .5)
    if (not board.saved_pins <= set(selection) or type(board.gap) not in (int, float)
            or not 0 <= board.gap <= 20):
        raise ValueError('样板固定键位或间隙无效')
    return board, meshes, selection, fingerprint(doc)
