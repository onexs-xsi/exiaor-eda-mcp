"""Read a single user-selected switch mesh. No material, texture or external references."""
from dataclasses import dataclass, field
from hashlib import sha256
from math import isfinite
from pathlib import Path
import struct

from shapely.geometry import MultiPoint

MAX_BYTES = 16 * 1024 * 1024
MAX_VERTICES = 300000


def _obj(data):
    vertices, faces = [], []
    for line in data.splitlines():
        fields = line.partition(b'#')[0].split()
        if not fields:
            continue
        if fields[0] == b'v':
            if len(fields) != 4 or len(vertices) >= MAX_VERTICES:
                raise ValueError('仅支持三坐标顶点，最多 30 万点')
            vertices.append(tuple(map(float, fields[1:])))
        elif fields[0] == b'f':
            if len(fields) < 4 or len(fields) > 512 or len(faces) >= MAX_VERTICES:
                raise ValueError('OBJ 面无效或数量过多')
            ids = []
            for ref in fields[1:]:
                i = int(ref.split(b'/')[0])
                idx = i-1 if i > 0 else len(vertices)+i
                if not 0 <= idx < len(vertices):
                    raise ValueError('OBJ 面引用了未知顶点')
                ids.append(idx)
            faces.append(tuple(ids))
    if sum(len(f)-2 for f in faces) > MAX_VERTICES:
        raise ValueError('三角面数量过多')
    return [(vertices[f[0]], vertices[f[i]], vertices[f[i+1]]) for f in faces for i in range(1, len(f)-1)]


def _stl(data):
    if len(data) >= 84:
        count, = struct.unpack_from('<I', data, 80)
        if 84 + count * 50 == len(data):
            if count * 3 > MAX_VERTICES:
                raise ValueError('STL 三角形超过 10 万个')
            return [tuple(struct.unpack_from('<fff', data, 96+i*50+v*12) for v in range(3))
                    for i in range(count)]
    vertices = []
    for line in data.splitlines():
        parts = line.split()
        if parts and parts[0] == b'vertex':
            if len(parts) != 4 or len(vertices) >= MAX_VERTICES:
                raise ValueError('STL 顶点无效或过多')
            vertices.append(tuple(map(float, parts[1:])))
    if len(vertices) % 3:
        raise ValueError('STL 三角形不完整')
    return list(zip(*[iter(vertices)] * 3, strict=True))


@dataclass(frozen=True)
class SwitchMesh:
    name: str
    digest: str
    hull: tuple
    z: tuple
    triangles: list = field(repr=False, compare=False)

    @classmethod
    def load(cls, path):
        path = Path(path)
        with path.open('rb') as stream:
            data = stream.read(MAX_BYTES+1)
        return cls.parse(path.name, data)

    @classmethod
    def parse(cls, name, data):
        path = Path(name)
        if len(data) > MAX_BYTES or path.suffix.lower() not in ('.obj', '.stl'):
            raise ValueError('请选择不超过 16 MiB 的单个器件 OBJ / STL 模型')
        try:
            triangles = (_obj if path.suffix.lower() == '.obj' else _stl)(data)
            vertices = {v for t in triangles for v in t}
        except (ValueError, OverflowError) as exc:
            raise ValueError('模型顶点或面数据无效，请核对文件格式') from exc
        if len(vertices) < 4 or not all(isfinite(v) and abs(v) <= 1000 for pt in vertices for v in pt):
            raise ValueError('无有效的毫米级三维几何，请确认模型单位和原点')
        hull = MultiPoint([(x, y) for x, y, _ in vertices]).convex_hull
        z = min(p[2] for p in vertices), max(p[2] for p in vertices)
        if hull.area <= 0 or z[1] <= z[0] or len(hull.exterior.coords) > 4097:
            raise ValueError('模型缺少有效高度或投影过于复杂')
        return cls(path.name, sha256(data).hexdigest(), tuple(hull.exterior.coords[:-1]), z, triangles)

    def evidence(self):
        return dict(digest=self.digest, hull=self.hull, z=self.z)
