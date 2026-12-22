"""Durable delivery receipts. Reconnecting delivers results, never host calls."""
import json
import time

from .store import fingerprint


class NativeResultUnconfirmed(TimeoutError):
    def __init__(self, message, request_id):
        super().__init__(message)
        self.request_id = request_id


class HostReceipts:
    def __init__(self, store):
        self.store = store
        store.db.execute('CREATE TABLE IF NOT EXISTS host_requests (id TEXT PRIMARY KEY, state TEXT, value TEXT)')
        store.db.commit()
        # A process exit can interrupt the await before _call_host journals its
        # uncertainty. Record dispatch intent BEFORE sending, then recover here.
        for row in store.db.execute("SELECT value FROM host_requests WHERE state='sent'").fetchall():
            request = json.loads(row[0])
            if request['write_uncertain']:
                existing = store.db.execute('SELECT state FROM host_blocks WHERE id=?', (request['request_id'],)).fetchone()
                if existing is None:
                    store.host_block(request['request_id'], {**request, 'stage': 'backend_interrupted',
                        'reason': '后台退出前未确认原生写入结果；等待原执行结果，不会自动重发操作'})

    def get(self, key):
        row = self.store.db.execute('SELECT value FROM host_requests WHERE id=?', (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def pending_selection(self, key, session, instance):
        from .selection_recovery import selection_only
        if not isinstance(key, str) or len(key) != 32:
            return False
        request = self.get(key) or {}
        return (request.get('request_id') == key and request.get('session') == session
                and request.get('instance_id') == instance and not request.get('receipt')
                and request.get('dispatched') is not False and request.get('write_uncertain') is False
                and request.get('effect') == 'selection_only'
                and selection_only(request.get('action'), request.get('path')))

    def stalled_discovery(self, key, session, instance):
        # A delayed directory read may still finish. Never mark it complete or
        # discard a write guard just because the editor no longer answers.
        if len(key) != 32 or any(c not in '0123456789abcdef' for c in key):
            return False
        row = self.store.db.execute("SELECT value FROM host_requests WHERE id=? AND state='sent'", (key,)).fetchone()
        request = json.loads(row[0]) if row else {}
        return (request.get('request_id') == key and request.get('instance_id') == instance
                and request.get('session') == session and request.get('action') == 'documents.list'
                and request.get('write_uncertain') is False and not request.get('path')
                and type(request.get('time')) in (float, int) and time.time()-request['time'] > 60)

    def block_action(self, block):
        """Recover the operation name from the original dispatch, including pre-0.2.48 blocks."""
        request = self.get(block['request_id']) or {}
        keys = ('request_id', 'instance_id', 'session', 'project_id', 'document_id')
        if all(block.get(k) and block[k] == request.get(k) for k in keys):
            if (block.get('path') or '') == (request.get('path') or ''):
                return request.get('action')
        return None

    def dispatched(self, key, request):
        self.store.db.execute('INSERT INTO host_requests VALUES (?,?,?)',
                              (key, 'sent', json.dumps(request, ensure_ascii=False)))
        self.store.db.commit()

    def not_sent(self, key):
        """Only the dispatch owner can prove cancellation before native invocation."""
        request = self.get(key)
        if request is None:
            return
        request.update(write_uncertain=False, dispatched=False)
        self.store.db.execute("UPDATE host_requests SET state='not_sent',value=? WHERE id=? AND state='sent'",
                              (json.dumps(request, ensure_ascii=False), key))
        self.store.db.commit()

    def accept(self, session, peer, message):
        """Return a durable acknowledgement, or None for an unproven envelope."""
        key, receipt = message.get('id'), message.get('receipt_id')
        if (not isinstance(key, str) or not 0 < len(key) <= 160
                or not isinstance(receipt, str) or not 0 < len(receipt) <= 160
                or type(message.get('ok')) is not bool
                or message.get('instance_id') != peer.get('instance_id')):
            return None
        request = self.get(key)
        if not request or request.get('dispatched') is False or request.get('instance_id') != peer.get('instance_id'):
            return None
        envelope = {k: message.get(k) for k in ('id', 'receipt_id', 'instance_id', 'ok', 'result', 'error')}
        digest = fingerprint(envelope)
        previous = request.get('receipt')
        if previous:
            if previous['id'] != receipt or previous['digest'] != digest:
                self.store.log('host.result_conflict', request_id=key, session=session)
                return None
        else:
            if request['session'] != session and request['write_uncertain']:
                current, heartbeat = peer.get('document') or {}, peer.get('native_document_heartbeat', 0)
                if (not heartbeat or not 0 <= time.time() - heartbeat < 180
                        or not request.get('project_id') or not request.get('document_id')
                        or current.get('project_id') != request['project_id']
                        or current.get('id') != request['document_id']):
                    return None
            previous = {'id': receipt, 'digest': digest, 'received_at': time.time(), 'session': session}
            # Successful read payloads can be requested afresh; avoid duplicating
            # every full sheet in storage. Write/error outcomes remain inspectable.
            if request['write_uncertain'] or request.get('effect') == 'selection_only' or not message['ok']:
                previous['artifact_id'] = self.store.save('host-result', {
                    **request, **envelope, 'received_session': session, 'request_replayed': False})
            request['receipt'] = previous
            self.store.db.execute("UPDATE host_requests SET state='received',value=? WHERE id=?",
                                 (json.dumps(request, ensure_ascii=False), key))
            self.store.db.commit()
        return {'type': 'result_ack', 'id': key, 'receipt_id': receipt,
                'instance_id': peer['instance_id']}
