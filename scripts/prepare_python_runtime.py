"""Prepare the pinned official Windows x64 Python runtime, without pip installs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import tempfile
import urllib.request
import zipfile

from exiaor_eda_mcp.python_runtime import (
    ARCHITECTURE, ARCHIVE_SHA256, MANIFEST_FILENAME, PYTHON_VERSION,
    REQUIRED_FILES, SOURCE_URL, file_sha256, verify_runtime,
)


def prepare_runtime(destination: Path, archive: Path | None = None) -> Path:
    destination = Path(destination).resolve()
    if destination.exists() and archive is None:
        integrity = verify_runtime(destination)
        if not integrity['valid']:
            raise RuntimeError(f'Existing runtime failed verification; preserve or remove it explicitly before rebuilding: {integrity}')
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='python-runtime-', dir=destination.parent) as temporary:
        staging = Path(temporary)
        if archive is None:
            archive = staging / 'python.zip'
            with urllib.request.urlopen(SOURCE_URL, timeout=60) as response, archive.open('wb') as output:
                shutil.copyfileobj(response, output)
        if file_sha256(Path(archive)) != ARCHIVE_SHA256:
            raise ValueError('CPython archive SHA-256 does not match the pinned official release')
        extracted = staging / 'python'
        extracted.mkdir()
        with zipfile.ZipFile(archive) as source:
            names = source.namelist()
            if len(names) != len(set(names)) or not REQUIRED_FILES.issubset(names):
                raise ValueError('CPython archive has duplicate or missing required files')
            for entry in source.infolist():
                if not re.fullmatch(r'[A-Za-z0-9_.-]+', entry.filename) or entry.filename in {'.', '..', MANIFEST_FILENAME}:
                    raise ValueError('CPython archive contains an unsafe member path')
                with source.open(entry) as input_file, (extracted / entry.filename).open('wb') as output:
                    shutil.copyfileobj(input_file, output)
        manifest = {'schema_version': 1, 'implementation': 'CPython',
                    'version': PYTHON_VERSION, 'architecture': ARCHITECTURE,
                    'source_url': SOURCE_URL, 'archive_sha256': ARCHIVE_SHA256,
                    'files': {path.name: file_sha256(path) for path in sorted(extracted.iterdir())}}
        (extracted / MANIFEST_FILENAME).write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
        integrity = verify_runtime(extracted)
        if not integrity['valid']:
            raise RuntimeError(f'Prepared runtime failed integrity verification: {integrity}')
        if destination.exists():
            raise FileExistsError(f'Runtime destination already exists: {destination}')
        extracted.rename(destination)
    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination', type=Path, default=Path(__file__).resolve().parents[1] / '.exiaor-eda-mcp' / 'python')
    parser.add_argument('--archive', type=Path, help='Verify and extract an already downloaded official archive')
    args = parser.parse_args()
    directory = prepare_runtime(args.destination, args.archive)
    print(json.dumps({'directory': str(directory), 'version': PYTHON_VERSION,
                      'archive_sha256': ARCHIVE_SHA256, 'integrity': verify_runtime(directory)}, indent=2))


if __name__ == '__main__':
    main()
