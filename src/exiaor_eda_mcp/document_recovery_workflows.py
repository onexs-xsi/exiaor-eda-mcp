"""Document backup, guarded restore and inverse-edit fallback workflow mixin."""
from __future__ import annotations


class DocumentRecoveryWorkflows:
    async def backup(self, p):
        await self.check_target(p)
        snapshot = await self.capture(p)
        key = self.store.save('document-backup', snapshot)
        folder = self.service.settings.directory / 'backups'
        folder.mkdir(exist_ok=True)
        (folder / f'{key}.native').write_text(snapshot['source'], encoding='utf-8')
        return {
            'backup_id': key, 'fingerprint': snapshot['fingerprint'], 'document': snapshot['document'],
            'scope': 'current document content; imported library assets are not removed by restore',
        }

    async def restore(self, p):
        native = await self.check_target(p)
        old = self.store.get(p['backup_id'])
        if old['document'].get('id') != p['document_id'] or old['document'].get('project_id') != p['project_id']:
            raise ValueError('Backup belongs to a different document/project')
        current = await self.capture(p)
        if current['fingerprint'] != p['expected_fingerprint']:
            raise ValueError('Current content differs from the reviewed fingerprint; restore refused')
        command_group = old.get('pcb_command_group') is True
        if command_group:
            from .pcb_command_groups import verify_restore_target
            if p.get('kind') != 'pcb' or native.get('documentType') != 3:
                raise ValueError('Command-group recovery requires the explicit PCB document kind')
            verify_restore_target(self.store, p['backup_id'], current)
        operations = None
        if old.get('kind') == 'sch':
            try:
                operations = self.inverse_supported_edits(old, current)
            except ValueError:
                pass
        method = 'inverse-supported-edits'
        if operations is not None:
            completed = []
            self.store.log('restore.preflight', backup_id=p['backup_id'], operations=operations)
            try:
                for path, args in operations:
                    await self.check_target(p)
                    if path == 'sch_PrimitiveComponent.modify':
                        result = bool(await self.move_component(p, args[0], **args[1]))
                    else:
                        result = await self.api(p, path, args)
                    self.store.log('restore.operation', path=path, args=args, result=result)
                    if not result:
                        raise RuntimeError(f'EDA did not confirm {path}')
                    observed = await self.capture(p)
                    if path.endswith('.delete'):
                        verified = not any(r.get('id') == args[0] for r in observed['records'])
                    else:
                        props = next((r['properties'] for r in observed['records'] if r.get('id') == args[0]), {})
                        expected = {k: -v if k == 'y' else v for k, v in args[1].items()}
                        verified = all(props.get(k) == v for k, v in expected.items())
                    if not verified:
                        raise RuntimeError(f'EDA returned success but {path} did not change the target; stopped without replay')
                    completed.append(path)
            except Exception as error:
                return {'state': 'partial', 'backup_id': p['backup_id'], 'completed_operations': completed, 'error': str(error)}
        else:
            method = 'native-source'
            if not await self.api(p, 'sys_FileManager.setDocumentSource', [old['source']]):
                after = await self.capture(p)
                return {
                    'state': 'unsupported' if after['fingerprint'] == current['fingerprint'] else 'verification_failed',
                    'backup_id': p['backup_id'], 'error': 'Native restore rejected; no subsequent mutations attempted',
                }
        after = await self.capture(p)
        matches = after['fingerprint'] == old['fingerprint']
        if command_group:
            from .pcb_command_groups import exact_restore_matches
            matches = matches and exact_restore_matches(old, after)
        return {
            'state': 'completed' if matches else 'verification_failed',
            'fingerprint': after['fingerprint'], 'expected_fingerprint': old['fingerprint'],
            'backup_id': p['backup_id'], 'method': method,
        }

    @staticmethod
    def inverse_supported_edits(old, current):
        """Preflight the complete diff before invoking any fallback mutation."""
        before = {(r['type'], r.get('id')): r for r in old['records'] if r['type'] != 'DOCHEAD'}
        after = {(r['type'], r.get('id')): r for r in current['records'] if r['type'] != 'DOCHEAD'}
        if before.keys() - after.keys():
            raise ValueError('Native restore unavailable and original objects were removed; automatic fallback refused')
        attributes = []
        component_moves = []
        for key, record in before.items():
            a, b = record.get('properties'), after[key].get('properties')
            if a == b:
                continue
            if key[0] == 'COMPONENT' and isinstance(a, dict) and isinstance(b, dict):
                changed = {field for field in a.keys() | b.keys() if a.get(field) != b.get(field)}
                if changed <= {'x', 'y'} and all(isinstance(a.get(k), (int, float)) for k in ('x', 'y')):
                    component_moves.append(('sch_PrimitiveComponent.modify', [key[1], {'x': a['x'], 'y': -a['y']}]))
                    continue
            if key[0] != 'ATTR' or not isinstance(a, dict) or not isinstance(b, dict):
                raise ValueError('Native restore unavailable for changes to existing geometry')
            changed = {field for field in a.keys() | b.keys() if a.get(field) != b.get(field)}
            if not changed <= {'value', 'x', 'y'} or not isinstance(a.get('value'), str):
                raise ValueError('Native restore unavailable for this attribute change')
            changes = {field: a[field] for field in changed}
            if any(field in changed and not isinstance(a.get(field), (int, float)) for field in ('x', 'y')):
                raise ValueError('Native restore unavailable for missing original text coordinates')
            if 'y' in changes:
                changes['y'] = -changes['y']
            attributes.append(('sch_PrimitiveAttribute.modify', [key[1], changes]))
        added = [after[key] for key in after.keys() - before.keys()]
        components = {r['id'] for r in added if r['type'] == 'COMPONENT'}
        wires = {r['id'] for r in added if r['type'] == 'WIRE'}
        roots = components | wires
        for record in added:
            props = record.get('properties') or {}
            if record['type'] in ['COMPONENT', 'WIRE']:
                continue
            if record['type'] == 'LINE' and props.get('lineGroup') in wires:
                continue
            parent = str(props.get('parentId') or '')
            if record['type'] == 'ATTR' and any(parent.startswith(root) for root in roots):
                continue
            raise ValueError('Additional unsupported objects are present; automatic fallback refused')
        operations = []
        operations += [('sch_PrimitiveWire.delete', [key]) for key in sorted(wires)]
        operations += [('sch_PrimitiveComponent.delete', [key]) for key in sorted(components)]
        return operations + component_moves + attributes

    document_backup = backup
    document_restore = restore
