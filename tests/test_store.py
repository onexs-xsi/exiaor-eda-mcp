import json
import math

import pytest

from exiaor_eda_mcp.store import Store


@pytest.fixture
def store(tmp_path):
    value = Store(tmp_path)
    yield value
    value.db.close()


def test_projected_page_decodes_only_returned_records(store, monkeypatch):
    records = [{'id': i, 'description': '元件' * 80, 'points': [i, i + 1]} for i in range(5000)]
    key = store.save('snapshot', {'records': records, 'source': 'native-source' * 100000})
    decode = json.loads
    decoded_sizes = []

    def track(value, *args, **kwargs):
        decoded_sizes.append(len(value))
        return decode(value, *args, **kwargs)

    monkeypatch.setattr(json, 'loads', track)
    result = store.read(key, 'records', offset=2500, limit=3)
    assert result == {'total': 5000, 'items': records[2500:2503]}
    assert len(decoded_sizes) == 3
    assert max(decoded_sizes) < 1000


@pytest.mark.parametrize('section', ['items', '元件.列表[0]', 'a"b\\c', "x'); DROP TABLE artifacts; --"])
def test_literal_section_keys_and_json_value_types(store, section):
    values = [None, True, False, 'quoted " text', 7, -2.25, 10 ** 100, {'nested': [True, 10 ** 100]}, [False]]
    key = store.save('mixed', {section: values})
    actual = store.read(key, section)['items']
    assert actual == values
    assert [type(value) for value in actual] == [type(value) for value in values]


@pytest.mark.parametrize('value', [None, True, False, 'hello', 7, 10 ** 100, -2.25, {'nested': [1, 2]}])
def test_scalar_and_object_sections_preserve_contract(store, value):
    key = store.save('scalar', {'section': value})
    result = store.read(key, 'section')
    assert result == value
    assert type(result) is type(value)
    assert store.read(key) == {'section': value}


def test_root_lists_page_boundaries_and_errors(store):
    key = store.save('root-list', list(range(300)))
    assert store.read(key, offset=299, limit=2000) == {'total': 300, 'items': [299]}
    assert len(store.read(key, offset=-10, limit=2000)['items']) == 200
    assert store.read(key, offset=300) == {'total': 300, 'items': []}
    assert store.read(key, limit=-1) == {'total': 300, 'items': [0]}
    with pytest.raises(ValueError, match='Unknown artifact'):
        store.read('missing')
    with pytest.raises(TypeError):
        store.read(key, 'invalid')
    empty = store.save('empty', {'items': []})
    assert store.read(empty, 'items') == {'total': 0, 'items': []}
    with pytest.raises(KeyError):
        store.read(empty, 'missing')


def test_repeated_pages_cache_only_bounded_array_counts(store):
    key = store.save('pages', {f'items{i}': [{'id': n} for n in range(4)] for i in range(130)})
    for i in range(130):
        store.read(key, f'items{i}', limit=1)
    assert len(store._array_lengths) == 128
    assert (key, 'items0') not in store._array_lengths
    assert all(type(length) is int for length in store._array_lengths.values())
    statements = []
    store.db.set_trace_callback(statements.append)
    try:
        assert store.read(key, 'items129', offset=2, limit=1) == {'total': 4, 'items': [{'id': 2}]}
    finally:
        store.db.set_trace_callback(None)
    assert len(statements) == 1


def test_existing_database_and_nonstandard_python_numbers_remain_readable(tmp_path):
    original = Store(tmp_path)
    key = original.save('old', {'records': [{'id': 1}], 'other': 'data'})
    nonstandard = original.save('numbers', {'items': [float('nan'), float('inf'), -float('inf')]})
    original.db.close()
    reopened = Store(tmp_path)
    try:
        assert reopened.read(key, 'records') == {'total': 1, 'items': [{'id': 1}]}
        values = reopened.read(nonstandard, 'items')['items']
        assert math.isnan(values[0])
        assert values[1:] == [float('inf'), -float('inf')]
    finally:
        reopened.db.close()


@pytest.mark.asyncio
async def test_service_artifact_uses_projection(tmp_path, monkeypatch):
    from exiaor_eda_mcp.config import Settings
    from exiaor_eda_mcp.service import Service
    service = Service(Settings(tmp_path, 9999, 'test-token'))
    key = service.store.save('snapshot', {'records': [{'id': i} for i in range(1000)]})
    try:
        def reject_full_read(key):
            raise AssertionError('artifact paging must not fetch the complete snapshot')

        monkeypatch.setattr(service.store, 'get', reject_full_read)
        assert await service.dispatch('artifact', {'id': key, 'section': 'records', 'offset': 12, 'limit': 2}) == {
            'total': 1000, 'items': [{'id': 12}, {'id': 13}]}
    finally:
        service.store.db.close()


def test_cas_blob_store_dedups_and_preserves_inline_kinds_and_exports(tmp_path):
    from exiaor_eda_mcp.artifact_access import export_artifact
    from exiaor_eda_mcp.responses import slice_artifact
    from exiaor_eda_mcp.store import is_cas_envelope

    store = Store(tmp_path)
    try:
        payload = {'records': [{'id': i, 'text': '连接器焊盘定义' * 20} for i in range(120)], 'meta': {'tag': 'cas'}}
        first = store.save('snapshot', payload)
        second = store.save('snapshot', payload)
        inline = store.save('board-lab-mirror', payload)

        raw_first = store.db.execute('SELECT value FROM artifacts WHERE id=?', (first,)).fetchone()[0]
        raw_inline = store.db.execute('SELECT value FROM artifacts WHERE id=?', (inline,)).fetchone()[0]
        assert is_cas_envelope(raw_first)
        assert not is_cas_envelope(raw_inline)

        usage = store.storage_usage()
        assert usage['cas_unique_blobs'] == 1
        assert usage['cas_stored_bytes'] < usage['cas_unique_raw_bytes']
        assert usage['cas_unique_saved_bytes'] > 0
        assert usage['exact_duplicate_payload_bytes'] > 0
        assert 'event_log_rows' in usage

        assert store.get(first) == payload
        assert store.get(second) == payload
        assert store.read(first, 'meta') == {'tag': 'cas'}
        assert store.read(first, 'records', offset=5, limit=2) == {'total': 120, 'items': payload['records'][5:7]}
        assert slice_artifact(store, first, ['records', 0, 'text'], 0, 20)['text'] == payload['records'][0]['text'][:20]
        raw_json = slice_artifact(store, first, [], 0, 64, 'json')
        assert raw_json['projection'] == 'sqlite' and raw_json['text'].startswith('{')

        exported = export_artifact(tmp_path, first)
        assert json.loads(open(exported['path'], encoding='utf-8').read()) == payload
    finally:
        store.db.close()


def test_compact_store_dry_run_and_apply(tmp_path):
    import sys
    from pathlib import Path
    scripts_dir = Path(__file__).resolve().parents[1] / 'scripts'
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from compact_store import compact_database
    from exiaor_eda_mcp.log_records import QUIET_POLL_OPERATIONS

    store = Store(tmp_path)
    big = {'records': [{'name': 'U1', 'note': 'ABC' * 400} for _ in range(30)]}
    store.db.execute("INSERT INTO artifacts VALUES ('legacy1','snapshot','2026-10-01',?)", (json.dumps(big),))
    store.db.execute("INSERT INTO artifacts VALUES ('mirror1','board-lab-mirror','2026-10-01',?)", (json.dumps(big),))
    for i in range(4):
        store.timing({'id': f'q{i}', 'trace_id': 't', 'stage': 'request', 'operation': next(iter(QUIET_POLL_OPERATIONS)),
                      'started': '2026-10-01', 'state': 'completed'})
        store.log('request.completed', operation='dashboard.state')
    store.log('request.failed', operation='dashboard.state', error='keep failure')
    store.db.close()

    dry = compact_database(tmp_path / 'state.sqlite3', apply=False)
    assert dry['mode'] == 'dry_run'
    assert dry['quiet_timing_rows'] == 4 and dry['quiet_event_rows'] == 4
    assert dry['dedup_candidates'] == 1 and dry['dedup_new_blobs'] == 1

    applied = compact_database(tmp_path / 'state.sqlite3', apply=True, vacuum=True)
    assert applied['pruned_timings'] == 4 and applied['pruned_events'] == 4
    assert applied['deduped_artifacts'] == 1
    reopened = Store(tmp_path)
    try:
        assert reopened.get('legacy1') == big
        assert reopened.get('mirror1') == big
        assert reopened.db.execute('SELECT count(*) FROM timings').fetchone()[0] == 0
        assert reopened.db.execute("SELECT count(*) FROM event_log WHERE event='request.failed'").fetchone()[0] == 1
    finally:
        reopened.db.close()


def test_storage_usage_readonly_matches_primary_connection(tmp_path):
    store = Store(tmp_path)
    try:
        store.save('snapshot', {'records': [{'i': i, 'label': 'ABCDEF' * 100} for i in range(40)]})
        assert store.storage_usage_readonly() == store.storage_usage()
    finally:
        store.db.close()


def test_compact_store_retain_days_preserves_recent_protected_and_cleans_orphans(tmp_path):
    import hashlib
    import os
    import sqlite3
    import sys
    import zlib
    from datetime import datetime, timedelta, timezone
    from pathlib import Path

    scripts_dir = Path(__file__).resolve().parents[1] / 'scripts'
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from compact_store import PRUNABLE_DATA_DIRS, compact_database
    from exiaor_eda_mcp.log_records import QUIET_POLL_OPERATIONS
    from exiaor_eda_mcp.store import CAS_PREFIX, CAS_SUFFIX, is_cas_envelope

    anchor = datetime(2026, 11, 29, 0, 0, 0, tzinfo=timezone.utc)
    old_iso = (anchor - timedelta(days=3)).isoformat(timespec='milliseconds')
    recent_iso = (anchor - timedelta(hours=6)).isoformat(timespec='milliseconds')
    old_epoch = (anchor - timedelta(days=3)).timestamp()
    recent_epoch = (anchor - timedelta(hours=6)).timestamp()

    store = Store(tmp_path)
    store.db.execute(
        'CREATE TABLE IF NOT EXISTS host_requests (id TEXT PRIMARY KEY, state TEXT, value TEXT)'
    )
    store.db.execute(
        'CREATE TABLE IF NOT EXISTS python_executions (id TEXT PRIMARY KEY, value TEXT)'
    )
    store.db.execute(
        'CREATE TABLE IF NOT EXISTS lcsc_document_cache (url TEXT PRIMARY KEY, artifact_id TEXT, checked REAL)'
    )
    store.db.execute(
        'CREATE TABLE IF NOT EXISTS lcsc_public_cache (code TEXT, channel TEXT, artifact_id TEXT, checked REAL, PRIMARY KEY(code,channel))'
    )

    big_old = {'records': [{'i': i, 'text': 'OLD_BLOB_' * 100} for i in range(25)]}
    big_old_raw = json.dumps(big_old).encode('utf-8')
    big_old_digest = hashlib.sha256(big_old_raw).hexdigest()
    big_old_zip = zlib.compress(big_old_raw, level=3)

    big_recent = {'records': [{'i': i, 'text': 'RECENT_SNAP_' * 100} for i in range(30)]}
    big_recent_raw = json.dumps(big_recent)
    big_recent_digest = hashlib.sha256(big_recent_raw.encode('utf-8')).hexdigest()

    board_lab_payload = {'mirror': 'keep-me', 'note': 'B' * 5000}
    lcsc_doc_payload = {'pdf': 'keep-doc', 'pages': 10}
    lcsc_pub_payload = {'code': 'C2040', 'price': 1.2}
    inline_recent_payload = {'mirror': 'recent-inline', 'pad': 'X' * 5000}

    store.db.execute(
        'INSERT INTO artifact_blobs VALUES (?,?,?,?,?)',
        (big_old_digest, 'zlib', len(big_old_raw), len(big_old_zip), big_old_zip),
    )
    store.db.execute(
        'INSERT INTO artifacts VALUES (?,?,?,?)',
        ('old_cas_art', 'snapshot', old_iso, f'{CAS_PREFIX}{big_old_digest}{CAS_SUFFIX}'),
    )
    store.db.execute(
        'INSERT INTO artifact_meta VALUES (?,?,?,?,?)',
        ('old_cas_art', 'snapshot', old_iso, len(big_old_raw), big_old_digest),
    )
    store.db.execute(
        'INSERT INTO response_artifacts VALUES (?,?)',
        ('resp_digest_old', 'old_cas_art'),
    )

    store.db.execute(
        'INSERT INTO artifacts VALUES (?,?,?,?)',
        ('old_plain_art', 'document-backup', old_iso, json.dumps({'old': True})),
    )
    store.db.execute(
        'INSERT INTO artifact_meta VALUES (?,?,?,?,?)',
        ('old_plain_art', 'document-backup', old_iso, 14, 'deadbeef'),
    )

    from exiaor_eda_mcp.board_lab.storage import ensure_schema as ensure_board_lab_schema
    store.ensure_module_schema('board_lab', ensure_board_lab_schema)
    store.db.execute(
        'INSERT INTO artifacts VALUES (?,?,?,?)',
        ('bl_mirror_1', 'board-lab-mirror', old_iso, json.dumps(board_lab_payload)),
    )
    store.db.execute(
        'INSERT INTO board_lab_mirror_labels VALUES (?,?)',
        ('bl_mirror_1', json.dumps({'alias': 'protected'})),
    )

    store.db.execute(
        'INSERT INTO artifacts VALUES (?,?,?,?)',
        ('lcsc_doc_art', 'lcsc-datasheet', old_iso, json.dumps(lcsc_doc_payload)),
    )
    store.db.execute(
        'INSERT INTO lcsc_document_cache VALUES (?,?,?)',
        ('https://example.com/ds.pdf', 'lcsc_doc_art', old_epoch),
    )

    store.db.execute(
        'INSERT INTO artifacts VALUES (?,?,?,?)',
        ('lcsc_pub_art', 'lcsc-public-product', old_iso, json.dumps(lcsc_pub_payload)),
    )
    store.db.execute(
        'INSERT INTO lcsc_public_cache VALUES (?,?,?,?)',
        ('C2040', 'domestic', 'lcsc_pub_art', old_epoch),
    )

    store.db.execute(
        'INSERT INTO artifacts VALUES (?,?,?,?)',
        ('recent_big_snap', 'snapshot', recent_iso, big_recent_raw),
    )
    store.db.execute(
        'INSERT INTO artifact_meta VALUES (?,?,?,?,?)',
        ('recent_big_snap', 'snapshot', recent_iso, len(big_recent_raw.encode('utf-8')), big_recent_digest),
    )
    store.db.execute(
        'INSERT INTO response_artifacts VALUES (?,?)',
        ('resp_digest_recent', 'recent_big_snap'),
    )

    store.db.execute(
        'INSERT INTO artifacts VALUES (?,?,?,?)',
        ('recent_inline_mirror', 'board-lab-mirror', recent_iso, json.dumps(inline_recent_payload)),
    )

    quiet_op = next(iter(QUIET_POLL_OPERATIONS))
    store.db.execute(
        'INSERT INTO timings VALUES (?,?,?,?,?,?,?)',
        ('t_old', 'tr1', None, 'request', old_iso, 'completed', json.dumps({'operation': 'schematic.drc'})),
    )
    store.db.execute(
        'INSERT INTO timings VALUES (?,?,?,?,?,?,?)',
        ('t_recent_quiet', 'tr2', None, 'request', recent_iso, 'completed', json.dumps({'operation': quiet_op})),
    )
    store.db.execute(
        'INSERT INTO timings VALUES (?,?,?,?,?,?,?)',
        ('t_recent_work', 'tr3', None, 'tool', recent_iso, 'completed', json.dumps({'operation': 'schematic.snapshot'})),
    )

    store.db.execute(
        'INSERT INTO event_log (time, level, event, value) VALUES (?,?,?,?)',
        (old_iso, 'info', 'request.completed', json.dumps({'operation': 'schematic.drc'})),
    )
    store.db.execute(
        'INSERT INTO event_log (time, level, event, value) VALUES (?,?,?,?)',
        (str(old_epoch), 'info', 'legacy.event', json.dumps({'legacy': True})),
    )
    store.db.execute(
        'INSERT INTO event_log (time, level, event, value) VALUES (?,?,?,?)',
        (recent_iso, 'info', 'request.completed', json.dumps({'operation': quiet_op})),
    )
    store.db.execute(
        'INSERT INTO event_log (time, level, event, value) VALUES (?,?,?,?)',
        (recent_iso, 'info', 'request.completed', json.dumps({'operation': 'schematic.snapshot'})),
    )

    store.db.execute(
        'INSERT INTO python_executions VALUES (?,?)',
        ('py_old_done', json.dumps({'state': 'completed', 'finished_at': old_epoch})),
    )
    store.db.execute(
        'INSERT INTO python_executions VALUES (?,?)',
        ('py_recent_done', json.dumps({'state': 'completed', 'finished_at': recent_epoch})),
    )
    store.db.execute(
        'INSERT INTO python_executions VALUES (?,?)',
        ('py_old_running', json.dumps({'state': 'running', 'started_at': old_epoch})),
    )

    store.db.execute(
        'INSERT INTO host_requests VALUES (?,?,?)',
        ('hr_old', 'received', json.dumps({'time': old_epoch})),
    )
    store.db.execute(
        'INSERT INTO host_requests VALUES (?,?,?)',
        ('hr_recent', 'received', json.dumps({'time': recent_epoch})),
    )

    store.db.execute(
        'INSERT INTO jobs VALUES (?,?,?)',
        ('job_old', 'finished', json.dumps({'finished_at': old_epoch})),
    )
    store.db.execute(
        'INSERT INTO job_steps VALUES (?,?,?,?)',
        ('job_old', 0, 'accepted', json.dumps({'ok': True})),
    )
    store.db.execute(
        'INSERT INTO jobs VALUES (?,?,?)',
        ('job_recent', 'finished', json.dumps({'finished_at': recent_epoch})),
    )
    store.db.execute(
        'INSERT INTO job_steps VALUES (?,?,?,?)',
        ('job_recent', 0, 'accepted', json.dumps({'ok': True})),
    )

    store.library_preference('last_library', 'lib-uuid-1')
    store.operation_receipt('op-1', {'ok': True})
    store.library_run('plan-1', {'state': 'updated'})
    store.db.commit()
    store.db.close()

    for dirname in PRUNABLE_DATA_DIRS:
        sub = tmp_path / dirname / 'nested'
        sub.mkdir(parents=True, exist_ok=True)
        old_file = sub / 'old.bin'
        old_file.write_bytes(b'old-data-123')
        os.utime(old_file, (old_epoch, old_epoch))
        new_file = tmp_path / dirname / 'recent.bin'
        new_file.write_bytes(b'new-data')
        os.utime(new_file, (recent_epoch, recent_epoch))

    lcsc_dir = tmp_path / 'lcsc-documents'
    lcsc_dir.mkdir(parents=True, exist_ok=True)
    lcsc_pdf = lcsc_dir / 'keep.pdf'
    lcsc_pdf.write_bytes(b'%PDF-1.4')
    os.utime(lcsc_pdf, (old_epoch, old_epoch))

    dry = compact_database(
        tmp_path / 'state.sqlite3',
        apply=False,
        retain_days=1,
        prune_data_dirs=True,
        batch_size=2,
        now_utc=anchor,
    )
    assert dry['mode'] == 'dry_run'
    assert dry['protected_artifacts'] == 3
    assert dry['old_artifacts'] == 2
    assert dry['old_timings'] == 1
    assert dry['old_events'] == 2
    assert dry['old_host_requests'] == 1
    assert dry['old_python_executions'] == 1
    assert dry['old_jobs'] == 1
    assert dry['quiet_timing_rows'] == 1
    assert dry['quiet_event_rows'] == 1
    assert dry['dedup_candidates'] == 1
    assert dry['dedup_new_blobs'] == 1
    assert dry['pruned_data_files'] == len(PRUNABLE_DATA_DIRS)
    assert dry['pruned_data_bytes'] == len(PRUNABLE_DATA_DIRS) * len(b'old-data-123')
    assert (tmp_path / 'backups' / 'nested' / 'old.bin').exists()

    applied = compact_database(
        tmp_path / 'state.sqlite3',
        apply=True,
        retain_days=1,
        prune_data_dirs=True,
        vacuum=True,
        batch_size=2,
        now_utc=anchor,
    )
    assert applied['pruned_old_artifacts'] == 2
    assert applied['pruned_artifact_meta'] == 2
    assert applied['pruned_response_artifacts'] == 1
    assert applied['pruned_old_timings'] == 1
    assert applied['pruned_old_events'] == 2
    assert applied['pruned_host_requests'] == 1
    assert applied['pruned_python_executions'] == 1
    assert applied['pruned_jobs'] == 1
    assert applied['pruned_job_steps'] == 1
    assert applied['pruned_timings'] == 1
    assert applied['pruned_events'] == 1
    assert applied['deduped_artifacts'] == 1
    assert applied['pruned_orphan_blobs'] == 1
    assert applied['pruned_data_files'] == len(PRUNABLE_DATA_DIRS)

    reopened = Store(tmp_path)
    try:
        assert reopened.db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert reopened.get('bl_mirror_1') == board_lab_payload
        assert reopened.get('lcsc_doc_art') == lcsc_doc_payload
        assert reopened.get('lcsc_pub_art') == lcsc_pub_payload
        assert reopened.get('recent_big_snap') == big_recent
        assert reopened.get('recent_inline_mirror') == inline_recent_payload

        raw_recent = reopened.db.execute("SELECT value FROM artifacts WHERE id='recent_big_snap'").fetchone()[0]
        assert is_cas_envelope(raw_recent)
        assert reopened.db.execute('SELECT count(*) FROM artifact_blobs').fetchone()[0] == 1
        assert reopened.db.execute('SELECT count(*) FROM response_artifacts').fetchone()[0] == 1
        assert [r[0] for r in reopened.db.execute('SELECT id FROM timings')] == ['t_recent_work']
        assert reopened.db.execute('SELECT count(*) FROM event_log').fetchone()[0] == 1
        assert sorted(r[0] for r in reopened.db.execute('SELECT id FROM python_executions')) == ['py_old_running', 'py_recent_done']
        assert [r[0] for r in reopened.db.execute('SELECT id FROM host_requests')] == ['hr_recent']
        assert [r[0] for r in reopened.db.execute('SELECT id FROM jobs')] == ['job_recent']
        assert [r[0] for r in reopened.db.execute('SELECT job_id FROM job_steps')] == ['job_recent']
        assert reopened.library_preference('last_library') == 'lib-uuid-1'
        assert reopened.operation_receipt('op-1') == {'ok': True}
        assert reopened.library_run('plan-1') == {'state': 'updated'}
    finally:
        reopened.db.close()

    for dirname in PRUNABLE_DATA_DIRS:
        assert not (tmp_path / dirname / 'nested' / 'old.bin').exists()
        assert not (tmp_path / dirname / 'nested').exists()
        assert (tmp_path / dirname / 'recent.bin').exists()
    assert lcsc_pdf.exists()
