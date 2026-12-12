"""Index official public API signatures; no community source or descriptions."""
import json
from functools import lru_cache
from pathlib import Path
import re

DATA = Path(__file__).parent / 'data' / 'api.json'


def _declaration_end(text, start, terminator):
    """Find a top-level delimiter, preserving object/tuple/function types."""
    stack, quote, escaped = [], None, False
    for pos in range(start, len(text)):
        char = text[pos]
        if quote:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in "\"'`":
            quote = char
        elif not stack and char == terminator:
            return pos
        elif char in '({[':
            stack.append({'(': ')', '{': '}', '[': ']'}[char])
        elif char in ')}]':
            if not stack or stack.pop() != char:
                raise ValueError('Unbalanced official API declaration')
    raise ValueError('Unterminated official API declaration')


def generate(types_path: Path) -> int:
    package = json.loads(types_path.with_name('package.json').read_text(encoding='utf-8'))
    text = re.sub(r'/\*.*?\*/', '', types_path.read_text(encoding='utf-8'), flags=re.S)
    owners = dict(re.findall(r'\b([a-z]+_[A-Za-z0-9]+)\s*:\s*([A-Z][A-Za-z0-9_]+)\s*;', text))
    classes = {}
    for match in re.finditer(r'\bclass\s+([A-Za-z0-9_]+)[^{]*\{', text):
        start = match.end()
        pos = _declaration_end(text, start, '}')
        methods = []
        for method in re.finditer(r'public\s+(?:static\s+)?(\w+)(?:\s*<[^;]*?>)?\s*\(', text[start:pos]):
            begin = start + method.start()
            end = _declaration_end(text, begin, ';')
            if method[1] != 'constructor':
                signature = re.sub(r'\s+', ' ', text[begin:end].removeprefix('public ')).strip()
                methods.append({'method': method[1], 'signature': signature})
        classes[match[1]] = methods
    rows = [{'path': f'{owner}.{m["method"]}', 'owner': owner, **m}
            for owner, cls in owners.items() for m in classes.get(cls, [])]
    DATA.parent.mkdir(exist_ok=True)
    DATA.write_text(json.dumps({'source': '@jlceda/pro-api-types', 'version': package['version'], 'license': 'Apache-2.0',
                                'apis': rows}, ensure_ascii=False, indent=2), encoding='utf-8')
    return len(rows)


@lru_cache(maxsize=1)
def _load_index(path, mtime_ns, ctime_ns, size):
    """Cache derived search data, invalidated when the installed index changes."""
    rows = json.loads(path.read_text(encoding='utf-8'))['apis']
    return (tuple((row, (row['path'] + ' ' + row['signature']).casefold()) for row in rows),
            frozenset(row['path'] for row in rows))


def _index():
    try:
        stat = DATA.stat()
    except FileNotFoundError:
        return None
    return _load_index(DATA, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)


def search(query='', owner='', offset=0, limit=25):
    index = _index()
    if index is None:
        return {'total': 0, 'items': [], 'error': 'API index has not been generated'}
    words = query.casefold().split()
    rows = [row for row, text in index[0]
            if (not owner or row['owner'].startswith(owner)) and all(word in text for word in words)]
    limit = max(1, min(limit, 100))
    # Returned rows must not let callers mutate the shared installed index.
    return {'total': len(rows), 'offset': offset,
            'items': [dict(row) for row in rows[max(0, offset):max(0, offset)+limit]]}


def allowed(path: str) -> bool:
    index = _index()
    return index is not None and path in index[1]
