import hashlib
from pathlib import Path
from zipfile import ZipFile

import pytest

from exiaor_eda_mcp.library_import import _file


def test_model_import_accepts_one_verified_step_member(tmp_path: Path):
    path = tmp_path / 'module.zip'
    with ZipFile(path, 'w') as archive:
        archive.writestr('module.STEP', b'ISO-10303-21;\nHEADER;\n' + b' ' * 100)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    data, member = _file(str(path), digest)
    assert data == path.read_bytes()
    assert member == 'module.STEP'
    with pytest.raises(ValueError, match='changed'):
        _file(str(path), '0' * 64)


def test_model_import_accepts_verified_direct_step(tmp_path: Path):
    path = tmp_path / 'module.STEP'
    path.write_bytes(b'ISO-10303-21;\nHEADER;\n' + b' ' * 100)
    data, member = _file(str(path), hashlib.sha256(path.read_bytes()).hexdigest())
    assert data == path.read_bytes()
    assert member == path.name


def test_model_import_rejects_nested_or_multiple_members(tmp_path: Path):
    for members in [('nested/module.STEP',), ('module.STEP', 'extra.STEP')]:
        path = tmp_path / 'module.zip'
        with ZipFile(path, 'w') as archive:
            for member in members:
                archive.writestr(member, b'ISO-10303-21;\nHEADER;\n' + b' ' * 100)
        with pytest.raises(ValueError, match='exactly one flat STEP'):
            _file(str(path), hashlib.sha256(path.read_bytes()).hexdigest())
