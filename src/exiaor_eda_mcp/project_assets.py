"""Bounded, local, whole-project snapshots. Never interpret asset bytes as commands or paths."""
import hashlib
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

from . import eprj3, project_edit
from .project_edit_session import CopyError
from .store import fingerprint

LIMIT = 256*1024*1024
SCHEMA = 'exiaor.project-delivery.v1'


def scan(index):
    root = index.parent
    if eprj3.resolve_project_file(root) != index:
        raise CopyError('Choose one dedicated project folder')
    files = {}
    seen = set()
    remaining = LIMIT

    def walk(folder, depth):
        nonlocal remaining
        if depth > 16:
            raise CopyError('Too many nested asset directories')
        for path in eprj3._entries(folder):
            name = path.name.casefold()
            key = path.relative_to(root).as_posix()
            if (key.casefold() in seen or len(seen) >= 8192 or '\\' in key or ':' in key
                    or name.startswith('.') or name in ('node_modules','__pycache__','desktop.ini')
                    or path.suffix.lower() in ('.key','.pem','.pfx','.p12')
                    or path != index and path.suffix.lower() == '.eprj3'):
                raise CopyError('Use a dedicated project without hidden, credential, duplicate or unrelated project files')
            seen.add(key.casefold())
            info = eprj3._check_path(path)
            if stat.S_ISDIR(info.st_mode):
                files[key+'/'] = b''
                walk(path, depth+1)
            elif stat.S_ISREG(info.st_mode) and info.st_size <= remaining:
                files[key] = eprj3._read(path, remaining) if info.st_size else b''
                remaining -= len(files[key])
            else:
                raise CopyError('Only ordinary files up to 256 MiB total can be delivered')
    walk(root, 0)
    return files


def manifest(files):
    return {key:hashlib.sha256(raw).hexdigest() for key,raw in sorted(files.items())}


def write(files, root):
    root.mkdir()
    for key, raw in files.items():
        # Accept only relative names from scan() and the layout builder.
        path = Path(key)
        if path.anchor or '..' in path.parts or '\\' in key or ':' in key:
            raise CopyError('Invalid project asset path')
        target = root/path
        if key.endswith('/'):
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as stream:
                stream.write(raw)


def metadata(index, files):
    data = eprj3._object(files[index.name], 'project')
    profile = data['profile']
    for kind, folder, ext in [('pcbs','pcb','.epcb2'), ('panels','panel','.epan2')]:
        for row in eprj3._mapping(profile.get(kind, {})).values():
            item = eprj3._mapping(row)
            name = eprj3._text(item.get('title') or item.get('name'), True)
            if '/' in name or '\\' in name or not files.get(f'{folder}/{name}{ext}'):
                raise CopyError('Missing referenced board or panel file')
    if not isinstance(data.get('config'), dict):
        raise CopyError('A folder project with explicit configuration is required')
    return data


def audit(package, expected=None, *, source=None):
    """Verify a portable handoff. No path in the receipt is opened."""
    from .tool_commands import INPUT_LIMIT, _read_json
    root = eprj3._local_path(package)
    eprj3._check_path(root)
    if {p.name for p in eprj3._entries(root)} != {'project', 'receipt.json'}:
        raise CopyError('Expected only project/ and receipt.json in the delivery directory')
    path = root/'receipt.json'
    raw = eprj3._read(path, INPUT_LIMIT)
    digest = hashlib.sha256(raw).hexdigest()
    if expected is not None and digest != expected:
        raise CopyError('Delivery receipt SHA-256 mismatch')
    receipt = _read_json(raw)
    if (receipt.get('schema') != SCHEMA or receipt.get('state') != 'delivered'
            or receipt.get('native_verified') is not True or receipt.get('source_unchanged') is not True):
        raise CopyError('Incomplete delivery receipt')
    index = eprj3.resolve_project_file(root/'project')
    content = scan(index)
    actual = manifest(content)
    report = project_edit._inspect(index)
    if (actual != receipt.get('files') or fingerprint(actual) != receipt.get('output_manifest_sha256')
            or report['fingerprint'] != receipt.get('output_fingerprint')
            or receipt.get('verified_pages') != {p['id']:p['sha256'] for p in report['pages']}):
        raise CopyError('Delivered project files or verified sheet digests changed')
    metadata(index, content)
    if source is not None:
        original = eprj3.resolve_project_file(source)
        previous = manifest(scan(original))
        if (index.parent == original.parent or fingerprint(previous) != receipt.get('source_manifest_sha256')
                or project_edit._inspect(original)['fingerprint'] != receipt.get('source_fingerprint')):
            raise CopyError('Original project or assets changed')
        edits = set(receipt.get('changed_files', ()))
        if edits != {k for k in previous.keys() | actual.keys() if previous.get(k) != actual.get(k)}:
            raise CopyError('Delivery changes differ from receipt')
    if eprj3._read(path, INPUT_LIMIT) != raw:
        raise CopyError('Receipt changed during verification')
    from .schematic_topology import scan as topology
    return dict(state='consistent', schematic_review=topology(report, content), receipt_sha256=digest, receipt_hash_checked=expected is not None,
                source_checked=source is not None, files=sum(not k.endswith('/') for k in actual),
                output_fingerprint=report['fingerprint'], output_manifest_sha256=fingerprint(actual),
                pages=len(report['pages']), scope='Offline folder and receipt consistency only. No signature or ERC.')


def publish(source, dest, files, evidence, check):
    from .project_pages import encode
    with TemporaryDirectory(dir=dest.parent, prefix='exiaor-delivery-') as tmp:
        stage = Path(tmp)/'delivery'
        stage.mkdir()
        write(files, stage/'project')
        raw = encode(dict(**evidence, schema=SCHEMA, files=manifest(files)))
        with (stage/'receipt.json').open('xb') as stream:
            stream.write(raw)
        digest = hashlib.sha256(raw).hexdigest()
        audit(stage, digest, source=source)
        project_edit._destination(source, dest)
        check()
        stage.rename(dest)
    return dict(**evidence, receipt_sha256=digest, output=str(dest/'project'/source.name),
                receipt=str(dest/'receipt.json'))
