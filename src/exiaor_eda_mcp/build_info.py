"""Identify the actual running code independently of the display version."""
import hashlib
import json
from pathlib import Path
import sys
import tomllib
import re
import zipfile
from . import __version__


def assert_release_versions(root, installed_python_version):
    """Reject a mixed backend/shell/runtime distribution before creating files."""
    root=Path(root)
    expected=tomllib.loads((root/'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
    observed={'installed Python/MCP':installed_python_version}
    for name in ('extension.json','package.json','release.json'):
        observed[name]=json.loads((root/'extension'/name).read_text(encoding='utf-8'))['version']
    lock=json.loads((root/'extension/package-lock.json').read_text(encoding='utf-8'))
    observed['npm lock']=lock['version']
    observed['npm root package']=lock['packages']['']['version']
    observed['published runtime']=json.loads((root/'dist'/expected/'updates/latest.json').read_text(encoding='utf-8'))['version']
    with zipfile.ZipFile(root/'dist'/expected/f'otool-eda-link-{expected}.eext') as archive:
        observed['packaged extension']=json.loads(archive.read('extension.json'))['version']
        shell=re.findall(r'^\s*var SHELL = "([^"\r\n]+)";',archive.read('dist/index.js').decode('utf-8'), re.MULTILINE)
        if len(shell)!=1:
            raise ValueError('Packaged shell version cannot be verified')
        observed['packaged shell']=shell[0]
    mismatches={name:value for name,value in observed.items() if value!=expected}
    if mismatches:
        raise ValueError(f'Release version mismatch: expected {expected}, observed {mismatches}; synchronize and rebuild before packaging')
    return expected


def source_digest(root):
    digest=hashlib.sha256()
    for path in sorted(Path(root).rglob('*.py')):
        digest.update(path.relative_to(root).as_posix().encode());digest.update(b'\0');digest.update(path.read_bytes())
    return digest.hexdigest()


def runtime_build_info():
    root=Path(__file__).resolve().parent
    frozen=getattr(sys,'frozen',False)
    digest=None
    if frozen:
        manifest=root/'data'/'build-info.json'
        if manifest.is_file():digest=json.loads(manifest.read_text(encoding='utf-8')).get('source_sha256')
    else: digest=source_digest(root)
    return {'version':__version__,'runtime_kind':'packaged' if frozen else 'source','executable':sys.executable,
            'source_sha256':digest,'build_id':f'{__version__}:{digest[:16] if digest else "unknown"}', 'operation_schema_version':3}
