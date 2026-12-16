import copy
import json
from pathlib import Path

import pytest

import re


def validate_manifest(manifest):
    """Check fields consumed by the EDA loader and installed-extension detail view."""
    for key in ['name', 'displayName', 'description', 'publisher', 'license', 'entry']:
        if not isinstance(manifest.get(key), str) or not manifest[key].strip():
            raise ValueError(f'Extension manifest requires a nonempty {key}')
    if not re.fullmatch(r'[a-z0-9-]{5,30}', manifest['name']):
        raise ValueError('Invalid extension name')
    if not re.fullmatch(r'[a-z0-9]{32}', manifest.get('uuid', '')):
        raise ValueError('Invalid extension UUID')
    keywords = manifest.get('keywords')
    if not isinstance(keywords, list) or not all(isinstance(word, str) for word in keywords):
        raise ValueError('keywords must be an array of strings: EDA detail rendering requires it')
    categories = manifest.get('categories')
    if not isinstance(categories, (str, list)) or not categories:
        raise ValueError('categories must be a nonempty string or array')
    if not isinstance(manifest.get('engines', {}).get('eda'), str):
        raise ValueError('engines.eda is required')
    if not re.fullmatch(r'\d+\.\d+\.\d+', manifest.get('version', '')):
        raise ValueError('Extension version must be major.minor.patch')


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
