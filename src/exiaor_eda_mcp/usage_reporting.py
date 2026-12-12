"""Permission-gated, bounded product metrics, independent from local diagnostic traces."""
from __future__ import annotations

import hashlib
import http.client
import json
import os
from pathlib import Path
import queue
import re
import secrets
import sys
import threading
import time
from datetime import datetime, timezone

from . import __version__

REVISION = re.compile(r'(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}')
COMPONENTS = ('backend', 'desktop', 'plugin')
CONSENT = 'usage-consent-v2'
EVENTS = ('active', 'download', 'failure', 'use')
_LOCK = threading.Lock()
_JOBS = queue.Queue(maxsize=32)
_WORKER = None
_RECENT = {}


def identity(directory):
    try:
        value = (Path(directory) / CONSENT).read_text(encoding='ascii')
        if re.fullmatch('[a-f0-9]{32}', value):
            return value
    except (ValueError, OSError):
        pass
    return None


def consent(directory, enabled):
    directory = Path(directory)
    path = directory / CONSENT
    directory.mkdir(parents=True, exist_ok=True)
    value = (identity(directory) or secrets.token_hex(16)) if enabled else 'off'
    temporary = directory / (CONSENT + '-' + secrets.token_hex(6))
    try:
        temporary.write_text(value, encoding='ascii')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    from .usage_identity import identifiers
    identifiers.cache_clear()
    (directory / 'usage-consent-v1').unlink(missing_ok=True)
    if not enabled:
        from .incident_reporting import revoke
        revoke(directory)
        (directory / 'usage-upgrade.json').unlink(missing_ok=True)
        for component in COMPONENTS:
            (directory / f'usage-{component}.json').unlink(missing_ok=True)
        (directory / 'usage-device-fallback').unlink(missing_ok=True)
    with _LOCK:
        _RECENT.clear()


def _send(event):
    connection = http.client.HTTPSConnection('onexs.xyz', timeout=5)
    try:
        connection.request('POST', '/api/v2/eda-telemetry/events', json.dumps(event),
                           {'Content-Type': 'application/json', 'User-Agent': 'exiaor-eda-mcp'})
        return connection.getresponse().status == 204
    finally:
        connection.close()


def _process(directory, component, revision, activity, ident):
    if not ident or identity(directory) != ident:
        return
    from .usage_identity import identifiers
    device, instance = identifiers(directory)
    state_path = Path(directory) / f'usage-{component}.json'
    try:
        state = json.loads(state_path.read_text('ascii'))
        if not isinstance(state, dict) or state.get('owner') != ident:
            state = {}
    except (OSError, ValueError):
        state = {}
    previous = state.get('version')
    if not previous:
        try:
            source = json.loads((Path(directory) / 'usage-upgrade.json').read_text('ascii'))
            if source['owner'] == ident and source['target'] == revision:
                previous = source['versions'].get(component)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    if not isinstance(previous, str) or not REVISION.fullmatch(previous):
        previous = ''
    day = datetime.now(timezone.utc).date().isoformat()
    platform = {'win32':'windows', 'darwin':'macos', 'linux':'linux'}.get(sys.platform, 'other')
    kinds = []
    if previous and tuple(map(int, revision.split('.'))) > tuple(map(int, previous.split('.'))):
        kinds.append('upgrade')
    elif not previous or state.get('instance') != instance:
        kinds.append('install')
    if state.get('day') != day or previous != revision or state.get('instance') != instance:
        kinds.append('active')
    if activity != 'active' and state.get(activity) != day:
        kinds.append(activity)
    if not kinds:
        return
    # A failed handoff must not claim activation or overwrite a newer owner's state.
    if activity == 'failure':
        kinds = ['failure']
    for kind in kinds:
        if identity(directory) != ident:
            return
        # Retried deliveries keep the same ID. No document IDs, user names or error text.
        lifecycle = kind in ('install', 'upgrade')
        key = (device, instance, component, revision, 'activation' if lifecycle else kind, '' if lifecycle else day)
        event = dict(schema=2, device=device, event_id=hashlib.sha256('|'.join(key).encode()).hexdigest()[:32],
                     installation=instance, day=day, component=component, version=revision, platform=platform,
                     kind=kind, previous=previous if kind == 'upgrade' else '')
        if not _send(event):
            return
    if activity != 'failure' and identity(directory) == ident:
        updated = {k: day for k in EVENTS if state.get(k) == day}
        updated.update(owner=ident, instance=instance, version=revision, day=day)
        updated[activity] = day
        temp = state_path.with_suffix('.' + secrets.token_hex(6) + '.tmp')
        try:
            temp.write_text(json.dumps(updated), encoding='ascii')
            if identity(directory) == ident:
                temp.replace(state_path)
        finally:
            temp.unlink(missing_ok=True)


def _consume():
    while True:
        args = _JOBS.get()
        try:
            _process(*args)
        except Exception:
            pass  # A reporting failure must never affect editing, startup or updates.
        finally:
            _JOBS.task_done()


def observe(directory, component, revision=__version__, activity='active'):
    global _WORKER
    if os.getenv('EXIAOR_TELEMETRY') == '0':
        return
    if (component not in COMPONENTS or activity not in EVENTS or not isinstance(revision, str)
            or not REVISION.fullmatch(revision)):
        return
    key = (directory, component, revision, activity)
    with _LOCK:
        now = time.monotonic()
        if now < _RECENT.get(key, 0):
            return
        if len(_RECENT) > 128:
            _RECENT.clear()
        ident = identity(directory)
        _RECENT[key] = now + (300 if ident else 10)
        if ident and not _JOBS.full():
            if _WORKER is None or not _WORKER.is_alive():
                _WORKER = threading.Thread(target=_consume, name='usage-reports', daemon=True)
                _WORKER.start()
            _JOBS.put_nowait((*key, ident))
