"""Read a local EasyEDA Pro folder project without starting the editor.

The layout follows https://github.com/easyeda/easyeda-eprj3-format. V3
record meanings come from the client's `doc format` descriptions. This is a
structural inventory, not an ERC, a netlist generator or a project writer.
"""
from collections import defaultdict
from copy import deepcopy
import hashlib
import io
import math
import os
from pathlib import Path
import stat

from .library_export import _json


_INDEX_BYTES = 4 * 1024 * 1024
_SHEET_BYTES = 32 * 1024 * 1024
_TOTAL_BYTES = 128 * 1024 * 1024
_MAX_ENTRIES = 8192
_MAX_PAGES = 512
_MAX_PINS = 100_000
_MAX_OBJECTS = 100_000
_COUNTS = ('components', 'wires', 'segments', 'net_labels', 'pins')


def _stat(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError('工程路径不能含符号链接或目录联接')
    if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
        raise ValueError('工程文件不能使用硬链接')
    return info


def _check_path(path):
    for directory in reversed(path.parents):
        if not stat.S_ISDIR(_stat(directory).st_mode):
            raise ValueError('工程目录无效')
    return _stat(path)


def _entries(directory):
    with os.scandir(directory) as entries:
        for count, entry in enumerate(entries, 1):
            if count > _MAX_ENTRIES:
                raise ValueError('工程目录条目数超过上限')
            yield Path(entry.path)


def _local_path(path):
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise ValueError('请指定本地工程路径')
    candidate = Path(path)
    if (str(path).replace('\\', '/').startswith('//') or '\x00' in str(path) or '..' in candidate.parts
            or (candidate.drive and not candidate.is_absolute())
            or (os.name == 'nt' and os.path.isreserved(candidate))):
        raise ValueError('请使用本地路径，避免上级目录、网络共享或特殊文件名')
    return candidate.absolute()


def resolve_project_file(path: str | Path) -> Path:
    """Accept an explicit .eprj3 file or a directory with exactly one index."""
    try:
        candidate = _local_path(path)
        info = _check_path(candidate)
        if stat.S_ISDIR(info.st_mode):
            indexes = [p for p in _entries(candidate) if p.suffix.lower() == '.eprj3']
            if len(indexes) != 1:
                raise ValueError('所选目录必须恰好包含一个 .eprj3 文件')
            candidate = indexes[0]
            info = _stat(candidate)
        if not stat.S_ISREG(info.st_mode) or candidate.suffix.lower() != '.eprj3':
            raise ValueError('请选择常规 .eprj3 文件')
        return candidate
    except OSError as exc:
        raise ValueError('无法访问本地 .eprj3 工程') from exc


def _sheet_files(root):
    # Never construct paths from project-supplied titles, IDs or filenames.
    folder = root / 'sch'
    try:
        info = _stat(folder)
    except FileNotFoundError:
        return []
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('工程中的 sch 必须是目录')
    files = []
    count = 0
    for group in _entries(folder):
        if not stat.S_ISDIR(_stat(group).st_mode):
            if group.suffix.lower() == '.esch2':
                raise ValueError('图页需放在 sch/<原理图名称>/<图页名称>.esch2')
            continue
        for entry in _entries(group):
            count += 1
            if count > _MAX_ENTRIES:
                raise ValueError('原理图目录条目数超过上限')
            if entry.suffix.lower() == '.esch2':
                if not stat.S_ISREG(_stat(entry).st_mode):
                    raise ValueError('请选择常规 .esch2 文件')
                files.append(entry)
                if len(files) > _MAX_PAGES:
                    raise ValueError('原理图文件数超过上限')
    return sorted(files, key=lambda p: p.as_posix())


def _read(path, limit):
    before = _check_path(path)
    if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= limit:
        raise ValueError('工程源文件为空、格式异常或超过读取上限')
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise ValueError('文件在读取前已变更，请保存后重试')
        data = stream.read(before.st_size + 1)
    after = _check_path(path)
    if (not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns
            or len(data) != before.st_size or len(data) != after.st_size):
        raise ValueError('文件在读取期间已变更，请保存后重试')
    return data


def read_sheet(path: str | Path) -> bytes:
    """Snapshot one .esch2 file under the same local file rules as inspection."""
    try:
        sheet = _local_path(path)
        if sheet.suffix.lower() != '.esch2':
            raise ValueError('请选择本地 .esch2 文件')
        return _read(sheet, _SHEET_BYTES)
    except OSError as exc:
        raise ValueError('无法访问本地 .esch2 文件') from exc


def _text(value, required=False):
    if value is None and not required:
        return ''
    if (not isinstance(value, str) or len(value) > 1024 or '\x00' in value
            or (required and not value.strip())):
        raise ValueError('工程字段缺失、过长或文本格式有误')
    value.encode('utf-8')  # Reject isolated JSON surrogates before report generation.
    return value


def _mapping(value):
    if not isinstance(value, dict):
        raise ValueError('此处需要工程 JSON 对象')
    return value


def _object(raw, location):
    try:
        return _mapping(_json(raw.decode('utf-8-sig')))
    except ValueError as exc:
        raise ValueError(f'{location} 的 UTF-8 文本或 JSON 对象无效') from exc


def _profile_rows(profile, key):
    rows = {}
    entries = _mapping(profile.get(key, {}))
    if len(entries) > _MAX_ENTRIES:
        raise ValueError(f'工程索引 {key} 条目数超过上限')
    for uid, item in entries.items():
        if _text(uid, True) != _mapping(item).get('uuid', uid):
            raise ValueError(f'工程索引 {key} 中的标识不一致')
        row = {'id': uid, 'name': _text(item.get('name') or item.get('title'), True)}
        if key in ('schematics', 'pcbs'):
            row['board'] = _text(item.get('board'))
        if key == 'sheets':
            row['schematic'] = _text(item.get('schematic_uuid'), True)
        rows[uid] = row
    return rows


def _documents(data):
    """Resolve records within a document before joining any references."""
    history = {}
    rows = None
    for number, line in enumerate(io.BytesIO(data), 1):
        if number > 200_000 or len(line) > 4 * 1024 * 1024:
            raise ValueError('V3 记录条数或单条大小超过上限')
        line = line.strip()
        if not line:
            continue
        outer, delimiter, inner = line.partition(b'||')
        if not delimiter:
            raise ValueError(f'第 {number} 行的 V3 记录分隔符无效')
        head = _object(outer, f'第 {number} 行')
        kind = _text(head.get('type'), True)
        body = inner.removesuffix(b'|').strip()
        value = None if body in (b'', b'""') else _object(body, f'第 {number} 行')
        ticket = head.get('ticket', 0)
        if type(ticket) is not int or ticket < 0:
            raise ValueError(f'第 {number} 行的 V3 记录序号无效')
        if kind in ('DOCHEAD', 'DOCTYPE'):
            value = _mapping(value)
            doc_type = _text(value.get('docType'), True)
            uid = _text(value.get('uuid'), True)
            client = _text(value.get('client'))
            rows = history.setdefault((doc_type, uid), {})
            if len(history) > 4096:
                raise ValueError('V3 文档数超过上限')
            continue
        if rows is None:
            raise ValueError('V3 记录前缺少文档头')
        if doc_type == 'FOOTPRINT':
            if kind not in ('META', 'PAD', 'DELETE_DOC'):
                continue
        elif doc_type not in ('SCH_PAGE', 'SYMBOL', 'DEVICE', 'SIMULATION'):
            continue
        if kind not in ('META', 'DELETE_DOC', 'COMPONENT', 'WIRE', 'BUS', 'LINE', 'BUS_ENTRY', 'PAD',
                        'ATTR', 'PIN', 'NETLABEL', 'PORT'):
            continue
        if kind == 'DELETE_DOC':
            if value is None or type(value.get('isDelete')) is not bool:
                raise ValueError('文档删除标记无效')
            key = (kind, '')
        else:
            key = (kind, _text(head.get('id'), True))
        # Highest logical clock wins. Smaller client ID breaks equal clocks.
        rank = (-ticket, client)
        previous = rows.get(key)
        if previous is None or rank < previous[0]:
            rows[key] = (rank, value)
        elif rank == previous[0] and previous[1] != value:
            raise ValueError(f'第 {number} 行存在无法消解的同序号 V3 记录冲突')

    documents = defaultdict(dict)
    for (kind, uid), rows in history.items():
        deletion = rows.get(('DELETE_DOC', ''))
        if deletion and deletion[1]['isDelete']:
            continue
        live = defaultdict(dict)
        for (record, identity), (_, value) in rows.items():
            if value is not None:
                live[record][identity] = value
        documents[kind][uid] = live
    return documents


def _attrs(rows, keys):
    result = defaultdict(dict)
    for attr in rows.get('ATTR', {}).values():
        key = _text(attr.get('key'), True)
        if key not in keys:
            continue
        owner = _text(attr.get('parentId'))
        value = _text(attr.get('value'))
        if key in result[owner] and result[owner][key] != value:
            if key == 'NET' and owner in rows.get('WIRE', {}) and '' in (value, result[owner][key]):
                # A second, empty display label does not rename the wire.
                value = value or result[owner][key]
            else:
                raise ValueError('同一对象的属性值冲突')
        result[owner][key] = value
    return result


def _meta(rows):
    return rows.get('META', {}).get('META', {})


def _pin_templates(symbols):
    templates = defaultdict(list)
    for uid, rows in symbols.items():
        attrs = _attrs(rows, {'Pin Number', 'Pin Name', 'Pin Type'})
        for identity, pin in rows['PIN'].items():
            part = _text(pin.get('partId'))
            values = attrs[identity]
            templates[uid, part].append({
                'id': identity, 'number': values.get('Pin Number', ''),
                'name': values.get('Pin Name', ''), 'type': values.get('Pin Type', ''),
            })
    return templates


def _page(data, relative, warnings, pin_limit, allow_empty=False):
    docs = _documents(data)
    if not docs['SCH_PAGE'] and len(docs['SIMULATION']) == 1:
        return None
    if len(docs['SCH_PAGE']) != 1:
        raise ValueError('应包含一张有效的原理图页（SCH_PAGE）')
    uid, rows = next(iter(docs['SCH_PAGE'].items()))
    meta = _meta(rows)
    attrs = _attrs(rows, {'Device', 'Symbol', 'Name', 'Designator', 'Value', 'NET', 'Net', 'Global Net Name'})
    templates = _pin_templates(docs['SYMBOL'])
    components, labels, wires = [], [], []
    pins = 0
    # Older folder exports, including the official sample, omit CANVAS on SCH_PAGE.
    if _text(meta.get('title')) != Path(relative).stem:
        warnings.append(f'{relative} 的图页标题缺失或不匹配')
    missing = 0
    for identity, obj in rows['COMPONENT'].items():
        values = attrs[identity]
        device = values.get('Device', '')
        definition = _meta(docs['DEVICE'].get(device, {}))
        defaults = _mapping(definition.get('attributes', {}))
        symbol = values.get('Symbol') or _text(defaults.get('Symbol'))
        library = _meta(docs['SYMBOL'].get(symbol, {}))
        kind = library.get('docType')
        if kind in (18, 19) or values.get('Global Net Name'):
            labels.append(values.get('Global Net Name') or values.get('Name'))
            continue
        if kind in (20, 21):  # Drawing frames and non-electrical artwork.
            continue
        part = _text(obj.get('partId'))
        pin_rows = templates.get((symbol, part), [])
        pins += len(pin_rows)
        if pins > pin_limit:
            raise ValueError('器件引脚总数超过上限')
        if kind is None or (device and not definition) or (kind == 2 and not pin_rows):
            missing += 1
        components.append({
            'id': identity, 'ref': values.get('Designator', ''), 'device': device,
            'symbol': symbol, 'name': values.get('Name') or _text(definition.get('title') or library.get('title')),
            'value': values.get('Value') or _text(defaults.get('Value')), 'pins': pin_rows,
        })
    if missing:
        warnings.append(f'{relative} 有 {missing} 个器件缺少可核实的器件定义、符号或引脚')

    segments = defaultdict(int)
    for line in rows['LINE'].values():
        owner = _text(line.get('lineGroup'), True)
        if owner in rows['BUS']:
            continue
        coordinates = [line.get(k) for k in ('startX', 'startY', 'endX', 'endY')]
        if owner not in rows['WIRE'] or not all(type(v) in (int, float) and math.isfinite(v) for v in coordinates):
            raise ValueError('导线线段坐标或归属无效')
        segments[owner] += 1
    for identity in rows['WIRE']:
        values = attrs[identity]
        net = values.get('NET') or values.get('Net', '')
        labels.append(net)
        wires.append({'id': identity, 'net': net, 'segments': segments[identity]})
    if any(not wire['segments'] for wire in wires):
        warnings.append(f'{relative} 存在没有线段的导线')
    for kind in ('NETLABEL', 'PORT'):
        for identity, obj in rows[kind].items():
            labels.append(_text(obj.get('name') or obj.get('value')) or attrs[identity].get('Name'))
    # Several independent floating labels may share the document root.
    for attr in rows['ATTR'].values():
        if attr.get('key') == '_NETLABEL_' and attr.get('parentId') in ('', '$$root'):
            labels.append(_text(attr.get('value')))
    names = sorted({name for name in labels if name and name.strip()})
    if not components and not wires and not names:
        # A newly created V4 page can be correctly indexed before the first
        # electrical object is placed. Keep the content warning for analysis.
        if not allow_empty or any(entries for kind, entries in rows.items() if kind != 'META'):
            warnings.append(f'{relative} 缺少可分析的器件、导线和网络标识')
    return {
        'id': uid, 'name': Path(relative).stem, 'file': relative,
        'sha256': hashlib.sha256(data).hexdigest(), 'schematic': _text(meta.get('schematic')),
        'counts': {'components': len(components), 'pins': pins, 'wires': len(wires),
                   'segments': sum(segments.values()), 'net_labels': len(names)},
        'components': components, 'wires': wires, 'net_labels': names,
    }


class PageCache:
    """One serial verification job. Keep only the last complete scan's parsed pages."""

    def __init__(self):
        self.pages = {}


def inspect_eprj3(path: str | Path, *, cache=None, allow_empty=False) -> dict:
    """Fingerprint the index and schematic sources. Return no absolute paths."""
    index = resolve_project_file(path)
    try:
        return _inspect(index, cache if isinstance(cache, PageCache) else None, allow_empty)
    except (OSError, UnicodeError, OverflowError, RecursionError) as exc:
        raise ValueError('无法解析工程，请检查 UTF-8 编码、内容及文件权限') from exc


def _inspect(index, cache=None, allow_empty=False):
    raw = _read(index, _INDEX_BYTES)
    metadata = _object(raw, '工程索引')
    if metadata.get('format') != 'folder':
        raise ValueError('请选择文件夹格式的 .eprj3 工程索引')
    profile = _mapping(metadata.get('profile'))
    boards = _profile_rows(profile, 'boards')
    schematics = _profile_rows(profile, 'schematics')
    sheets = _profile_rows(profile, 'sheets')
    pcbs = _profile_rows(profile, 'pcbs')
    warnings, pages, seen = [], [], set()
    if any(row['board'] and row['board'] not in boards for row in (*schematics.values(), *pcbs.values())):
        warnings.append('工程索引引用的板子不存在')
    digest = hashlib.sha256(index.name.encode() + b'\0' + hashlib.sha256(raw).digest())
    remaining = _TOTAL_BYTES - len(raw)
    scanned = {}
    counts = dict.fromkeys(_COUNTS, 0)
    for path in _sheet_files(index.parent):
        relative = path.relative_to(index.parent).as_posix()
        data = _read(path, min(remaining, _SHEET_BYTES))
        remaining -= len(data)
        content_hash = hashlib.sha256(data).digest()
        digest.update(relative.encode() + b'\0' + content_hash)
        # Always re-read the index, paths and bounded bytes. Only parsing is reusable.
        key = (path, content_hash, allow_empty)
        page = cache.pages.get(key) if cache is not None else None
        try:
            if page is None:
                page = _page(data, relative, warnings, _MAX_PINS - counts['pins'], allow_empty)
            elif counts['pins'] + page['counts']['pins'] > _MAX_PINS:
                raise ValueError('Project pin count exceeds the inspection limit')
        except ValueError as exc:
            raise ValueError(f'{relative} · {exc}') from exc
        if page is None:
            continue
        if cache is not None:
            scanned[key] = page
        uid = page['id']
        if uid in seen:
            raise ValueError('工程中存在重复的图页 UUID')
        seen.add(uid)
        entry = sheets.get(uid)
        group = schematics.get(page['schematic'])
        if (not entry or not group or entry['schematic'] != page['schematic']
                or group['name'] != path.parent.name or entry['name'] != page['name']):
            warnings.append(f'{relative} 的图页或原理图与工程索引不一致')
        pages.append(deepcopy(page) if cache is not None else page)
        for key in _COUNTS:
            counts[key] += page['counts'][key]
        if counts['components'] + counts['wires'] + counts['net_labels'] > _MAX_OBJECTS:
            raise ValueError('原理图对象数超过上限')
    if not pages:
        warnings.append('未找到可读取的原理图页')
    if missing := len(sheets.keys() - seen):
        warnings.append(f'工程索引中有 {missing} 张原理图页缺少对应文件')
    if cache is not None:
        cache.pages = {} if warnings else scanned
    counts.update(boards=len(boards), schematics=len(schematics), pcbs=len(pcbs), pages=len(pages))
    return {
        'state': 'incomplete' if warnings else 'complete', 'project': index.stem,
        'fingerprint': digest.hexdigest(), 'counts': counts, 'warnings': warnings,
        'boards': list(boards.values()), 'schematics': list(schematics.values()),
        'pcbs': list(pcbs.values()), 'pages': pages,
    }
