"""Read-only verification of the first switch in an interrupted two-item job."""
import re

from . import schematic_replacement as replace, switch_replacement as switches
from .schematic_source_job import _identity
from .store import fingerprint


def evidence(service, p, job_id, current, remaining):
    """Accept exactly one acknowledged half turn, transfer and two NC writes."""
    if not isinstance(job_id, str) or not re.fullmatch('[a-f0-9]{32}', job_id):
        raise ValueError('Expected the original two-switch job ID')
    job = service.jobs.status(job_id)
    result = job.get('result') or {}
    identity = _identity(service, p)
    if (job.get('state') != 'finished' or job.get('operation') != 'schematic.component_replace.apply'
            or job.get('owner', {}).get('id') != identity['owner']
            or any(job.get(k) != p[k] for k in ('session','project_id','document_id'))
            or job.get('replacement_window_digest') != identity['window']
            or not job.get('replacement_plan_id') or job['replacement_plan_id'] != result.get('plan_id')
            or result.get('state') != 'needs_review' or result.get('completed_count') != 0
            or result.get('planned_count') != 2 or len(result.get('items', [])) != 1
            or not result.get('backup_id') or result['backup_id'] != job.get('backup', {}).get('backup_id')
            or service.store.operation_receipt('schematic-component-replacement:' + result['plan_id']) != result):
        raise ValueError('Require the same client, window and original interrupted switch receipt')
    old = service.store.get(result['plan_id'], kind=replace.PLAN_KIND)
    item = result['items'][0]
    steps = item.get('steps') or []
    expected = [('schematic.component.replace_stage', phase) for phase in ('add','remove_original','transfer')]
    expected.extend([('pin.no_connect',None)] * 2)
    if (old.get('identity') != identity or old['document'] != current['document']
            or len(old['items']) != 2 or remaining != old['items'][1:]
            or any(not row.get('switch') or row.get('line_edits') != [] for row in old['items'])
            or item.get('state') != 'needs_review' or item.get('backup_id') != result['backup_id']
            or item.get('error') != 'An ordinary component differs from the current schematic source'
            or item.get('before_fingerprint') != old['fingerprint'] or current['fingerprint'] == old['fingerprint']
            or [(s.get('action'),s.get('phase')) for s in steps] != expected
            or any(s.get('state') != 'returned' for s in steps)
            or steps[0].get('before_fingerprint') != old['fingerprint']):
        raise ValueError('Only the untouched second switch from the original plan can be selected')
    first = old['items'][0]
    original = first['primitive_id']
    designator = first['original']['Designator']
    replies = [step['response'] for step in steps]
    added, removed, transfer = [r.get('value') or {} for r in replies[:3]]
    new = added.get('primitiveId')
    if (not new or new in {x['primitive_id'] for x in old['items']}
            or item.get('original_primitive_id') != original or item.get('designator') != designator
            or any(r.get('ok') is not True for r in replies[:3])
            or removed.get('primitiveId') != original or removed.get('removedWires') != 0
            or transfer.get('primitiveId') != new or transfer.get('designator') != designator
            or any(r.get('PinNumber') != n or r.get('NoConnected') is not True
                   or not str(r.get('PrimitiveId')).startswith(new + '-')
                   or [r.get('X'), r.get('Y')] != first['target_pin_positions'][n]
                   for r,n in zip(replies[3:], ('2','3'), strict=True))):
        raise ValueError('Missing original switch transfer or NC acknowledgement')
    before = service.store.get(result['backup_id'], kind='document-backup')
    if before['document'] != old['document'] or before['fingerprint'] != old['fingerprint']:
        raise ValueError('Original switch backup differs')
    replace._verify_source_changes(before, current, original, new, [])
    return first, before, new, replies[3:], fingerprint(result)


async def verify(w, p, page, remaining, context):
    """Reconstruct proof only. The old operation and job stay immutable."""
    from .schematic_replacement_receipt import _original
    job = p['previous_switch_job_id']
    if page['fingerprint'] != p.get('expected_fingerprint'):
        raise ValueError('Review the exact active fingerprint after the first switch')
    first, before, new, nc, digest = evidence(w.service, p, job, page, remaining)
    old = first['primitive_id']
    proof = first['switch']
    _original(before, {old}, {old:proof})
    observed = await replace._verify_readback(w, p, first, new)
    ids = observed.pop('pin_ids')
    if any(ids[row['PinNumber']] != row['PrimitiveId'] for row in nc):
        raise ValueError('Switch NC pin identities changed')
    replace._verify_nc_records(page, observed['pin_positions'], observed['no_connects'], ids)
    await switches.check_networks(w, p, page, context, {new:proof}, replaced=True)
    backup_id = w.service.jobs.status(job)['result']['backup_id']
    verified = dict(observed, original_primitive_id=old, primitive_id=new, designator=first['original']['Designator'],
                    before_fingerprint=before['fingerprint'], fingerprint=page['fingerprint'], backup_id=backup_id,
                    switch_contacts=proof, target_rotation=180, effective_names_verified=True, connectivity_verified=True,
                    method='staged_switch_half_turn', state='verified_read_only')
    return dict(job_id=job, receipt_digest=digest, item=verified)


def join(service, p, plan, items):
    """Use the second job's pre-write backup as the immutable boundary between jobs."""
    link = plan['verified_previous']
    boundary = service.store.get(items[0]['backup_id'], kind='document-backup')
    first, before, new, _, digest = evidence(service, p, link['job_id'], boundary, plan['items'])
    prior = link['item']
    if (digest != link['receipt_digest'] or prior['state'] != 'verified_read_only'
            or prior['primitive_id'] != new or prior['before_fingerprint'] != before['fingerprint']
            or prior['fingerprint'] != boundary['fingerprint'] or plan['fingerprint'] != boundary['fingerprint']
            or prior['backup_id'] != service.jobs.status(link['job_id'])['result']['backup_id']):
        raise ValueError('The verified first switch is no longer bound to this replacement')
    return [first, *plan['items']], [prior, *items], before['fingerprint']
