"""Selection changes affect the editor UI, never the saved document."""
import json
import time


def selection_only(action, path):
    # Exact native methods only. Cross-selection, navigation, exports, DRC and
    # unknown methods must retain their existing dispatch and recovery rules.
    return (action == 'selection.set' and path == '') or (
        action == 'api.call' and path in (
            'sch_SelectControl.doSelectPrimitives', 'sch_SelectControl.clearSelected',
            'pcb_SelectControl.doSelectPrimitives', 'pcb_SelectControl.clearSelected',
            'dmt_EditorControl.zoomToSelectedPrimitives'))


def reconcile_retired_selection(store, block, peers, *, source_digest=None):
    """Retire one old CLI guard only after a successful, complete visible-window scan.

    Preserve both the sent request and its unknown outcome. Neither the new
    selection nor a current page fingerprint proves what the old editor did.
    """
    action, path = block.get('action'), block.get('path')
    if (not selection_only(action, path) or block.get('write_uncertain') is not True
            or block.get('stage') not in ('cli_invoke', 'backend_interrupted')
            or block.get('received_result') or store.db.in_transaction):
        return False
    identity = ('request_id', 'session', 'instance_id', 'project_id', 'document_id', 'runtime_version')
    if not all(isinstance(block.get(k), str) and block[k].strip() for k in identity):
        return False
    if block['session'] in peers:
        return False
    candidates = []
    for sid, peer in peers.items():
        if peer.get('instance_id') == block['instance_id']:
            return False
        doc = peer.get('document') or {}
        if (sid and peer.get('transport') == 'official-cli' and peer.get('instance_id')
                and not peer.get('retiring') and not peer.get('updating')
                and doc.get('project_id') == block['project_id'] and doc.get('id') == block['document_id']
                and doc.get('tab_id') and type(doc.get('type')) is int and doc['type'] in (1, 3)
                and (not path.startswith('sch_') or doc['type'] == 1)
                and (not path.startswith('pcb_') or doc['type'] == 3)
                and 0 <= time.time() - peer.get('last_seen', 0) < 30):
            candidates.append((sid, peer['instance_id']))
    if len(candidates) != 1:
        return False
    key = block['request_id']
    session, instance = candidates[0]
    with store.db:
        store.db.execute('BEGIN IMMEDIATE')
        row = store.db.execute(
            "SELECT r.value,b.value FROM host_requests r JOIN host_blocks b ON b.id=r.id "
            "WHERE r.id=? AND r.state='sent' AND b.state='blocked'", (key,)).fetchone()
        if not row:
            return False
        try:
            if json.loads(row[1]) != block:
                return False
            original = json.loads(row[0])
        except (ValueError, TypeError):
            return False
        if (not isinstance(original, dict) or original.get('write_uncertain') is not True
                or any(original.get(k) != block.get(k) for k in (*identity, 'action', 'path', 'owner'))
                or any(k in original for k in ('native_phase', 'receipt', 'drc_job_id', 'snapshot_job_id'))
                or original.get('dispatched') is False):
            return False
        resolution = dict(method='retired-selection-only', session=session, instance_id=instance,
                          old_request_result='unknown', request_replayed=False, document_write=False)
        if source_digest:
            resolution['current_body_sha256'] = source_digest
        store.resolve_host_block(key, resolution)
    store.log('selection.guard_retired', request_id=key, **resolution)
    return True
