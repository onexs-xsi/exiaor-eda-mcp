"""Audit exact project-local test copies without relying on broken library getters.

The normal cleanup owns deletion ordering and its durable write journal.  This
adapter supplies independent project-export evidence for project-local UUIDs.
"""
from copy import deepcopy
from pathlib import PurePosixPath
import re

from .library_export import _raw, _members, _text, _json, _identity, _metadata, MAX_PROJECT_TOTAL_BYTES
from .store import now
from .library_identity import has_marker


_TYPES = {'device': 'DEVICE', 'symbol': 'SYMBOL', 'footprint': 'FOOTPRINT'}
_RELEVANT = set(_TYPES.values()) | {'SCH_PAGE', 'PCB'}
_MAX_ROWS = 250_000
_MAX_BLOCKS = 5000


def project_manifest(file_value, project_id, expected_title):
    """Replay bounded exported rows, retaining live properties and exact DOCHEADs."""
    _identity(project_id, 'project UUID')
    # Project scope includes every board revision, library copy and thumbnail.
    # Use the project budget without relaxing single-asset inspections or the
    # compressed archive, path, member count, row and identity checks.
    members = _members(_raw(file_value), max_member_bytes=MAX_PROJECT_TOTAL_BYTES,
                       max_total_bytes=MAX_PROJECT_TOTAL_BYTES)
    sources = [name for name in members if PurePosixPath(name).suffix.casefold() == '.epru']
    if len(sources) != 1 or 'project2.json' not in members:
        raise ValueError('Expected one complete epro2 project source and project2.json')
    metadata = _json(_text(members['project2.json']))
    if not isinstance(metadata, dict) or not isinstance(expected_title, str) or not expected_title or metadata.get('title') != expected_title:
        raise ValueError('Project export title differs from the authorized active project')
    lines = _text(members[sources[0]]).splitlines()
    if not lines or len(lines) > _MAX_ROWS:
        raise ValueError(f'Project export exceeds the bounded row limit or is empty: rows={len(lines)}, limit={_MAX_ROWS}')
    blocks, all_heads, current = {}, set(), None
    for line in lines:
        if not line.strip():
            continue
        if len(line) > 1024 * 1024 or '||' not in line:
            raise ValueError('Unsupported project source record boundary')
        head_text, value_text = line.split('||', 1)
        header = _json(head_text)
        if not isinstance(header, dict) or not isinstance(header.get('type'), str) or not header['type']:
            raise ValueError('Unsupported project source record header')
        row_type = header['type']
        # Native export's final BLOB row can omit its terminal separator.
        value_text = value_text.removesuffix('|')
        if row_type == 'DOCHEAD':
            value = _json(value_text) if value_text else None
            if not isinstance(value, dict) or not isinstance(value.get('docType'), str):
                raise ValueError('A deleted or unknown project DOCHEAD cannot establish absence')
            uuid = _identity(value.get('uuid'), 'project document UUID')
            doc_key = (value['docType'], uuid)
            if doc_key in all_heads or len(all_heads) >= _MAX_BLOCKS:
                raise ValueError('Duplicate or oversized project document manifest')
            all_heads.add(doc_key)
            current = None
            if value['docType'] in _RELEVANT:
                current = {'type': value['docType'], 'uuid': uuid, 'rows': {}}
                blocks[doc_key] = current
            continue
        if not all_heads:
            raise ValueError('Project properties precede their DOCHEAD')
        if current is None:
            continue
        row_id = header.get('id')
        if not isinstance(row_id, str) or not row_id or len(row_id) > 512:
            raise ValueError('Project record lacks an unambiguous replay identity')
        ticket = header.get('ticket', 0)
        if not isinstance(ticket, int) or isinstance(ticket, bool) or ticket < 0:
            raise ValueError('Project record has an invalid replay ticket')
        value = _json(value_text) if value_text else None
        if value is not None and not isinstance(value, dict):
            raise ValueError('Unsupported project property record')
        row_key = (row_type, row_id)
        prior = current['rows'].get(row_key)
        if prior is not None:
            if ticket < prior['ticket']:
                continue
            if ticket == prior['ticket'] and value != prior['properties']:
                raise ValueError('Conflicting project records share the same replay ticket')
        current['rows'][row_key] = {'type': row_type, 'id': row_id, 'ticket': ticket, 'properties': value}
    if not all_heads:
        raise ValueError('Project export has no document manifest')
    for block in blocks.values():
        block['rows'] = {k: v for k, v in block['rows'].items() if v['properties'] is not None}
    return {'project_id': project_id, 'title': expected_title, 'blocks': blocks}


def _meta(block):
    rows = [row['properties'] for row in block['rows'].values() if row['type'] == 'META']
    if len(rows) != 1:
        raise ValueError('Project library document has no unique live META record')
    return rows[0]


def _normalized(kind, uuid, project, meta):
    attributes = meta.get('attributes') or {}
    if not isinstance(attributes, dict):
        raise ValueError('Project library attributes are not inspectable')
    result = {'uuid': uuid, 'libraryUuid': project, 'kind': kind,
              'name': meta.get('display_title', meta.get('title', '')),
              'description': meta.get('description', attributes.get('Description', meta.get('desc', ''))),
              'source': meta.get('source'), 'association': {}}
    if kind == 'device':
        if not attributes.get('Symbol'):
            raise ValueError('Project device has no inspectable symbol association')
        for associated, field in (('symbol', 'Symbol'), ('footprint', 'Footprint')):
            uuid = attributes.get(field)
            if uuid not in (None, ''):
                result['association'][associated] = {'uuid': _identity(uuid, 'project association UUID'), 'libraryUuid': project}
    return result


def project_references(manifest, uuid):
    """Find target identifiers in live schematic/PCB property values only."""
    _identity(uuid, 'target asset UUID')
    pattern = re.compile(r'(?<![A-Za-z0-9_-])' + re.escape(uuid) + r'(?![A-Za-z0-9_-])')
    def contains(value, depth=0):
        if depth > 100:
            raise ValueError('Project properties exceed the bounded nesting limit')
        if isinstance(value, str):
            return bool(pattern.search(value))
        if isinstance(value, dict):
            return any(contains(v, depth + 1) for v in value.values())
        if isinstance(value, list):
            return any(contains(v, depth + 1) for v in value)
        return False
    return [{'document_type': block['type'], 'document_uuid': block['uuid'],
             'row_type': row['type'], 'row_id': row['id']}
            for block in manifest['blocks'].values() if block['type'] in ('SCH_PAGE', 'PCB')
            for row in block['rows'].values() if contains(row['properties'])]


class ProjectCleanupAdapter:
    def __init__(self, workflows, project_ids):
        if not isinstance(project_ids, (list, tuple, set, frozenset)) or len(project_ids) > 10:
            raise ValueError('Explicit bounded project-copy IDs are required')
        self._workflows = workflows
        self._projects = frozenset(_identity(v, 'project UUID') for v in project_ids)
        self._manifests = {}
        self._metadata_cache = {}
        self._owned = {}
        self._attempted = set()
        self.export_artifacts = []

    def __getattr__(self, name):
        return getattr(self._workflows, name)

    async def _scope(self, p, project):
        info = await self._workflows._lab_info({**p, 'project_id': project})
        if not isinstance(info, dict) or info.get('uuid') != project or not isinstance(info.get('friendlyName'), str):
            raise ValueError('Active project differs from the recorded test copy scope')
        return info

    def _evidence(self, kind, file_value, **identity):
        artifact = self.store.save(kind, {'file': file_value, **identity, 'created_at': now()})
        self.export_artifacts.append(artifact)
        return artifact

    async def _manifest(self, p, project, *, refresh=False):
        info = await self._scope(p, project)
        if refresh or project not in self._manifests:
            exported = await self._workflows.api({**p, 'project_id': project},
                'sys_FileManager.getProjectFileByProjectUuid', [project, 'exiaor_eda_mcp_cleanup_audit', {'$undefined': True}, 'epro2'])
            self._evidence('library-project-cleanup-export', exported, project_id=project)
            await self._scope(p, project)
            manifest = project_manifest(exported, project, info['friendlyName'])
            self._manifests[project] = manifest
        return self._manifests[project]

    def _recorded(self, p, identity):
        plan_id = p.get('plan_id')
        if not isinstance(plan_id, str) or not re.fullmatch('[a-f0-9]{32}', plan_id):
            raise ValueError('Project-copy mutation requires its exact creation plan')
        plan = self.library_saved_plan(plan_id)
        receipt = self.store.library_run(plan_id)
        if (not str(plan.get('spec', {}).get('name', '')).casefold().startswith(('exiaor-eda-mcp_test_', 'otool_test_'))
                or not isinstance(receipt, dict) or receipt.get('plan_id') != plan_id
                or receipt.get('spec_hash') != plan.get('spec_hash')):
            raise ValueError('Project-copy cleanup requires a matching exiaor-eda-mcp_Test_ receipt')
        found = []
        for copy in receipt.get('project_copies', []):
            if copy.get('libraryUuid') == identity['libraryUuid']:
                asset = copy.get('assets', {}).get(identity['kind'])
                if isinstance(asset, dict) and all(asset.get(k) == v for k, v in identity.items()):
                    found.append(asset)
        if len(found) != 1:
            raise ValueError('Project-copy target was not explicitly recorded by this plan')
        return plan_id, plan

    async def _export(self, p, identity):
        await self._scope(p, identity['libraryUuid'])
        kind = identity['kind']
        title = kind[0].upper() + kind[1:]
        exported = await self._workflows.api({**p, 'project_id': identity['libraryUuid']},
            f'sys_FileManager.get{title}FileBy{title}Uuid', [identity['uuid'], identity['libraryUuid'], 'elibz'])
        self._evidence('library-project-copy-export', exported, identity=identity)
        await self._scope(p, identity['libraryUuid'])
        asset, _ = _metadata(_members(_raw(exported)), kind, identity['uuid'], identity['libraryUuid'])
        meta = _normalized(kind, identity['uuid'], identity['libraryUuid'], asset)
        self._metadata_cache[tuple(identity.values())] = meta
        return exported, meta

    async def library_api(self, p, mode, **values):
        project = values.get('libraryUuid')
        if project not in self._projects:
            return await self._workflows.library_api(p, mode, **values)
        kind = values.get('kind')
        if kind not in _TYPES:
            raise ValueError('Unsupported project-copy asset kind')
        if mode == 'search':
            if kind != 'device' or values.get('query') != '' or values.get('classification') != []:
                raise ValueError('Project-copy search is only the exact cleanup reference enumeration')
            page = values.get('page')
            if not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= 10:
                raise ValueError('Project-copy search exceeds its bounded pages')
            manifest = await self._manifest(p, project)
            rows = [_normalized('device', uuid, project, _meta(block))
                    for (doc_type, uuid), block in manifest['blocks'].items() if doc_type == 'DEVICE']
            rows.sort(key=lambda row: row['uuid'])
            return rows[(page - 1) * 100:page * 100]
        identity = {'kind': kind, 'libraryUuid': project, 'uuid': _identity(values.get('uuid'), 'project asset UUID')}
        identity_key = tuple(identity.values())
        if mode == 'exists':
            manifest = await self._manifest(p, project, refresh=True)
            return {'exists': (_TYPES[kind], identity['uuid']) in manifest['blocks']}
        if mode == 'get':
            manifest = await self._manifest(p, project)
            block = manifest['blocks'].get((_TYPES[kind], identity['uuid']))
            if block is None:
                raise ValueError('Recorded project asset has no exported DOCHEAD')
            if kind == 'device':
                return _normalized(kind, identity['uuid'], project, _meta(block))
            if identity_key not in self._metadata_cache:
                await self._export(p, identity)
            return deepcopy(self._metadata_cache[identity_key])
        if mode == 'export':
            exported, _ = await self._export(p, identity)
            return exported
        if mode == 'adopt':
            plan_id, plan = self._recorded({**p, 'plan_id': values.get('plan_id', p.get('plan_id'))}, identity)
            _, meta = await self._export(p, identity)
            if not has_marker(meta.get('description'), plan_id, plan):
                raise ValueError('Exported project copy lacks the recorded ownership marker')
            self._owned[identity_key] = plan_id
            return identity
        if mode == 'delete':
            plan_id, plan = self._recorded(p, identity)
            if self._owned.get(identity_key) != plan_id:
                raise ValueError('Project copy must be adopted from a verified export before deletion')
            if identity_key in self._attempted:
                raise ValueError('Project-copy deletion was already attempted; no write retry was made')
            manifest = await self._manifest(p, project, refresh=True)
            if (_TYPES[kind], identity['uuid']) not in manifest['blocks']:
                raise ValueError('Project copy is already absent; no deletion was made')
            references = project_references(manifest, identity['uuid'])
            if references:
                evidence = self.store.save('library-project-copy-references', {'identity': identity, 'references': references})
                raise ValueError(f'Project copy is still referenced by live schematic/PCB properties; inspect {evidence}')
            _, meta = await self._export(p, identity)
            if not has_marker(meta.get('description'), plan_id, plan):
                raise ValueError('Project-copy ownership marker changed before deletion')
            await self._scope(p, project)
            self._attempted.add(identity_key)
            try:
                return await self._workflows.library_api(p, 'delete_project', **identity, plan_id=plan_id)
            finally:
                self._manifests.pop(project, None)
                self._metadata_cache.pop(identity_key, None)
                self._owned.pop(identity_key, None)
        raise ValueError('Only bounded test-copy cleanup operations are supported for project libraries')
