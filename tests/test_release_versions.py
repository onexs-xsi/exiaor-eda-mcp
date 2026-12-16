import json

import pytest

from exiaor_eda_mcp import build_info


def release_files(root, extension='0.1.83'):
    (root/'extension').mkdir()
    (root/'pyproject.toml').write_text('[project]\nversion="0.1.83"\n')
    for name in ['package.json']:
        (root/'extension'/name).write_text(json.dumps({'version':extension}))
    (root/'extension/package-lock.json').write_text(json.dumps({'version':extension,'packages':{'':{'version':extension}}}))


def test_release_check_accepts_matched_python_and_cli_toolchain(tmp_path):
    release_files(tmp_path)
    assert build_info.assert_release_versions(tmp_path,'0.1.83')=='0.1.83'


def test_release_check_blocks_mixed_versions_before_packaging(tmp_path):
    release_files(tmp_path,'0.1.77')
    with pytest.raises(ValueError,match='version'):
        build_info.assert_release_versions(tmp_path,'0.1.83')


@pytest.mark.parametrize('key', ['version', 'lock', 'root'])
def test_mixed_cli_toolchain_versions_are_rejected(tmp_path, key):
    release_files(tmp_path)
    path = tmp_path / 'extension' / ('package.json' if key == 'version' else 'package-lock.json')
    info = json.loads(path.read_bytes())
    (info['packages'][''] if key == 'root' else info)['version'] = '0.1.77'
    path.write_text(json.dumps(info))
    with pytest.raises(ValueError, match='version'):
        build_info.assert_release_versions(tmp_path, '0.1.83')
