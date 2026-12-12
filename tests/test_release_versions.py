import json
import zipfile

import pytest

from exiaor_eda_mcp import build_info


def release_files(root, extension='0.1.83'):
    (root/'extension').mkdir()
    (root/'dist/0.1.83/updates').mkdir(parents=True)
    (root/'pyproject.toml').write_text('[project]\nversion="0.1.83"\n')
    for name in ['extension.json','package.json','release.json']:
        (root/'extension'/name).write_text(json.dumps({'version':extension}))
    (root/'extension/package-lock.json').write_text(json.dumps({'version':extension,'packages':{'':{'version':extension}}}))
    (root/'dist/0.1.83/updates/latest.json').write_text(json.dumps({'version':extension}))
    with zipfile.ZipFile(root/'dist/0.1.83/otool-eda-link-0.1.83.eext','w') as archive:
        archive.writestr('extension.json',json.dumps({'version':extension}))
        archive.writestr('dist/index.js',f'  var SHELL = "{extension}";')


def test_release_check_accepts_matched_python_shell_and_runtime(tmp_path):
    release_files(tmp_path)
    assert build_info.assert_release_versions(tmp_path,'0.1.83')=='0.1.83'


def test_release_check_blocks_mixed_versions_before_packaging(tmp_path):
    release_files(tmp_path,'0.1.77')
    with pytest.raises(ValueError,match='version'):
        build_info.assert_release_versions(tmp_path,'0.1.83')


def test_release_check_rejects_renamed_stale_shell_archive(tmp_path):
    release_files(tmp_path)
    with zipfile.ZipFile(tmp_path/'dist/0.1.83/otool-eda-link-0.1.83.eext','w') as archive:
        archive.writestr('extension.json',json.dumps({'version':'0.1.77'}))
        archive.writestr('dist/index.js','  var SHELL = "0.1.77";')
    with pytest.raises(ValueError,match='version'):
        build_info.assert_release_versions(tmp_path,'0.1.83')


def test_release_check_rejects_stale_embedded_shell_even_with_new_manifest(tmp_path):
    release_files(tmp_path)
    with zipfile.ZipFile(tmp_path/'dist/0.1.83/otool-eda-link-0.1.83.eext','w') as archive:
        archive.writestr('extension.json',json.dumps({'version':'0.1.83'}))
        archive.writestr('dist/index.js','  var SHELL = "0.1.77";')
    with pytest.raises(ValueError,match='version'):
        build_info.assert_release_versions(tmp_path,'0.1.83')
