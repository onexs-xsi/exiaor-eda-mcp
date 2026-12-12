"""Opt-in offline maintenance tool for EXIAOR EDA state.sqlite3 (dry-run by default)."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import zlib

from exiaor_eda_mcp.log_records import QUIET_POLL_OPERATIONS
from exiaor_eda_mcp.store import (
    CAS_ENVELOPE_LEN,
    CAS_INLINE_KINDS,
    CAS_PREFIX,
    CAS_SUFFIX,
    CAS_THRESHOLD,
    is_cas_envelope,
)

PRUNABLE_DATA_DIRS = ('backups', 'exports', 'visual', 'python-executions')
_TERMINAL_JOB_STATES = ('finished', 'failed', 'cancelled', 'interrupted')
_TERMINAL_PYEXEC_STATES = ('completed', 'failed', 'cancelled', 'timed_out', 'interrupted')
_ACTIVE_TIMING_STATES = ('running', 'pending', 'queued')


def _older_than_text_ts(column: str) -> str:
    return (
        f"(CASE WHEN typeof({column})='text' AND substr({column},5,1)='-' "
        f"THEN {column} < ? ELSE CAST({column} AS REAL) < ? END)"
    )


def _cas_envelope_digest_sql(column: str = 'value') -> str:
    prefix_len = len(CAS_PREFIX)
    suffix_len = len(CAS_SUFFIX)
    suffix_pos = CAS_ENVELOPE_LEN - suffix_len + 1
    digest_pos = prefix_len + 1
    return (
        f"SELECT DISTINCT substr({column},{digest_pos},64) FROM artifacts "
        f"WHERE length({column})={CAS_ENVELOPE_LEN} "
        f"AND substr({column},1,{prefix_len})='{CAS_PREFIX}' "
        f"AND substr({column},{suffix_pos},{suffix_len})='{CAS_SUFFIX}'"
    )


def _collect_protected_artifact_ids(db: sqlite3.Connection, tables: set[str], cutoff_epoch: float) -> set[str]:
    protected: set[str] = set()
    simple_queries = [
        ('board_lab_mirror_labels', 'SELECT mirror_id FROM board_lab_mirror_labels'),
        ('board_lab_retained_candidates', 'SELECT branch_id FROM board_lab_retained_candidates'),
        ('board_lab_routing_profiles', 'SELECT mirror_id FROM board_lab_routing_profiles'),
        ('lcsc_document_cache', 'SELECT artifact_id FROM lcsc_document_cache WHERE artifact_id IS NOT NULL'),
        ('lcsc_public_cache', 'SELECT artifact_id FROM lcsc_public_cache WHERE artifact_id IS NOT NULL'),
    ]
    for table, sql in simple_queries:
        if table in tables:
            for (aid,) in db.execute(sql):
                if aid:
                    protected.add(aid)

    if 'jobs' in tables:
        term_ph = ','.join('?' for _ in _TERMINAL_JOB_STATES)
        sql = (
            f"SELECT json_extract(value,'$.input_artifact_id') FROM jobs "
            f"WHERE json_extract(value,'$.input_artifact_id') IS NOT NULL "
            f"AND (state NOT IN ({term_ph}) OR "
            f"coalesce(json_extract(value,'$.finished_at'), json_extract(value,'$.started_at'), json_extract(value,'$.submitted_at'), 0) >= ?)"
        )
        for (aid,) in db.execute(sql, (*_TERMINAL_JOB_STATES, cutoff_epoch)):
            if aid:
                protected.add(aid)

    if 'python_executions' in tables:
        term_ph = ','.join('?' for _ in _TERMINAL_PYEXEC_STATES)
        sql = (
            f"SELECT json_extract(value,'$.input_artifact_id') FROM python_executions "
            f"WHERE json_extract(value,'$.input_artifact_id') IS NOT NULL "
            f"AND (json_extract(value,'$.state') NOT IN ({term_ph}) OR "
            f"coalesce(json_extract(value,'$.finished_at'), json_extract(value,'$.started_at'), json_extract(value,'$.submitted_at'), 0) >= ?)"
        )
        for (aid,) in db.execute(sql, (*_TERMINAL_PYEXEC_STATES, cutoff_epoch)):
            if aid:
                protected.add(aid)

    return protected


def _process_data_dirs(data_root: Path, cutoff_epoch: float, *, apply: bool) -> tuple[int, int, dict[str, dict[str, int]]]:
    total_files = 0
    total_bytes = 0
    per_dir: dict[str, dict[str, int]] = {}
    for name in PRUNABLE_DATA_DIRS:
        target = data_root / name
        dir_files = 0
        dir_bytes = 0
        if target.is_dir():
            for root, dirs, files in os.walk(target, topdown=False):
                root_path = Path(root)
                for fname in files:
                    fpath = root_path / fname
                    try:
                        st = fpath.stat()
                    except OSError:
                        continue
                    if st.st_mtime < cutoff_epoch:
                        dir_files += 1
                        dir_bytes += st.st_size
                        if apply:
                            fpath.unlink(missing_ok=True)
                if apply and root_path != target:
                    try:
                        if not any(root_path.iterdir()):
                            root_path.rmdir()
                    except OSError:
                        pass
        per_dir[name] = {'files': dir_files, 'bytes': dir_bytes}
        total_files += dir_files
        total_bytes += dir_bytes
    return total_files, total_bytes, per_dir


def compact_database(
    database: Path,
    *,
    apply: bool = False,
    prune_quiet_polls: bool = True,
    dedup_artifacts: bool = True,
    retain_days: float | None = None,
    prune_data_dirs: bool = False,
    vacuum: bool = False,
    batch_size: int = 200,
    now_utc: datetime | None = None,
) -> dict:
    """Inspect or compact quiet-poll rows, expired history, and large inline artifacts in an offline DB."""
    if retain_days is not None and retain_days <= 0:
        raise ValueError('retain_days must be > 0')
    if prune_data_dirs and retain_days is None:
        raise ValueError('prune_data_dirs requires retain_days')
    batch_size = max(1, int(batch_size))

    cutoff_iso: str | None = None
    cutoff_epoch: float | None = None
    if retain_days is not None:
        anchor = now_utc or datetime.now(timezone.utc)
        if anchor.tzinfo is None:
            anchor = anchor.replace(tzinfo=timezone.utc)
        cutoff_dt = anchor - timedelta(days=retain_days)
        cutoff_iso = cutoff_dt.isoformat(timespec='milliseconds')
        cutoff_epoch = cutoff_dt.timestamp()

    path = Path(database).resolve(strict=True)
    uri = path.as_uri() + ('' if apply else '?mode=ro')
    db = sqlite3.connect(uri, uri=True, timeout=1.0)
    db.isolation_level = None
    summary = {
        'database': str(path),
        'mode': 'apply' if apply else 'dry_run',
        'database_bytes_before': path.stat().st_size,
        'prune_quiet_polls': prune_quiet_polls,
        'dedup_artifacts': dedup_artifacts,
        'retain_days': retain_days,
        'prune_data_dirs': bool(prune_data_dirs),
        'batch_size': batch_size,
        'cutoff_utc': cutoff_iso,
        'vacuum': bool(apply and vacuum),
        'protected_artifacts': 0,
        'old_artifacts': 0,
        'old_timings': 0,
        'old_events': 0,
        'old_host_requests': 0,
        'old_python_executions': 0,
        'old_jobs': 0,
        'quiet_timing_rows': 0,
        'quiet_event_rows': 0,
        'dedup_candidates': 0,
        'dedup_new_blobs': 0,
        'dedup_raw_bytes': 0,
        'dedup_compressed_bytes': 0,
        'pruned_old_artifacts': 0,
        'pruned_artifact_meta': 0,
        'pruned_response_artifacts': 0,
        'pruned_old_timings': 0,
        'pruned_old_events': 0,
        'pruned_host_requests': 0,
        'pruned_python_executions': 0,
        'pruned_jobs': 0,
        'pruned_job_steps': 0,
        'pruned_timings': 0,
        'pruned_events': 0,
        'deduped_artifacts': 0,
        'pruned_orphan_blobs': 0,
        'pruned_data_files': 0,
        'pruned_data_bytes': 0,
        'data_dirs': {},
    }
    try:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        quiet_ops = sorted(QUIET_POLL_OPERATIONS)
        placeholders = ','.join('?' for _ in quiet_ops)
        inline_kinds = sorted(CAS_INLINE_KINDS)
        inline_ph = ','.join('?' for _ in inline_kinds)

        protected_ids: set[str] = set()
        if retain_days is not None and cutoff_epoch is not None and cutoff_iso is not None:
            protected_ids = _collect_protected_artifact_ids(db, tables, cutoff_epoch)
            summary['protected_artifacts'] = len(protected_ids)

            if 'artifacts' in tables:
                art_pred = _older_than_text_ts('created')
                cur = db.execute(f"SELECT id FROM artifacts WHERE {art_pred}", (cutoff_iso, cutoff_epoch))
                summary['old_artifacts'] = sum(1 for (aid,) in cur if aid not in protected_ids)

            if 'timings' in tables:
                active_ph = ','.join('?' for _ in _ACTIVE_TIMING_STATES)
                summary['old_timings'] = db.execute(
                    f"SELECT count(*) FROM timings WHERE {_older_than_text_ts('started')} AND state NOT IN ({active_ph})",
                    (cutoff_iso, cutoff_epoch, *_ACTIVE_TIMING_STATES),
                ).fetchone()[0]

            if 'event_log' in tables:
                summary['old_events'] = db.execute(
                    f"SELECT count(*) FROM event_log WHERE {_older_than_text_ts('time')}",
                    (cutoff_iso, cutoff_epoch),
                ).fetchone()[0]

            if 'host_requests' in tables:
                summary['old_host_requests'] = db.execute(
                    "SELECT count(*) FROM host_requests WHERE coalesce(json_extract(value,'$.time'), 0) < ? AND state != 'pending'",
                    (cutoff_epoch,),
                ).fetchone()[0]

            if 'python_executions' in tables:
                py_ph = ','.join('?' for _ in _TERMINAL_PYEXEC_STATES)
                summary['old_python_executions'] = db.execute(
                    f"SELECT count(*) FROM python_executions WHERE json_extract(value,'$.state') IN ({py_ph}) "
                    "AND coalesce(json_extract(value,'$.finished_at'), json_extract(value,'$.started_at'), json_extract(value,'$.submitted_at'), 0) < ?",
                    (*_TERMINAL_PYEXEC_STATES, cutoff_epoch),
                ).fetchone()[0]

            if 'jobs' in tables:
                job_ph = ','.join('?' for _ in _TERMINAL_JOB_STATES)
                summary['old_jobs'] = db.execute(
                    f"SELECT count(*) FROM jobs WHERE state IN ({job_ph}) "
                    "AND coalesce(json_extract(value,'$.finished_at'), json_extract(value,'$.started_at'), json_extract(value,'$.submitted_at'), 0) < ?",
                    (*_TERMINAL_JOB_STATES, cutoff_epoch),
                ).fetchone()[0]

        if prune_quiet_polls:
            if 'timings' in tables:
                if cutoff_iso is not None and cutoff_epoch is not None:
                    active_ph = ','.join('?' for _ in _ACTIVE_TIMING_STATES)
                    keep_filter = f"AND NOT ({_older_than_text_ts('started')} AND state NOT IN ({active_ph}))"
                    params = (*quiet_ops, cutoff_iso, cutoff_epoch, *_ACTIVE_TIMING_STATES)
                else:
                    keep_filter = ''
                    params = tuple(quiet_ops)
                summary['quiet_timing_rows'] = db.execute(
                    f"SELECT count(*) FROM timings WHERE state='completed' AND json_extract(value,'$.operation') IN ({placeholders}) {keep_filter}",
                    params,
                ).fetchone()[0]
            if 'event_log' in tables:
                if cutoff_iso is not None and cutoff_epoch is not None:
                    keep_filter = f"AND NOT ({_older_than_text_ts('time')})"
                    params = (*quiet_ops, cutoff_iso, cutoff_epoch)
                else:
                    keep_filter = ''
                    params = tuple(quiet_ops)
                summary['quiet_event_rows'] = db.execute(
                    f"SELECT count(*) FROM event_log WHERE event='request.completed' AND json_extract(value,'$.operation') IN ({placeholders}) {keep_filter}",
                    params,
                ).fetchone()[0]

        if dedup_artifacts and 'artifacts' in tables:
            existing_blobs = set()
            if 'artifact_blobs' in tables:
                existing_blobs = {r[0] for r in db.execute('SELECT digest FROM artifact_blobs')}
            seen_digests = set(existing_blobs)

            def _record_dedup_candidate(raw: str) -> None:
                if is_cas_envelope(raw):
                    return
                data = raw.encode('utf-8')
                compressed = zlib.compress(data, level=3)
                if len(compressed) + CAS_ENVELOPE_LEN >= len(data):
                    return
                digest = hashlib.sha256(data).hexdigest()
                summary['dedup_candidates'] += 1
                summary['dedup_raw_bytes'] += len(data)
                if digest not in seen_digests:
                    seen_digests.add(digest)
                    summary['dedup_new_blobs'] += 1
                    summary['dedup_compressed_bytes'] += len(compressed)

            if cutoff_iso is not None and cutoff_epoch is not None:
                art_pred = _older_than_text_ts('created')
                last_rowid = 0
                surviving_query = (
                    f"SELECT rowid, value FROM artifacts WHERE rowid > ? "
                    f"AND NOT ({art_pred}) "
                    f"AND kind NOT IN ({inline_ph}) "
                    f"AND (CASE WHEN ({art_pred}) THEN 0 ELSE length(CAST(value AS BLOB)) >= ? END) "
                    f"ORDER BY rowid LIMIT ?"
                )
                while True:
                    batch = db.execute(
                        surviving_query,
                        (last_rowid, cutoff_iso, cutoff_epoch, *inline_kinds, cutoff_iso, cutoff_epoch, CAS_THRESHOLD, batch_size),
                    ).fetchall()
                    if not batch:
                        break
                    for _rowid, raw in batch:
                        _record_dedup_candidate(raw)
                    last_rowid = batch[-1][0]

                if protected_ids:
                    prot_list = sorted(protected_ids)
                    for i in range(0, len(prot_list), 500):
                        chunk = prot_list[i:i + 500]
                        c_ph = ','.join('?' for _ in chunk)
                        prot_query = (
                            f"SELECT value FROM artifacts WHERE id IN ({c_ph}) "
                            f"AND ({art_pred}) AND kind NOT IN ({inline_ph}) "
                            f"AND length(CAST(value AS BLOB)) >= ?"
                        )
                        for (raw,) in db.execute(prot_query, (*chunk, cutoff_iso, cutoff_epoch, *inline_kinds, CAS_THRESHOLD)):
                            _record_dedup_candidate(raw)
            else:
                last_rowid = 0
                query = (
                    f"SELECT rowid, value FROM artifacts WHERE rowid > ? "
                    f"AND kind NOT IN ({inline_ph}) "
                    f"AND length(CAST(value AS BLOB)) >= ? "
                    f"ORDER BY rowid LIMIT ?"
                )
                while True:
                    batch = db.execute(query, (last_rowid, *inline_kinds, CAS_THRESHOLD, batch_size)).fetchall()
                    if not batch:
                        break
                    for _rowid, raw in batch:
                        _record_dedup_candidate(raw)
                    last_rowid = batch[-1][0]

        if not apply:
            if prune_data_dirs and cutoff_epoch is not None:
                files, total_bytes, per_dir = _process_data_dirs(path.parent, cutoff_epoch, apply=False)
                summary['pruned_data_files'] = files
                summary['pruned_data_bytes'] = total_bytes
                summary['data_dirs'] = per_dir
            summary['database_bytes_after'] = path.stat().st_size
            return summary

        db.execute('PRAGMA temp_store=MEMORY')
        try:
            db.execute('BEGIN EXCLUSIVE')
        except sqlite3.OperationalError as error:
            raise RuntimeError(
                'Refusing compaction: state.sqlite3 is locked by another process (stop the EXIAOR EDA service first).'
            ) from error

        try:
            if retain_days is not None and cutoff_epoch is not None and cutoff_iso is not None:
                db.execute('DROP TABLE IF EXISTS temp._protected_artifacts')
                db.execute('CREATE TEMP TABLE _protected_artifacts (id TEXT PRIMARY KEY)')
                if protected_ids:
                    db.executemany(
                        'INSERT OR IGNORE INTO temp._protected_artifacts VALUES (?)',
                        ((aid,) for aid in protected_ids),
                    )

                if 'artifacts' in tables:
                    cur = db.execute(
                        f"DELETE FROM artifacts WHERE {_older_than_text_ts('created')} "
                        "AND id NOT IN (SELECT id FROM temp._protected_artifacts)",
                        (cutoff_iso, cutoff_epoch),
                    )
                    summary['pruned_old_artifacts'] = max(0, cur.rowcount)

                if 'artifact_meta' in tables and 'artifacts' in tables:
                    cur = db.execute('DELETE FROM artifact_meta WHERE id NOT IN (SELECT id FROM artifacts)')
                    summary['pruned_artifact_meta'] = max(0, cur.rowcount)

                if 'response_artifacts' in tables and 'artifacts' in tables:
                    cur = db.execute('DELETE FROM response_artifacts WHERE artifact_id NOT IN (SELECT id FROM artifacts)')
                    summary['pruned_response_artifacts'] = max(0, cur.rowcount)

                if 'timings' in tables:
                    active_ph = ','.join('?' for _ in _ACTIVE_TIMING_STATES)
                    cur = db.execute(
                        f"DELETE FROM timings WHERE {_older_than_text_ts('started')} AND state NOT IN ({active_ph})",
                        (cutoff_iso, cutoff_epoch, *_ACTIVE_TIMING_STATES),
                    )
                    summary['pruned_old_timings'] = max(0, cur.rowcount)

                if 'event_log' in tables:
                    cur = db.execute(
                        f"DELETE FROM event_log WHERE {_older_than_text_ts('time')}",
                        (cutoff_iso, cutoff_epoch),
                    )
                    summary['pruned_old_events'] = max(0, cur.rowcount)

                if 'host_requests' in tables:
                    cur = db.execute(
                        "DELETE FROM host_requests WHERE coalesce(json_extract(value,'$.time'), 0) < ? AND state != 'pending'",
                        (cutoff_epoch,),
                    )
                    summary['pruned_host_requests'] = max(0, cur.rowcount)

                if 'python_executions' in tables:
                    py_ph = ','.join('?' for _ in _TERMINAL_PYEXEC_STATES)
                    cur = db.execute(
                        f"DELETE FROM python_executions WHERE json_extract(value,'$.state') IN ({py_ph}) "
                        "AND coalesce(json_extract(value,'$.finished_at'), json_extract(value,'$.started_at'), json_extract(value,'$.submitted_at'), 0) < ?",
                        (*_TERMINAL_PYEXEC_STATES, cutoff_epoch),
                    )
                    summary['pruned_python_executions'] = max(0, cur.rowcount)

                if 'jobs' in tables:
                    job_ph = ','.join('?' for _ in _TERMINAL_JOB_STATES)
                    cur = db.execute(
                        f"DELETE FROM jobs WHERE state IN ({job_ph}) "
                        "AND coalesce(json_extract(value,'$.finished_at'), json_extract(value,'$.started_at'), json_extract(value,'$.submitted_at'), 0) < ?",
                        (*_TERMINAL_JOB_STATES, cutoff_epoch),
                    )
                    summary['pruned_jobs'] = max(0, cur.rowcount)

                if 'job_steps' in tables and 'jobs' in tables:
                    cur = db.execute('DELETE FROM job_steps WHERE job_id NOT IN (SELECT id FROM jobs)')
                    summary['pruned_job_steps'] = max(0, cur.rowcount)

            if prune_quiet_polls:
                if 'timings' in tables:
                    cur = db.execute(
                        f"DELETE FROM timings WHERE state='completed' AND json_extract(value,'$.operation') IN ({placeholders})",
                        quiet_ops,
                    )
                    summary['pruned_timings'] = max(0, cur.rowcount)
                if 'event_log' in tables:
                    cur = db.execute(
                        f"DELETE FROM event_log WHERE event='request.completed' AND json_extract(value,'$.operation') IN ({placeholders})",
                        quiet_ops,
                    )
                    summary['pruned_events'] = max(0, cur.rowcount)

            if dedup_artifacts and 'artifacts' in tables:
                db.execute('''CREATE TABLE IF NOT EXISTS artifact_blobs (
                    digest TEXT PRIMARY KEY,
                    encoding TEXT NOT NULL,
                    raw_bytes INTEGER NOT NULL,
                    compressed_bytes INTEGER NOT NULL,
                    payload BLOB NOT NULL
                )''')
                tables.add('artifact_blobs')
                has_meta = 'artifact_meta' in tables
                last_rowid = 0
                batch_query = (
                    f"SELECT rowid, id, kind, created, value FROM artifacts "
                    f"WHERE rowid > ? AND kind NOT IN ({inline_ph}) "
                    f"AND length(CAST(value AS BLOB)) >= ? "
                    f"ORDER BY rowid LIMIT ?"
                )
                while True:
                    rows = db.execute(batch_query, (last_rowid, *inline_kinds, CAS_THRESHOLD, batch_size)).fetchall()
                    if not rows:
                        break
                    last_rowid = rows[-1][0]
                    blobs = []
                    updates = []
                    meta_updates = []
                    for _rowid, key, kind, created, raw in rows:
                        if is_cas_envelope(raw):
                            continue
                        data = raw.encode('utf-8')
                        compressed = zlib.compress(data, level=3)
                        if len(compressed) + CAS_ENVELOPE_LEN >= len(data):
                            continue
                        digest = hashlib.sha256(data).hexdigest()
                        blobs.append((digest, 'zlib', len(data), len(compressed), compressed))
                        updates.append((f'{CAS_PREFIX}{digest}{CAS_SUFFIX}', key))
                        if has_meta:
                            meta_updates.append((key, kind, created, len(data), digest))
                    if blobs:
                        db.executemany('INSERT OR IGNORE INTO artifact_blobs VALUES (?,?,?,?,?)', blobs)
                        db.executemany('UPDATE artifacts SET value=? WHERE id=?', updates)
                        if meta_updates:
                            db.executemany('INSERT OR IGNORE INTO artifact_meta VALUES (?,?,?,?,?)', meta_updates)
                        summary['deduped_artifacts'] += len(updates)

            if 'artifact_blobs' in tables and 'artifacts' in tables and (retain_days is not None or dedup_artifacts):
                cur = db.execute(f"DELETE FROM artifact_blobs WHERE digest NOT IN ({_cas_envelope_digest_sql('value')})")
                summary['pruned_orphan_blobs'] = max(0, cur.rowcount)

            db.execute('COMMIT')
        except BaseException:
            db.execute('ROLLBACK')
            raise

        if vacuum:
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            db.execute('VACUUM')
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')

        if prune_data_dirs and cutoff_epoch is not None:
            files, total_bytes, per_dir = _process_data_dirs(path.parent, cutoff_epoch, apply=True)
            summary['pruned_data_files'] = files
            summary['pruned_data_bytes'] = total_bytes
            summary['data_dirs'] = per_dir

        summary['database_bytes_after'] = path.stat().st_size
        return summary
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, required=True, help='Path to state.sqlite3')
    parser.add_argument('--apply', action='store_true', help='Apply compaction instead of read-only dry-run')
    parser.add_argument('--no-prune-quiet-polls', action='store_true', help='Keep completed dashboard.state/logs rows')
    parser.add_argument('--no-dedup-artifacts', action='store_true', help='Keep large inline artifact payloads')
    parser.add_argument('--retain-days', type=float, default=None, help='Retain only history within N days (plus protected refs)')
    parser.add_argument('--prune-data-dirs', action='store_true', help='Also prune expired files in backups/exports/visual/python-executions')
    parser.add_argument('--batch-size', type=int, default=200, help='Rows per streaming CAS compaction batch')
    parser.add_argument('--vacuum', action='store_true', help='Run VACUUM after --apply')
    args = parser.parse_args()
    result = compact_database(
        args.database,
        apply=args.apply,
        prune_quiet_polls=not args.no_prune_quiet_polls,
        dedup_artifacts=not args.no_dedup_artifacts,
        retain_days=args.retain_days,
        prune_data_dirs=args.prune_data_dirs,
        vacuum=args.vacuum,
        batch_size=args.batch_size,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
