"""Optional structured incident reports. Detached from logs and engineering data."""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

from . import incident_payload
from .usage_reporting import identity


_DB = 'incident-reports.sqlite3'
_MAX_PENDING = 48
_MAX_AUTO = 32
_MAX_PENDING_BYTES = 16 * 1024 * 1024
_MAX_BYTES = 4096
_MAX_CONTENT_BYTES = 2359296
_DAY = 86400
_LOCK = threading.Lock()
_WORKERS = {}
_PREVIEWS = {}


def _network_enabled():
    return os.getenv('EXIAOR_TELEMETRY') != '0'


def _grant(directory):
    grant = identity(directory)
    if not grant:
        raise ValueError('请先确认使用统计授权。')
    return grant


@contextmanager
def _transaction(directory, grant):
    """Short cross-process transactions only. A network request never holds the DB lock."""
    with closing(sqlite3.connect(directory / _DB, timeout=.5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA secure_delete=ON')
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS permission (owner TEXT PRIMARY KEY, auto BLOB)')
        db.execute('''CREATE TABLE IF NOT EXISTS reports (
            id TEXT PRIMARY KEY, source TEXT, signature BLOB, body BLOB, fingerprint BLOB, created INTEGER,
            state TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0, due REAL DEFAULT 0,
            leased INTEGER NOT NULL DEFAULT 0)''')
        if grant is not None and _grant(directory) != grant:
            raise ValueError('授权已变更。')
        owner = hashlib.sha256(grant.encode('ascii')).hexdigest() if grant else None
        if not owner or not db.execute('SELECT 1 FROM permission WHERE owner=?', (owner,)).fetchone():
            db.execute('DELETE FROM reports')
            db.execute('DELETE FROM permission')
            if owner:
                db.execute('INSERT INTO permission VALUES (?,NULL)', (owner,))
        cutoff = (int(time.time()) // _DAY - 6) * _DAY
        db.execute('DELETE FROM reports WHERE created < ?', (cutoff,))
        db.execute("""DELETE FROM reports WHERE rowid IN (
            SELECT rowid FROM reports WHERE state!='pending' ORDER BY rowid DESC LIMIT -1 OFFSET 48)""")
        yield db
        if grant is not None and _grant(directory) != grant:
            raise ValueError('授权已变更。')


def _auto(db, grant):
    row = db.execute('SELECT auto FROM permission').fetchone()
    return bool(row and type(row['auto']) is bytes
                and hmac.compare_digest(row['auto'], _signature(grant, b'auto-reporting:v1')))


def status(directory, *, report_id=''):
    result = dict(auto=False, pending=0, last_id='', last_state='idle')
    try:
        directory = Path(directory)
        grant = _grant(directory)
        if (directory / _DB).exists():
            with _transaction(directory, grant) as db:
                result['auto'] = _auto(db, grant)
                result['pending'] = db.execute("SELECT COUNT(*) FROM reports WHERE state='pending'").fetchone()[0]
                if report_id:
                    latest = db.execute('SELECT id,state FROM reports WHERE id=?', (report_id,)).fetchone()
                else:
                    latest = db.execute('SELECT id,state FROM reports ORDER BY rowid DESC LIMIT 1').fetchone()
                if (latest and latest['state'] in ('pending', 'sent', 'rejected')
                        and type(latest['id']) is str and re.fullmatch('[0-9a-f]{32}', latest['id'])):
                    result.update(last_id=latest['id'], last_state=latest['state'])
        if not _network_enabled():
            result['last_state'] = 'disabled'
    except (OSError, sqlite3.Error, ValueError):
        result['last_state'] = 'disabled'
    return result


def set_auto(directory, enabled):
    if type(enabled) is not bool:
        raise ValueError('请选择是否自动上报。')
    try:
        grant = _grant(directory)
        with _transaction(Path(directory), grant) as db:
            marker = _signature(grant, b'auto-reporting:v1') if enabled else None
            db.execute('UPDATE permission SET auto=?', (marker,))
            if not enabled:
                db.execute("DELETE FROM reports WHERE source='auto' AND state='pending'")
    except (OSError, sqlite3.Error):
        raise ValueError('无法保存自动上报设置。') from None


def clear(directory):
    try:
        with _transaction(Path(directory), _grant(directory)) as db:
            db.execute("DELETE FROM reports WHERE state='pending'")
    except (OSError, sqlite3.Error):
        raise ValueError('无法清空待发报告。') from None


def revoke(directory):
    """Forget the independent opt-in, all receipts, pending reports and open previews."""
    directory = Path(directory)
    with _LOCK:
        for key in [key for key in _PREVIEWS if key[0] == directory]:
            del _PREVIEWS[key]
        if directory in _WORKERS:
            _WORKERS[directory].set()
    try:
        if (directory / _DB).exists():
            with _transaction(directory, None):
                pass
    except (OSError, sqlite3.Error):
        # The revoked usage grant also prevents reading this queue under any new grant.
        pass


def _encode(payload):
    data = json.dumps(payload, ensure_ascii=True, sort_keys=True, allow_nan=False, separators=(',', ':')).encode('ascii')
    manual_content = type(payload) is dict and payload.get('schema') in (2, 3) and payload.get('source') == 'manual'
    if len(data) > (_MAX_CONTENT_BYTES if manual_content else _MAX_BYTES):
        raise ValueError('报告过大。')
    return data


def _signature(grant, body):
    return hmac.digest(grant.encode('ascii'), body, 'sha256')


def preview(directory, component, area, *, kind='unexpected', code='unknown', impact='normal', frequency='once',
            steps=(), operation='unknown', connected=None, runtime='', shell='', content=None, diagnostic=None):
    directory = Path(directory)
    grant = _grant(directory)
    try:
        report = incident_payload.manual(directory, component, area, kind=kind, code=code, impact=impact,
                                         frequency=frequency, steps=steps, operation=operation,
                                         connected=connected, runtime=runtime, shell=shell, content=content, diagnostic=diagnostic)
    except OSError:
        raise ValueError('无法生成设备摘要。') from None
    # Only a previously reviewed, unmodified report can be submitted, once, under the same grant.
    signature = _signature(grant, _encode(report))
    with _LOCK:
        if len(_PREVIEWS) >= 64:
            del _PREVIEWS[next(iter(_PREVIEWS))]
        _PREVIEWS[directory, report['report_id']] = signature
    return report


def _enqueue(db, grant, report, body):
    now = int(time.time())
    auto = report['source'] == 'auto'
    fingerprint = None
    if auto:
        grouping = {k: report[k] for k in ('component', 'area', 'kind', 'operation', 'code', 'exception', 'frames')}
        fingerprint = hashlib.sha256(_encode(grouping)).digest()
        if db.execute('SELECT 1 FROM reports WHERE fingerprint=? AND created > ?', (fingerprint, now - 600)).fetchone():
            return False
    total, automatic, pending_bytes = db.execute(
        """SELECT COUNT(*), COUNT(CASE WHEN source='auto' THEN 1 END), COALESCE(SUM(length(body)), 0)
           FROM reports WHERE state='pending'"""
    ).fetchone()
    if total >= _MAX_PENDING or (auto and automatic >= _MAX_AUTO) or pending_bytes + len(body) > _MAX_PENDING_BYTES:
        raise ValueError('待发报告已满，请稍后再试或清空待发队列。')
    db.execute('INSERT INTO reports(id,source,signature,body,fingerprint,created) VALUES (?,?,?,?,?,?)',
               (report['report_id'], report['source'], _signature(grant, body), body, fingerprint, now))
    return True


def submit(directory, payload):
    directory = Path(directory)
    grant = _grant(directory)
    try:
        body = _encode(payload)
        report = json.loads(body)
        if not incident_payload.valid(directory, report) or report['source'] != 'manual':
            raise ValueError('请先预览本次报告。')
        key = directory, report['report_id']
        with _LOCK:
            signed = _PREVIEWS.get(key)
        if not signed or not hmac.compare_digest(signed, _signature(grant, body)):
            raise ValueError('报告或授权已变更，请重新预览。')
        with _transaction(directory, grant) as db:
            _enqueue(db, grant, report, body)
        with _LOCK:
            _PREVIEWS.pop(key, None)
    except (OSError, sqlite3.Error, TypeError, RecursionError):
        raise ValueError('无法保存报告，请检查本地配置后重新预览。') from None
    retry(directory)
    return report['report_id']


def capture(directory, component, area, error=None, *, kind='failure', code=None, duration_ms=None,
            connected=None, runtime='', shell='', operation='unknown'):
    """Persist before returning, even from a crash handler. Only the worker can send."""
    try:
        directory = Path(directory)
        if not _network_enabled() or not (directory / _DB).exists():
            return
        grant = _grant(directory)
        with _transaction(directory, grant) as db:
            if not _auto(db, grant):
                return
        report = incident_payload.automatic(directory, component, area, error, kind=kind, code=code,
                                             duration_ms=duration_ms, connected=connected, runtime=runtime,
                                             shell=shell, operation=operation)
        with _transaction(directory, grant) as db:
            if not _auto(db, grant) or not _enqueue(db, grant, report, _encode(report)):
                return
        retry(directory)
    except Exception:
        pass  # Incident reporting must never replace or re-raise the original failure.


def _send(body):
    if not _network_enabled():
        return 0
    connection = http.client.HTTPSConnection('onexs.xyz', timeout=15 if len(body) > _MAX_BYTES else 5)
    try:
        connection.request('POST', '/api/v1/eda-telemetry/reports', body,
                           {'Content-Type': 'application/json', 'User-Agent': 'exiaor-eda-mcp'})
        return connection.getresponse().status
    finally:
        connection.close()


def _claim(db, now):
    report = db.execute(
        """SELECT id, source, due, attempts, signature, CASE WHEN length(body) <= ? THEN body END AS body
           FROM reports WHERE state='pending' ORDER BY due,rowid LIMIT 1""", (_MAX_CONTENT_BYTES,)
    ).fetchone()
    if report is None:
        return None, None
    if report['due'] > now:
        return None, min(report['due'] - now, 60)
    # Lease survives a process crash. A lost HTTP response retries the same report ID.
    db.execute('UPDATE reports SET due=?, leased=1, attempts=attempts+1 WHERE id=?', (now + 60, report['id']))
    return report, 0


def _valid(directory, report, grant):
    body = report['body']
    if (type(body) is not bytes or len(body) > _MAX_CONTENT_BYTES or type(report['signature']) is not bytes
            or not hmac.compare_digest(_signature(grant, body), report['signature'])):
        return False
    try:
        payload = json.loads(body)
        return (incident_payload.valid(directory, payload) and payload['report_id'] == report['id']
                and payload['source'] == report['source'] and _encode(payload) == body)
    except (ValueError, RecursionError):
        return False


def _deliver(directory, grant):
    if not _network_enabled():
        return None
    with _transaction(directory, grant) as db:
        report, delay = _claim(db, time.time())
    if report is None:
        return delay
    key = report['id']
    state = 'rejected'
    if _valid(directory, report, grant):
        with _transaction(directory, grant) as db:
            if not db.execute("SELECT 1 FROM reports WHERE id=? AND state='pending'", (key,)).fetchone():
                return 0
            if report['source'] == 'auto' and not _auto(db, grant):
                return 0
        if not _network_enabled() or identity(directory) != grant:
            return None
        try:
            status_code = _send(report['body'])
        except (OSError, http.client.HTTPException):
            status_code = 0
        if status_code == 204:
            state = 'sent'
        elif status_code in (0, 408, 425, 429) or status_code >= 500:
            state = 'pending'
    with _transaction(directory, grant) as db:
        if state == 'pending':
            delay = min(6 * 3600, 60 * (2 ** min(9, report['attempts'])))
            db.execute("UPDATE reports SET due=?,leased=0 WHERE id=? AND state='pending'", (time.time() + delay, key))
        else:
            db.execute("UPDATE reports SET state=?,leased=0,body=NULL,signature=NULL WHERE id=? AND state='pending'", (state, key))
    return 0


def _consume(directory, grant, wake):
    try:
        while _network_enabled() and identity(directory) == grant:
            wake.clear()
            delay = _deliver(directory, grant)
            if delay is None:
                break
            if delay:
                wake.wait(delay)
    except Exception:
        pass  # A busy or unavailable local store must not trigger another incident.
    finally:
        with _LOCK:
            _WORKERS.pop(directory, None)
            restart = wake.is_set()
        if restart:
            retry(directory)


def retry(directory, *, force=False):
    """Wake one asynchronous sender per profile, including after a restart."""
    try:
        directory = Path(directory)
        if not _network_enabled() or not (directory / _DB).exists():
            return
        grant = _grant(directory)
        if force is True:
            with _transaction(directory, grant) as db:
                db.execute("UPDATE reports SET due=0 WHERE state='pending' AND leased=0")
        with _LOCK:
            if directory in _WORKERS:
                _WORKERS[directory].set()
                return
            wake = _WORKERS[directory] = threading.Event()
            worker = threading.Thread(target=_consume, args=(directory, grant, wake),
                                      daemon=True, name='incident-reports')
            try:
                worker.start()
            except RuntimeError:
                del _WORKERS[directory]
    except (OSError, ValueError, sqlite3.Error):
        if force:
            raise ValueError("暂时无法重试。") from None
