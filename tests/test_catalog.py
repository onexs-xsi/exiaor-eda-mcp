import json
import os
from pathlib import Path

import pytest

from exiaor_eda_mcp import catalog


@pytest.fixture
def index_path(tmp_path, monkeypatch):
    path = tmp_path / 'api.json'
    monkeypatch.setattr(catalog, 'DATA', path)
    catalog._load_index.cache_clear()
    yield path
    catalog._load_index.cache_clear()


def write_index(path, rows):
    path.write_text(json.dumps({'apis': rows}), encoding='utf-8')


def row(path, signature='get(): Promise<组件[]>'):
    return {'path': path, 'owner': path.split('.')[0], 'method': path.split('.')[1], 'signature': signature}


def test_search_and_validation_reuse_index_without_sharing_mutable_rows(index_path, monkeypatch):
    write_index(index_path, [row('sch_Component.get'), row('pcb_Component.get')])
    original = Path.read_text
    reads = []

    def track(path, *args, **kwargs):
        reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', track)
    result = catalog.search('GET 组件', owner='sch_', limit=1)
    assert result['total'] == 1
    result['items'][0]['path'] = 'sch_Component.delete'
    assert catalog.allowed('sch_Component.get')
    assert not catalog.allowed('sch_Component.delete')
    assert catalog.search(owner='sch_')['items'][0]['path'] == 'sch_Component.get'
    assert reads == [index_path]


def test_exact_whitelist_is_independent_of_search_page_limit(index_path):
    rows = [row(f'sch_Noise{i}.get', 'get(): sch_Component.get') for i in range(120)]
    rows.append(row('sch_Component.get'))
    write_index(index_path, rows)
    assert catalog.allowed('sch_Component.get')
    assert not catalog.allowed('SCH_Component.get')
    assert not catalog.allowed('Component.get')


def test_replaced_index_and_missing_file_invalidate_cache(index_path):
    write_index(index_path, [row('sch_Component.get')])
    assert catalog.allowed('sch_Component.get')
    previous = index_path.stat()
    write_index(index_path, [row('pcb_Component.get')])
    os.utime(index_path, ns=(previous.st_atime_ns, previous.st_mtime_ns + 1_000_000_000))
    assert catalog.allowed('pcb_Component.get')
    assert not catalog.allowed('sch_Component.get')
    index_path.unlink()
    assert not catalog.allowed('pcb_Component.get')
    assert catalog.search()['error'] == 'API index has not been generated'


def test_search_preserves_paging_and_owner_prefix(index_path):
    write_index(index_path, [row(f'sch_Component.get{i}') for i in range(120)] + [row('pcb_Component.get')])
    result = catalog.search(owner='sch_', offset=3, limit=1000)
    assert result['total'] == 120
    assert len(result['items']) == 100
    assert result['items'][0]['path'] == 'sch_Component.get3'


@pytest.mark.parametrize('version', ['0.4.26', '0.5.0'])
def test_generated_index_records_installed_upstream_version(index_path, tmp_path, version):
    types_path = tmp_path / 'index.d.ts'
    types_path.write_text('sch_Component: SCH_Component;\nclass SCH_Component { public get(): string; }', encoding='utf-8')
    types_path.with_name('package.json').write_text(json.dumps({
        'name': '@jlceda/pro-api-types', 'version': version,
    }), encoding='utf-8')
    assert catalog.generate(types_path) == 1
    generated = json.loads(index_path.read_text(encoding='utf-8'))
    assert generated['version'] == version
    assert generated['apis'][0]['path'] == 'sch_Component.get'


def test_generator_keeps_nested_parameters_and_return_types(index_path, tmp_path):
    types = tmp_path / 'index.d.ts'
    types.write_text('''sch_Source: SCH_Source;
      class SCH_Source {
        public create(options: { visible: boolean; value?: string }): Promise<{ ok: true; item: { id: string; kind: '}' } }>;
        public getAll(): Promise<Array<{ id: string; label: ';' }>>;
        public getTyped<T extends Record<string, boolean>>(id: string): Promise<T>;
      }''', encoding='utf-8')
    types.with_name('package.json').write_text('{"version":"0.4.30"}')
    assert catalog.generate(types) == 3
    rows = json.loads(index_path.read_text(encoding='utf-8'))['apis']
    assert rows[0]['signature'].endswith("kind: '}' } }>")
    assert rows[1]['signature'] == "getAll(): Promise<Array<{ id: string; label: ';' }>>"
    assert rows[2]['signature'] == 'getTyped<T extends Record<string, boolean>>(id: string): Promise<T>'
