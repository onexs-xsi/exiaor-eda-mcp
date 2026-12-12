import copy
import json
from pathlib import Path

import pytest

from exiaor_eda_mcp.cli import validate_manifest


def test_rejects_manifest_that_crashes_eda_details():
    path = Path(__file__).resolve().parents[1] / 'extension' / 'extension.json'
    manifest = json.loads(path.read_text(encoding='utf-8'))
    validate_manifest(manifest)
    broken = copy.deepcopy(manifest)
    del broken['keywords']
    with pytest.raises(ValueError, match='keywords'):
        validate_manifest(broken)


@pytest.mark.parametrize('keywords', [None, 42, {'value': 'OTool'}])
def test_rejects_invalid_keyword_types(keywords):
    path = Path(__file__).resolve().parents[1] / 'extension' / 'extension.json'
    manifest = json.loads(path.read_text(encoding='utf-8'))
    manifest['keywords'] = keywords
    with pytest.raises(ValueError, match='keywords'):
        validate_manifest(manifest)
