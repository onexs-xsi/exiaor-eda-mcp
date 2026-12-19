"""Personal-library category migration with immutable plans and no write replay."""
import asyncio
from copy import deepcopy
import hashlib

from .library_identity import matches_schema
from .store import fingerprint, now
from .updates import version
from .library_export import _raw, _members, _source

KINDS = {'device': '3', 'symbol': '2', 'footprint': '4'}


def names(parameters):
    sources, target = parameters.get('source_names'), parameters.get('target_name')
    if (not isinstance(sources, list) or not 1 <= len(sources) <= 10
            or any(not isinstance(n, str) or not n.strip() or n != n.strip() or len(n) > 128 for n in sources)
            or len(set(sources)) != len(sources)
            or not isinstance(target, str) or not target.strip() or target != target.strip() or len(target) > 128
            or target in sources):
        raise ValueError('Provide distinct exact source names and a different target name (1–128 characters)')
    return sources, target


def stable(metadata):
    return {k: v for k, v in metadata.items() if k not in {'classification', 'ordinal'}}


def category_index(value):
    # V3 returns secondaryClassificationUuid=null for a primary-only category;
    # public API inputs omit that optional key. Both represent the same index.
    return {k: v for k, v in (value or {}).items() if v is not None}


def source_hash(export):
    members = _members(_raw(export))
    # Native source, images and device dependency files are compared byte for byte.
    # Root metadata contains the category being intentionally changed.
    return {name: hashlib.sha256(data).hexdigest() for name, data in members.items()
            if name not in {'device.json', 'symbol.json', 'footprint.json'}}


def symbol_label(export, uuid, metadata_name):
    rows = _source(_members(_raw(export)), 'symbol', uuid)[1]
    labels = [r for r in rows if len(r) >= 5 and r[0] == 'ATTR' and r[2:4] == ['', 'Symbol']]
    if (len(labels) != 1 or not isinstance(labels[0][4], str)
            or labels[0][4].lower() != metadata_name.lower()):
        raise ValueError('Cannot establish a symbol display name matching its original metadata')
    return labels[0][4]


def case_only_source_change(original, current, uuid, old_name, new_name, kind='footprint'):
    """Allow only the asset's native name label to mirror a case-only edit."""
    if old_name.lower() != new_name.lower():
        return False
    before, after = _members(_raw(original)), _members(_raw(current))
    if set(before) != set(after):
        return False
    _, old_rows = _source(before, kind, uuid)
    _, new_rows = _source(after, kind, uuid)
    if kind == 'footprint':
        heads = [r for r in new_rows if r[0] == 'HEAD']
        old_heads = [r for r in old_rows if r[0] == 'HEAD']
        if (len(heads) != 1 or len(old_heads) != 1 or len(heads[0]) != 2 or len(old_heads[0]) != 2
                or not isinstance(heads[0][1], dict) or not isinstance(old_heads[0][1], dict)
                or heads[0][1].get('uuid') != uuid or old_heads[0][1].get('uuid') != uuid
                or heads[0][1].get('title') != new_name or old_heads[0][1].get('title') != old_name):
            return False
        heads[0][1]['title'] = old_name
    elif kind == 'symbol':
        labels = [r for r in new_rows if len(r) >= 5 and r[0] == 'ATTR' and r[2:4] == ['', 'Symbol']]
        old_labels = [r for r in old_rows if len(r) >= 5 and r[0] == 'ATTR' and r[2:4] == ['', 'Symbol']]
        if (len(labels) != 1 or len(old_labels) != 1 or not isinstance(old_labels[0][4], str)
                or old_labels[0][4].lower() != old_name.lower()
                or not isinstance(labels[0][4], str) or labels[0][4].lower() != old_name.lower()):
            return False
        labels[0][4] = old_labels[0][4]
    else:
        return False
    if old_rows != new_rows:
        return False
    extension = '.efoo' if kind == 'footprint' else '.esym'
    for name in before:
        if name == kind + '.json' or name.endswith('/' + uuid + extension) or name == uuid + extension:
            continue
        if before[name] != after[name]:
            return False
    return True


async def snapshot(w, p):
    if version(w.service.extensions.get(p['session'], {}).get('version', '0.0.0')) < (0, 1, 50):
        raise ValueError('Library merge requires runtime 0.1.50 or newer')
    library = p['library_uuid']
    sources, target = names(p)
    result = {}
    for kind, library_type in KINDS.items():
        raw = await w.library_api(p, 'merge_snapshot', kind=kind, libraryUuid=library)
        tree = raw['tree']
        selected = [r for r in tree if r['name'] in sources + [target]]
        if len({r['name'] for r in selected}) != len(selected):
            raise ValueError('Duplicate primary category names; resolve ambiguity first')
        roots, paths = {}, {}
        for root in selected:
            roots[root['uuid']] = root['name']
            children = root.get('children') or []
            if len({c['name'] for c in children}) != len(children) or any(c.get('children') for c in children):
                raise ValueError('Ambiguous or unsupported nested categories')
            for child in children:
                paths[(root['uuid'], child['uuid'])] = [root['name'], child['name']]
        assets = []
        for meta in raw['assets']:
            category = meta.get('classification') or {}
            primary = category.get('primaryClassificationUuid')
            if primary not in roots:
                continue
            if category.get('libraryUuid') != library or category.get('libraryType') != library_type:
                raise ValueError('Asset classification scope differs from selected personal library')
            secondary = category.get('secondaryClassificationUuid')
            path = paths.get((primary, secondary)) if secondary else [roots[primary]]
            if not path:
                raise ValueError('Asset refers to an unknown child category')
            assets.append({'uuid': meta['uuid'], 'path': path, 'metadata': meta})
        result[kind] = {'tree': sorted(selected, key=lambda r: r['uuid']),
                        'assets': sorted(assets, key=lambda r: r['uuid'])}
    return result


def snapshot_hash(value):
    value = deepcopy(value)
    for group in value.values():
        for root in group['tree']:
            root['children'] = sorted(root.get('children') or [], key=lambda r: r['uuid'])
        for asset in group['assets']:
            asset['metadata'].pop('ordinal', None)
    return fingerprint(value)


def saved(w, key):
    plan = w.store.get(key)
    if not matches_schema(plan.get('schema'), 'exiaor-eda-mcp-library-merge-v1') or snapshot_hash(plan['snapshot']) != plan['fingerprint']:
        raise ValueError('Invalid library merge plan')
    names(plan)
    return plan


async def plan(w, p):
    sources, target = names(p)
    before = await snapshot(w, p)
    summary = []
    for kind, group in before.items():
        for root in group['tree']:
            if root['name'] in sources:
                summary.append({'kind': kind, 'source': root['name'], 'target': target,
                                'assets': sum(a['path'][0] == root['name'] for a in group['assets']),
                                'children': [c['name'] for c in root.get('children') or []]})
    record = {'schema': 'exiaor-eda-mcp-library-merge-v1', 'created_at': now(), 'library_uuid': p['library_uuid'],
              'source_names': sources, 'target_name': target, 'snapshot': before,
              'fingerprint': snapshot_hash(before), 'summary': summary}
    key = w.store.save('library-merge-plan', record)
    return {'plan_id': key, 'state': 'planned', 'library_uuid': p['library_uuid'], 'summary': summary,
            'asset_count': sum(r['assets'] for r in summary), 'preserves': ['UUID', 'geometry', 'associations', 'child categories']}


async def apply(w, p):
    key = p['plan_id']
    record = saved(w, key)
    previous = w.store.library_run(key)
    if previous:
        return {**previous, 'replayed': False, 'current_state_verified': False}
    p = {**p, **{k: record[k] for k in ('library_uuid', 'source_names', 'target_name')}}
    before = await snapshot(w, p)
    if snapshot_hash(before) != record['fingerprint']:
        raise ValueError('Library changed since preview; generate a new plan. No write was made')
    receipt = {'plan_id': key, 'state': 'incomplete', 'warnings': [], 'steps': [], 'backups': [], 'moved': []}
    w.store.library_run(key, receipt)

    async def mutate(mode, **values):
        step = {'mode': mode, **values, 'state': 'intent'}
        receipt['steps'].append(step)
        w.store.library_run(key, receipt)
        result = await w.library_api(p, mode, libraryUuid=p['library_uuid'], plan_id=key, **values)
        step['state'] = 'accepted'
        w.store.library_run(key, receipt)
        return result

    try:
        moves, backups = [], {}
        # Finish ALL backups before the first write, including target assets.
        for kind, group in before.items():
            for asset in group['assets']:
                uuid = asset['uuid']
                metadata = await w.library_api(p, 'get', kind=kind, libraryUuid=p['library_uuid'], uuid=uuid)
                export = await w.library_api(p, 'export', kind=kind, libraryUuid=p['library_uuid'], uuid=uuid)
                backup = {'kind': kind, 'uuid': uuid, 'metadata': metadata, 'export': export}
                backup_id = w.store.save('library-merge-backup', backup)
                receipt['backups'].append({'kind': kind, 'uuid': uuid, 'artifact_id': backup_id})
                preserved_name = symbol_label(export, uuid, metadata['name']) if kind == 'symbol' else metadata['name']
                backups[(kind, uuid)] = (metadata, source_hash(export), preserved_name)
                if asset['path'][0] in p['source_names']:
                    moves.append((kind, asset))
        w.store.library_run(key, receipt)
        if snapshot_hash(await snapshot(w, p)) != record['fingerprint']:
            raise ValueError('Library changed during backup; no write was made')
        targets = {}
        for kind, group in before.items():
            source_roots = [r for r in group['tree'] if r['name'] in p['source_names']]
            if not source_roots:
                continue
            target = next((r for r in group['tree'] if r['name'] == p['target_name']), None)
            if target is None:
                target = await mutate('merge_create', kind=kind, name=p['target_name'])
            targets[(kind, None)] = target['uuid']
            children = {c['name']: c['uuid'] for c in target.get('children') or []}
            for name in sorted({c['name'] for r in source_roots for c in r.get('children') or []}):
                if name not in children:
                    child = await mutate('merge_create', kind=kind, name=name, parent=target['uuid'])
                    children[name] = child['uuid']
                targets[(kind, name)] = children[name]
        for kind, asset in moves:
            category = {'libraryUuid': p['library_uuid'], 'libraryType': KINDS[kind],
                        'primaryClassificationUuid': targets[(kind, None)]}
            if len(asset['path']) == 2:
                category['secondaryClassificationUuid'] = targets[(kind, asset['path'][1])]
            metadata, hashes, preserved_name = backups[(kind, asset['uuid'])]
            result = await mutate('merge_classify', kind=kind, uuid=asset['uuid'],
                                  expected=metadata, classification=category, preserved_name=preserved_name)
            if category_index(result.get('classification')) != category_index(category) or stable(result) != stable(metadata):
                raise ValueError('Asset metadata/association differs after category migration')
            receipt['moved'].append({'kind': kind, 'uuid': asset['uuid'], 'path': [p['target_name'], *asset['path'][1:]]})
            w.store.library_run(key, receipt)
        # Verify native exports and associations before removing any old group.
        for (kind, uuid), (metadata, hashes, _name) in backups.items():
            current = await w.library_api(p, 'get', kind=kind, libraryUuid=p['library_uuid'], uuid=uuid)
            export = await w.library_api(p, 'export', kind=kind, libraryUuid=p['library_uuid'], uuid=uuid)
            if stable(current) != stable(metadata) or source_hash(export) != hashes:
                raise ValueError('Native content or association changed; old categories retained')
        for kind, group in before.items():
            for root in group['tree']:
                if root['name'] not in p['source_names']:
                    continue
                for child in root.get('children') or []:
                    await mutate('merge_delete_empty', kind=kind, uuid=child['uuid'], name=child['name'], parent=root['uuid'])
                await mutate('merge_delete_empty', kind=kind, uuid=root['uuid'], name=root['name'])
        after = await snapshot(w, p)
        for kind, group in after.items():
            if any(r['name'] in p['source_names'] for r in group['tree']):
                raise ValueError('An old group is still present')
            expected = {a['uuid']: [p['target_name'], *a['path'][1:]] for a in before[kind]['assets']}
            if {a['uuid']: a['path'] for a in group['assets']} != expected:
                raise ValueError('Final target inventory differs from the planned union')
            expected_children = {c['name'] for root in before[kind]['tree'] for c in root.get('children') or []}
            actual_children = {c['name'] for root in group['tree'] for c in root.get('children') or []}
            if actual_children != expected_children:
                raise ValueError('Final child categories differ from the planned union')
        receipt.update(state='merged', current_state_verified=True, asset_count=len(moves),
                       counts={k: sum(kind == k for kind, _ in moves) for k in KINDS},
                       verification_artifact_id=w.store.save('library-merge-verification', after))
    except (Exception, asyncio.CancelledError) as error:
        receipt.update(state='partial', current_state_verified=False, warnings=[str(error) or type(error).__name__])
    finally:
        w.store.library_run(key, receipt)
    return receipt


async def repair_name(w, p):
    """Restore only a recorded merge's case-only host side effect, once."""
    if version(w.service.extensions.get(p['session'], {}).get('version', '0.0.0')) < (0, 1, 48):
        raise ValueError('Name restoration requires runtime 0.1.48 or newer')
    key = p['plan_id']
    record = saved(w, key)
    receipt = w.store.library_run(key) or {}
    kind, uuid = p['kind'], p['uuid']
    step = next((s for s in reversed(receipt.get('steps', [])) if s.get('mode') == 'merge_classify'
                 and s.get('kind') == kind and s.get('uuid') == uuid and s.get('state') == 'accepted'), None)
    backup = next((b for b in receipt.get('backups', []) if b['kind'] == kind and b['uuid'] == uuid), None)
    if not step or not backup:
        raise ValueError('Name repair requires an acknowledged migration and its original backup')
    repairs = receipt.setdefault('name_repairs', [])
    previous = next((r for r in repairs if r['kind'] == kind and r['uuid'] == uuid), None)
    if previous:
        return {**previous, 'replayed': False, 'current_state_verified': False}
    p = {**p, 'library_uuid': record['library_uuid']}
    values = {'kind': kind, 'uuid': uuid, 'libraryUuid': record['library_uuid']}
    original = w.store.get(backup['artifact_id'])
    current = await w.library_api(p, 'get', **values)
    expected = original['metadata']
    if (kind not in {'footprint', 'symbol'} or not isinstance(current.get('name'), str) or not isinstance(expected.get('name'), str)
            or current['name'].lower() != expected['name'].lower()
            or {k: v for k, v in stable(current).items() if k != 'name'} != {k: v for k, v in stable(expected).items() if k != 'name'}
            or category_index(current.get('classification')) != category_index(step['classification'])):
        raise ValueError('Current data differs beyond the recorded case-only name side effect')
    export = await w.library_api(p, 'export', **values)
    same_source = source_hash(export) == source_hash(original['export'])
    if current['name'] == expected['name'] and same_source:
        return {'state': 'unchanged', 'current_state_verified': True}
    if (not same_source
            and not case_only_source_change(original['export'], export, uuid, expected['name'], current['name'], kind)):
        raise ValueError('Native content changed; name repair refused')
    row = {'kind': kind, 'uuid': uuid, 'state': 'incomplete', 'warnings': [], 'current_state_verified': False}
    repairs.append(row)
    w.store.library_run(key, receipt)
    try:
        restored_name = symbol_label(original['export'], uuid, expected['name']) if kind == 'symbol' else expected['name']
        result = await w.library_api(p, 'merge_restore_name', **values, plan_id=key, expected=current,
                                     classification=current['classification'], restored_name=restored_name)
        if stable(result) != stable(expected) or result.get('classification') != current['classification']:
            raise ValueError('Name restoration did not preserve the original metadata')
        export = await w.library_api(p, 'export', **values)
        if source_hash(export) != source_hash(original['export']):
            raise ValueError('Native content differs after name repair')
        row.update(state='transformed', current_state_verified=True, restored_name=restored_name,
                   verification_artifact_id=w.store.save('library-name-repair-verification', {'metadata': result, 'export': export}))
    except (Exception, asyncio.CancelledError) as error:
        row.update(state='partial', warnings=[str(error) or type(error).__name__])
    finally:
        w.store.library_run(key, receipt)
    return row
