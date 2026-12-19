from collections import OrderedDict, deque
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from uuid import uuid4
import zlib


# Persisted SQLite envelope. Its exact bytes are part of stored content addresses.
CAS_PREFIX = '{"$otool_blob":"'
CAS_SUFFIX = '"}'
CAS_ENVELOPE_LEN = 82  # len(CAS_PREFIX) + 64 + len(CAS_SUFFIX)
CAS_THRESHOLD = 4096
CAS_INLINE_KINDS = frozenset({'board-lab-mirror', 'board-lab-candidate', 'job-input', 'lab-fixture'})


def register_sqlite_functions(db: sqlite3.Connection) -> None:
    def _inflate(payload):
        if payload is None:
            return None
        return zlib.decompress(payload).decode('utf-8')

    db.create_function('exiaor_eda_mcp_inflate', 1, _inflate, deterministic=True)


def is_cas_envelope(raw: str) -> bool:
    return (isinstance(raw, str) and len(raw) == CAS_ENVELOPE_LEN
            and raw.startswith(CAS_PREFIX) and raw.endswith(CAS_SUFFIX))


def cas_digest(raw: str) -> str | None:
    if is_cas_envelope(raw):
        return raw[len(CAS_PREFIX):len(CAS_PREFIX) + 64]
    return None


def resolved_value_sql(column: str = 'value') -> str:
    prefix_len = len(CAS_PREFIX)
    suffix_len = len(CAS_SUFFIX)
    suffix_pos = CAS_ENVELOPE_LEN - suffix_len + 1
    digest_pos = prefix_len + 1
    return (
        f"CASE WHEN length({column})={CAS_ENVELOPE_LEN} "
        f"AND substr({column},1,{prefix_len})='{CAS_PREFIX}' "
        f"AND substr({column},{suffix_pos},{suffix_len})='{CAS_SUFFIX}' "
        f"THEN coalesce(exiaor_eda_mcp_inflate((SELECT payload FROM artifact_blobs WHERE digest=substr({column},{digest_pos},64))), {column}) "
        f"ELSE {column} END"
    )


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def fingerprint(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


class Store:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.redactions = ()
        self.db = sqlite3.connect(directory / 'state.sqlite3')
        register_sqlite_functions(self.db)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('CREATE TABLE IF NOT EXISTS artifacts (id TEXT PRIMARY KEY, kind TEXT, created TEXT, value TEXT)')
        self.db.execute('''CREATE TABLE IF NOT EXISTS artifact_blobs (
            digest TEXT PRIMARY KEY,
            encoding TEXT NOT NULL,
            raw_bytes INTEGER NOT NULL,
            compressed_bytes INTEGER NOT NULL,
            payload BLOB NOT NULL
        )''')
        self.db.execute('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, state TEXT, value TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS host_blocks (id TEXT PRIMARY KEY, state TEXT, value TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS library_runs (plan_id TEXT PRIMARY KEY, value TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS operation_receipts (id TEXT PRIMARY KEY, value TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS library_preferences (key TEXT PRIMARY KEY, value TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS artifact_meta (id TEXT PRIMARY KEY, kind TEXT, created TEXT, bytes INTEGER, digest TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS response_artifacts (digest TEXT PRIMARY KEY, artifact_id TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS job_steps (job_id TEXT, position INTEGER, state TEXT, value TEXT, PRIMARY KEY(job_id,position))')
        self.db.execute('CREATE TABLE IF NOT EXISTS timings (id TEXT PRIMARY KEY, trace_id TEXT, job_id TEXT, stage TEXT, started TEXT, state TEXT, value TEXT)')
        self.db.execute('CREATE INDEX IF NOT EXISTS timing_job ON timings(job_id)')
        self.db.execute('CREATE INDEX IF NOT EXISTS timing_trace ON timings(trace_id)')
        self.db.execute('CREATE INDEX IF NOT EXISTS timing_stage_started ON timings(stage,started,id)')
        self.db.execute('CREATE INDEX IF NOT EXISTS timing_state ON timings(state)')
        self.db.execute('CREATE TABLE IF NOT EXISTS event_log (id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT, level TEXT, event TEXT, value TEXT)')
        self.db.execute('CREATE INDEX IF NOT EXISTS event_log_time ON event_log(time,id)')
        self.db.execute('CREATE INDEX IF NOT EXISTS artifact_meta_created ON artifact_meta(created)')
        self.db.execute('CREATE TABLE IF NOT EXISTS workbench_proposals (id TEXT PRIMARY KEY, state TEXT, created TEXT, value TEXT)')
        self.db.commit()
        self._module_schemas: set[str] = set()
        self.logs = deque(maxlen=500)
        # Artifacts are immutable. Cache counts, never decoded snapshot contents.
        self._array_lengths = OrderedDict()

    def ensure_module_schema(self, module_key: str, ddl_fn) -> None:
        if module_key in self._module_schemas:
            return
        ddl_fn(self.db)
        self._module_schemas.add(module_key)

    def save(self, kind: str, value: dict) -> str:
        return self.save_serialized(kind, json.dumps(value, ensure_ascii=False))

    def save_serialized(self, kind, raw):
        return self.save_serialized_batch(kind, [raw])[0]

    def save_serialized_batch(self, kind, payloads):
        created = now()
        blobs = []
        entries = []
        metadata = []
        use_cas = kind not in CAS_INLINE_KINDS
        for raw in payloads:
            key = uuid4().hex
            data = raw.encode('utf-8')
            digest = hashlib.sha256(data).hexdigest()
            stored = raw
            if use_cas and len(data) >= CAS_THRESHOLD:
                compressed = zlib.compress(data, level=3)
                if len(compressed) + CAS_ENVELOPE_LEN < len(data):
                    blobs.append((digest, 'zlib', len(data), len(compressed), compressed))
                    stored = f'{CAS_PREFIX}{digest}{CAS_SUFFIX}'
            entries.append((key, kind, created, stored))
            metadata.append((key, kind, created, len(data), digest))
        with self.db:
            if blobs:
                self.db.executemany('INSERT OR IGNORE INTO artifact_blobs VALUES (?,?,?,?,?)', blobs)
            self.db.executemany('INSERT INTO artifacts VALUES (?,?,?,?)', entries)
            self.db.executemany('INSERT INTO artifact_meta VALUES (?,?,?,?,?)', metadata)
        return [row[0] for row in entries]

    def timing(self, value):
        from .log_records import metadata
        value = metadata(value, self.redactions)
        self.db.execute('''INSERT INTO timings(id,trace_id,job_id,stage,started,state,value) VALUES (?,?,?,?,?,?,?)
                          ON CONFLICT(id) DO UPDATE SET trace_id=excluded.trace_id,job_id=excluded.job_id,
                          stage=excluded.stage,state=excluded.state,value=json_set(excluded.value,'$.started',timings.started)''',
                        (value['id'], value['trace_id'], value.get('job_id'), value['stage'], value['started'],
                         value['state'], json.dumps(value, ensure_ascii=False)))
        self.db.commit()

    def job_step(self, job_id, position, value):
        self.db.execute('INSERT OR REPLACE INTO job_steps VALUES (?,?,?,?)',
                        (job_id, position, value['state'], json.dumps(value, ensure_ascii=False)))
        self.db.commit()

    def job_steps(self, job_id):
        self.job(job_id)  # Distinguish an unknown job from one without a sequence.
        rows = self.db.execute('SELECT position,state,value FROM job_steps WHERE job_id=? ORDER BY position', (job_id,)).fetchall()
        return {'job_id': job_id, 'items': [{**json.loads(value), 'position': position, 'state': state}
                                           for position, state, value in rows]}

    @staticmethod
    def _storage_usage_from_db(directory: Path, db: sqlite3.Connection) -> dict:
        count = db.execute('SELECT count(*) FROM artifacts').fetchone()[0]
        indexed, size = db.execute('SELECT count(*),coalesce(sum(bytes),0) FROM artifact_meta').fetchone()
        kinds = db.execute('SELECT kind,count(*),sum(bytes) FROM artifact_meta GROUP BY kind ORDER BY sum(bytes) DESC').fetchall()
        days = db.execute('SELECT substr(created,1,10),count(*),sum(bytes) FROM artifact_meta GROUP BY 1 ORDER BY 1 DESC LIMIT 30').fetchall()
        duplicates = db.execute('SELECT coalesce(sum(bytes*(n-1)),0) FROM (SELECT digest,max(bytes) AS bytes,count(*) AS n FROM artifact_meta GROUP BY digest HAVING count(*)>1)').fetchone()[0]
        files = {name: (directory / name).stat().st_size if (directory / name).exists() else 0
                 for name in ('state.sqlite3', 'state.sqlite3-wal', 'state.sqlite3-shm')}
        cas_unique_blobs, cas_stored_bytes, cas_unique_raw_bytes = db.execute(
            'SELECT count(*),coalesce(sum(compressed_bytes),0),coalesce(sum(raw_bytes),0) FROM artifact_blobs'
        ).fetchone()
        return {'files': files, 'artifacts': count, 'indexed_artifacts': indexed, 'unindexed_legacy_artifacts': count-indexed,
                'indexed_payload_bytes': size, 'exact_duplicate_payload_bytes': duplicates,
                'cas_unique_blobs': cas_unique_blobs, 'cas_stored_bytes': cas_stored_bytes,
                'cas_unique_raw_bytes': cas_unique_raw_bytes,
                'cas_unique_saved_bytes': max(0, cas_unique_raw_bytes - cas_stored_bytes),
                'by_kind': [{'kind': k, 'count': n, 'bytes': b} for k, n, b in kinds],
                'daily_utc': [{'day': day, 'count': n, 'bytes': b} for day, n, b in days],
                'timing_rows': db.execute('SELECT count(*) FROM timings').fetchone()[0],
                'event_log_rows': db.execute('SELECT count(*) FROM event_log').fetchone()[0],
                'response_dedup_entries': db.execute('SELECT count(*) FROM response_artifacts').fetchone()[0],
                'scope': 'Fast metadata for new artifacts and CAS blobs only; audit_runtime.py can scan legacy payloads read-only. No records are deleted or compacted.'}

    def storage_usage(self):
        return self._storage_usage_from_db(self.directory, self.db)

    def storage_usage_readonly(self):
        db = sqlite3.connect((self.directory / 'state.sqlite3').as_uri() + '?mode=ro', uri=True)
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        try:
            return self._storage_usage_from_db(self.directory, db)
        finally:
            db.rollback()
            db.close()

    def get(self, key: str, *, kind=None) -> dict:
        row = self.db.execute('SELECT value,kind FROM artifacts WHERE id=?', (key,)).fetchone()
        if row is None:
            raise ValueError(f'Unknown artifact: {key}')
        if kind is not None and row[1] != kind:
            raise ValueError(f'Artifact kind differs from {kind}: {key}')
        raw = row[0]
        digest = cas_digest(raw)
        if digest is not None:
            blob = self.db.execute('SELECT payload FROM artifact_blobs WHERE digest=?', (digest,)).fetchone()
            if blob is not None:
                raw = zlib.decompress(blob[0]).decode('utf-8')
        return json.loads(raw)

    def library_run(self, plan_id, value=None):
        if value is not None:
            previous=self.db.execute('SELECT value FROM library_runs WHERE plan_id=?',(plan_id,)).fetchone()
            if previous:
                dispatches=json.loads(previous[0]).get('native_dispatches')
                if dispatches:
                    # A native dispatch journals before awaiting its RPC. The
                    # outer workflow may still hold an earlier receipt object;
                    # its next stage must never erase an uncertain write.
                    value['native_dispatches']={**dispatches,**value.get('native_dispatches',{})}
            self.db.execute('INSERT OR REPLACE INTO library_runs VALUES (?,?)', (plan_id, json.dumps(value, ensure_ascii=False)))
            self.db.commit()
        row = self.db.execute('SELECT value FROM library_runs WHERE plan_id=?', (plan_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def operation_receipt(self, key, value=None):
        if value is not None:
            self.db.execute('INSERT OR REPLACE INTO operation_receipts VALUES (?,?)', (key, json.dumps(value, ensure_ascii=False)))
            self.db.commit()
        row = self.db.execute('SELECT value FROM operation_receipts WHERE id=?', (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def library_preference(self, key, value=None):
        if value is not None:
            self.db.execute('INSERT OR REPLACE INTO library_preferences VALUES (?,?)', (key, json.dumps(value, ensure_ascii=False)))
            self.db.commit()
        row = self.db.execute('SELECT value FROM library_preferences WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def read(self, key: str, section: str = '', offset: int = 0, limit: int = 50):
        """Project and page immutable JSON in SQLite without decoding a whole snapshot.

        SQLite still scans the stored JSON; only the selected section/page crosses
        into Python. Existing databases need no migration or duplicate artifact data.
        """
        offset, limit = max(0, offset), max(1, min(limit, 200))
        resolved = resolved_value_sql('value')
        cache_key = (key, section)
        cached_length = self._array_lengths.get(cache_key)
        if cached_length is None:
            root = self.db.execute(
                f'WITH src AS (SELECT {resolved} AS value FROM artifacts WHERE id=?) '
                'SELECT CASE WHEN json_valid(value) THEN json_type(value) END FROM src',
                (key,)).fetchone()
            if root is None:
                raise ValueError(f'Unknown artifact: {key}')
            if root[0] is None:
                # json.dumps also permits NaN/Infinity. Preserve Python's existing
                # interpretation rather than SQLite's JSON5 conversion of NaN to null.
                value = self.get(key)
                if section:
                    value = value[section]
                return self._page(value, offset, limit)
            if section and root[0] != 'object':
                raise TypeError('Artifact sections require an object')
            if not section and root[0] != 'array':
                return self.get(key)
        if section:
            # Bind the literal member key instead of constructing a JSON path;
            # dots, brackets, quotes and Unicode in section names remain literal.
            target = f'''SELECT member.type AS type,
                        CASE WHEN member.type='integer' AND typeof(member.value)='real'
                             THEN member.json -> member.fullkey ELSE member.value END AS value
                        FROM (SELECT {resolved} AS value FROM artifacts WHERE id=?) AS src,
                             json_each(src.value) AS member
                        WHERE member.key=?'''
            parameters = (key, section)
        else:
            target = f"SELECT 'array' AS type, {resolved} AS value FROM artifacts WHERE id=?"
            parameters = (key,)
        if cached_length is None:
            selected = self.db.execute(
                f'''WITH target AS ({target})
                    SELECT type, CASE WHEN type='array' THEN json_array_length(value) ELSE value END
                    FROM target''', parameters).fetchone()
            if selected is None:
                raise KeyError(section)
            kind, value = selected
            if kind != 'array':
                return self._decode(kind, value)
            self._array_lengths[cache_key] = value
            if len(self._array_lengths) > 128:
                self._array_lengths.popitem(last=False)
        else:
            value = cached_length
            self._array_lengths.move_to_end(cache_key)
        if offset >= value:
            return {'total': value, 'items': []}
        rows = self.db.execute(
            f'''WITH target AS ({target})
                SELECT item.type,
                       CASE WHEN item.type='integer' AND typeof(item.value)='real'
                            THEN item.json -> item.fullkey ELSE item.value END
                FROM target, json_each(target.value) AS item LIMIT ? OFFSET ?''',
            (*parameters, limit, offset)).fetchall()
        return {'total': value, 'items': [self._decode(kind, item) for kind, item in rows]}

    @staticmethod
    def _decode(kind, value):
        if kind in ('object', 'array'):
            return json.loads(value)
        if kind in ('true', 'false'):
            return kind == 'true'
        if kind == 'integer' and isinstance(value, str):
            return int(value)
        return value

    @staticmethod
    def _page(value, offset, limit):
        if isinstance(value, list):
            return {'total': len(value), 'items': value[offset:offset + limit]}
        return value

    def job(self, key: str, value: dict | None = None) -> dict:
        if value is not None:
            self.db.execute('INSERT OR REPLACE INTO jobs VALUES (?,?,?)', (key, value['state'], json.dumps(value, ensure_ascii=False)))
            self.db.commit()
        row = self.db.execute('SELECT value FROM jobs WHERE id=?', (key,)).fetchone()
        if row is None:
            raise ValueError(f'Unknown job: {key}')
        return json.loads(row[0])

    def log(self, event: str, **fields):
        from .log_records import metadata, OBSERVERS
        row = metadata({'time': now(), 'event': event, **fields}, self.redactions)
        row['level'] = 'error' if any(k in event for k in ('failed','timeout','rejected')) else 'warning' if 'disconnected' in event else 'info'
        row['observer'] = fields.get('operation') in OBSERVERS and row['level']!='error'
        self.logs.append(row)
        self.db.execute('INSERT INTO event_log(time,level,event,value) VALUES (?,?,?,?)',
                        (row['time'], row['level'], str(event)[:160], json.dumps(row,ensure_ascii=False)))
        self.db.commit()

    def host_block(self, key, value):
        self.db.execute('INSERT OR REPLACE INTO host_blocks VALUES (?,?,?)', (key, 'blocked', json.dumps(value, ensure_ascii=False)))
        self.db.commit()

    def host_blocks(self):
        return [json.loads(row[0]) for row in self.db.execute("SELECT value FROM host_blocks WHERE state='blocked'")]

    def resolve_host_block(self, key, resolution):
        row = self.db.execute("SELECT value FROM host_blocks WHERE id=? AND state='blocked'", (key,)).fetchone()
        if row is None:
            return
        value = {**json.loads(row[0]), 'resolution': resolution, 'resolved_at': now()}
        self.db.execute("UPDATE host_blocks SET state='resolved',value=? WHERE id=?", (json.dumps(value, ensure_ascii=False), key))
        self.db.commit()

    def workbench_proposal(self, proposal_id: str, value: dict | None = None) -> dict | None:
        """Persist or read a human-approval workbench proposal record."""
        if value is not None:
            created = str(value.get('created_at') or now())
            state = str(value.get('state') or 'pending')
            self.db.execute('INSERT OR REPLACE INTO workbench_proposals VALUES (?,?,?,?)',
                            (proposal_id, state, created, json.dumps(value, ensure_ascii=False)))
            self.db.commit()
        row = self.db.execute('SELECT value FROM workbench_proposals WHERE id=?', (proposal_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def workbench_proposals(self, state: str | None = None, limit: int = 30) -> list[dict]:
        """List stored workbench proposals, newest first."""
        limit = max(1, min(int(limit), 200))
        if state is None:
            rows = self.db.execute('SELECT value FROM workbench_proposals ORDER BY rowid DESC LIMIT ?', (limit,)).fetchall()
        else:
            rows = self.db.execute('SELECT value FROM workbench_proposals WHERE state=? ORDER BY rowid DESC LIMIT ?',
                                   (state, limit)).fetchall()
        return [json.loads(row[0]) for row in rows]
