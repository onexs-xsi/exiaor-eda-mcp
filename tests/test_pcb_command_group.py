import json
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service import Service


GROUP = 'apigroup-fixture'
DOCUMENT = {'id': 'fixture', 'project_id': 'authorized', 'type': 3, 'tab_id': 'fixture@authorized'}
NATIVE_DOCUMENT = {'uuid': 'fixture', 'parentProjectUuid': 'authorized', 'documentType': 3}
BEFORE = [
    ('LINE', 'first', {'net': '3V3', 'zIndex': 2, 'x1': 0, 'x2': 10}),
    ('LINE', 'second', {'net': '3V3', 'zIndex': 4, 'x1': 10, 'x2': 20}),
    ('LINE', 'branch', {'net': '3V3', 'zIndex': 7, 'x1': 10, 'x2': 16}),
    ('VIA', 'via', {'net': '3V3', 'x': 16}),
    ('TEARDROP', 'drop', {'parentId': 'branch', 'layerId': 1}),
]
AFTER_INCOMPLETE = [
    ('LINE', 'merged', {'net': '3V3', 'zIndex': 4, 'x1': 0, 'x2': 20}),
    ('LINE', 'branch', {'net': '3V3', 'zIndex': -1, 'x1': 10, 'x2': 16}),
    ('VIA', 'via', {'net': '3V3', 'x': 16}),
]


class FixtureHost:
    def __init__(self, tmp_path, rolled_back=None):
        self.service = Service(Settings(tmp_path, 0, 'isolated'))
        self.service.extensions['s'] = {'instance_id': 'fixture-host', 'document': dict(DOCUMENT), 'version': '0.2.54'}
        self.service.activate_target = AsyncMock()
        self.service.call = self.call
        self.records = deepcopy(BEFORE)
        self.calls = []
        self.rolled_back = deepcopy(BEFORE if rolled_back is None else rolled_back)
        self.export_clock = 0
        self.board_origin = 0

    async def call(self, session, action, p):
        assert session == 's' and action == 'api.call'
        path = p['path']
        self.calls.append(path)
        if path == 'dmt_SelectControl.getCurrentDocumentInfo':
            return dict(NATIVE_DOCUMENT, **{'uuid': self.service.extensions[session]['document']['id']})
        if path == 'sys_FileManager.getDocumentSource':
            self.export_clock += 1
            heads = [('DOCHEAD', None, {'uuid': 'fixture', 'docType': 'PCB',
                                       'updateTime': self.export_clock, 'boardOrigin': self.board_origin})]
            return ''.join(json.dumps({'type': typ, **({'id': identity} if identity else {})})
                           + '||' + json.dumps(props) + '|\n' for typ, identity, props in heads + self.records)
        if path == 'pcb_Document.beginCommandGroup':
            return {'groupId': GROUP}
        if path == 'pcb_Document.rollbackCommandGroup':
            assert p['args'] == [GROUP]
            self.records = deepcopy(self.rolled_back)
            return True
        if path == 'pcb_Document.commitCommandGroup':
            return True
        if path == 'sys_FileManager.setDocumentSource':
            self.records = deepcopy(BEFORE)
            return True
        raise AssertionError(path)

    async def group(self, name, args):
        return await self.service.dispatch('api.call', {
            'session': 's', 'document_id': 'fixture', 'path': 'pcb_Document.' + name,
            'args': args, 'allow_write': True,
        })


async def test_acknowledged_rollback_with_derived_copper_changes_is_not_verified(tmp_path):
    host = FixtureHost(tmp_path, AFTER_INCOMPLETE)
    try:
        assert (await host.group('beginCommandGroup', ['fixture']))['groupId'] == GROUP
        host.records = []
        result = await host.group('rollbackCommandGroup', [GROUP])
        assert result['state'] == 'verification_failed' and result['native_ack'] is True
        assert result['record_delta']['TEARDROP'] == {'removed': 1, 'added': 0, 'changed': 0}
        assert result['record_delta']['LINE'] == {'removed': 2, 'added': 1, 'changed': 1}
        assert result['after_fingerprint'] != result['before_fingerprint']
        assert host.service.store.get(result['backup_id'])['document']['id'] == 'fixture'
        assert host.service.store.get(result['after_artifact_id'])['fingerprint'] == result['after_fingerprint']
        assert await host.group('rollbackCommandGroup', [GROUP]) == result
        assert host.calls.count('pcb_Document.rollbackCommandGroup') == 1
        assert 'sys_FileManager.setDocumentSource' not in host.calls
    finally:
        host.service.store.db.close()


async def test_matching_native_records_certify_fixture_rollback(tmp_path):
    host = FixtureHost(tmp_path, list(reversed(BEFORE)))
    try:
        await host.group('beginCommandGroup', ['fixture'])
        host.records = []
        result = await host.group('rollbackCommandGroup', [GROUP])
        assert result['state'] == 'verified' and result['native_ack'] is True
        assert result['before_fingerprint'] == result['after_fingerprint']
        assert result['record_delta'] == {}
    finally:
        host.service.store.db.close()


async def test_controlled_restore_requires_exact_failed_rollback_source(tmp_path):
    host = FixtureHost(tmp_path, AFTER_INCOMPLETE)
    try:
        await host.group('beginCommandGroup', ['fixture'])
        host.records = []
        result = await host.group('rollbackCommandGroup', [GROUP])
        args = result['restore']['parameters']
        host.records.append(('VIA', 'other-edit', {'x': 30}))
        with pytest.raises(ValueError, match='fingerprint'):
            await host.service.dispatch('document.restore', args)
        assert 'sys_FileManager.setDocumentSource' not in host.calls
        host.records = deepcopy(AFTER_INCOMPLETE)
        host.board_origin = 50  # The normal content fingerprint ignores DOCHEAD properties.
        with pytest.raises(ValueError, match='reviewed rollback fingerprint'):
            await host.service.dispatch('document.restore', args)
        assert 'sys_FileManager.setDocumentSource' not in host.calls
        host.board_origin = 0
        restored = await host.service.dispatch('document.restore', args)
        assert restored['state'] == 'completed'
        assert restored['fingerprint'] == result['before_fingerprint']
        assert host.calls.count('sys_FileManager.setDocumentSource') == 1
    finally:
        host.service.store.db.close()


async def test_untracked_rollback_ack_does_not_claim_full_restore(tmp_path):
    host = FixtureHost(tmp_path)
    try:
        result = await host.group('rollbackCommandGroup', [GROUP])
        assert result['state'] == 'unverified'
        assert result['native_ack'] is True and 'restore' not in result
    finally:
        host.service.store.db.close()


async def test_field_shape_reports_all_derived_copper_and_route_differences(tmp_path):
    tracks = [('LINE', f'branch-{i}', {'net': '3V3', 'zIndex': i, 'x1': i, 'x2': i + 5}) for i in range(11)]
    vias = [('VIA', f'via-{i}', {'net': '3V3', 'x': i}) for i in range(6)]
    drops = [('TEARDROP', f'drop-{i}', {'layerId': 1}) for i in range(15)]
    merged = AFTER_INCOMPLETE[:1]
    restored_tracks = [(kind, identity, {**props, 'zIndex': -1}) for kind, identity, props in tracks]
    host = FixtureHost(tmp_path, merged + restored_tracks + vias)
    try:
        host.records = BEFORE[:2] + tracks + vias + drops
        await host.group('beginCommandGroup', ['derived-copper fixture'])
        host.records = merged
        result = await host.group('rollbackCommandGroup', [GROUP])
        assert result['state'] == 'verification_failed'
        assert result['record_delta'] == {
            'LINE': {'removed': 2, 'added': 1, 'changed': 11},
            'TEARDROP': {'removed': 15, 'added': 0, 'changed': 0},
        }
        assert sum(sum(delta.values()) for delta in result['record_delta'].values()) == 29
    finally:
        host.service.store.db.close()


async def test_closed_group_cannot_rollback_after_commit(tmp_path):
    host = FixtureHost(tmp_path)
    try:
        await host.group('beginCommandGroup', ['fixture'])
        assert await host.group('commitCommandGroup', [GROUP]) is True
        with pytest.raises(ValueError, match='already dispatched or closed'):
            await host.group('rollbackCommandGroup', [GROUP])
        assert 'pcb_Document.rollbackCommandGroup' not in host.calls
    finally:
        host.service.store.db.close()
