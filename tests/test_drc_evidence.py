"""DRC must distinguish native evidence, missing detail and unknown formats."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp.engineering_values import drc_summary
from exiaor_eda_mcp.jobs import Jobs
from exiaor_eda_mcp.store import Store
from exiaor_eda_mcp.workflows import Workflows


def normalize(raw, kind='sch'):
    from exiaor_eda_mcp.drc import normalize_drc
    return normalize_drc(raw, kind)


def test_fatal_error_alias_is_an_electrical_error():
    summary = drc_summary([{'type': 'fatalError', 'count': 2}, {'type': 'warning', 'count': 20}])
    assert summary['errors'] == 2
    assert summary['warnings'] == 20
    assert summary['fully_accepted'] is False


def test_legacy_972_pcb_findings_need_attention_even_without_state():
    row = {'state': 'finished', 'operation': 'pcb.drc', 'result': {'count': 972, 'by_type': {'Connection Error': 962}}}
    jobs = object.__new__(Jobs)
    jobs.service = SimpleNamespace(store=SimpleNamespace(job=lambda _: deepcopy(row)))
    assert jobs.status('j')['requires_attention'] is True


def test_group_counts_do_not_duplicate_pcb_findings():
    rows = [{'errorType': 'Connection Error', 'objs': ['p1', 'p2'], 'net': 'GND',
             'explanation': {'str': 'disconnected'}, 'globalIndex': 1}]
    raw = [{'name': 'Errors', 'count': 1, 'list': [{'name': 'Connection', 'count': 1, 'list': rows}]}]
    result = normalize(raw, 'pcb')
    assert result['state'] == 'violations_found' and result['complete'] is True
    assert result['errors'] == result['total_count'] == result['count'] == 1
    assert result['by_type'] == {'Connection Error': 1}
    assert result['findings'][0]['groups'] == ['Errors', 'Connection']
    assert result['findings'][0]['objs'] == ['p1', 'p2']
    assert result['raw'] == raw


def test_v3_summary_reports_twenty_warnings_without_inventing_details():
    result = normalize([{'type': 'warn', 'count': 20}])
    assert result['state'] == 'violations_found'
    assert result['detail_level'] == 'summary_only'
    assert result['warnings'] == result['total_count'] == 20
    assert result['findings_count'] == 0 and not result['details_complete']
    assert result['detail_reason']


def test_v42_details_preserve_primitive_rule_sheet_and_net():
    raw = [{'type': 'fatalError', 'rule': 'OUT-OUT', 'net': 'A',
            'primitives': [{'primitiveId': 'u1p1', 'designator': 'U1', 'name': '1', 'sheet': 'sheet1'}]}]
    result = normalize(raw)
    assert result['detail_level'] == 'itemized' and result['errors'] == 1
    assert result['findings'][0]['severity'] == 'fatal'
    assert result['findings'][0]['type'] == 'fatalError'
    assert result['findings'][0]['primitives'] == raw[0]['primitives']


@pytest.mark.parametrize('raw', [True, False, {}, {'errors': []}, ['unrecognized'], [{'type': 'warn', 'count': True}],
                               [{'type': 'fatalError', 'count': -1}], [{'name': 'unknown'}], [[]], [{'list': []}]])
def test_unknown_values_never_become_a_zero_violation_pass(raw):
    result = normalize(raw)
    assert result['state'] == 'incomplete'
    assert result['detail_level'] == 'unknown_format'
    assert result['errors'] is None and result['total_count'] is None
    assert result['requires_attention']


def test_absent_data_is_unavailable_but_explicit_empty_array_is_clear():
    assert normalize(None)['state'] == 'unavailable'
    assert normalize([])['state'] == 'no_violations'
    assert normalize([])['total_count'] == 0


@pytest.mark.parametrize('raw', [
    [{'name': 'Errors', 'count': 4, 'list': []}],
    [{'name': 'Errors', 'count': 0, 'list': [{'errorType': 'Connection Error', 'explanation': 'x'}]}],
    [{'type': 'warn', 'count': 1}, {'type': 'warn', 'rule': 'R', 'primitives': []}],
    [{'type': 'warn', 'count': 0}, {'unexpected': 'format'}],
    [{'type': 'error', 'rule': 'R', 'primitives': [{'name': 'missing identity'}]}],
])
def test_count_mismatch_mixed_or_partial_results_are_incomplete(raw):
    result = normalize(raw, 'pcb' if 'name' in raw[0] else 'sch')
    assert result['state'] == 'incomplete' and not result['complete']
    assert result['completeness_issues']
    assert result['raw'] == raw


def test_nested_drc_and_incomplete_results_require_job_attention():
    row = {'state': 'finished', 'result': {'state': 'routed', 'drc': {'count': 972, 'by_type': {'Connection Error': 962}}}}
    jobs = object.__new__(Jobs)
    jobs.service = SimpleNamespace(store=SimpleNamespace(job=lambda _: deepcopy(row)))
    assert jobs.status('j')['requires_attention']
    row['result'] = {'state': 'electrical_pass', 'drc': [{'type': 'fatalError', 'rule': 'R', 'primitives': []}]}
    assert jobs.status('j')['requires_attention']
    row['result'] = {'state': 'incomplete', 'count': 0}
    assert jobs.status('j')['requires_attention']


def test_legacy_clear_count_summary_does_not_invent_attention():
    row = {'state': 'finished', 'result': {'state': 'electrical_pass', 'drc': [],
           'drc_summary': {'detail_level': 'summary_only', 'errors': 0, 'warnings': 0, 'fully_accepted': False}}}
    jobs = object.__new__(Jobs)
    jobs.service = SimpleNamespace(store=SimpleNamespace(job=lambda _: deepcopy(row)))
    assert jobs.status('j')['requires_attention'] is False


class NativeDRC:
    """Only the host API is replaced; capture, fingerprint, workflow and storage are real."""
    def __init__(self, tmp_path, raw, kind='sch', change=False, fail=False):
        self.store = Store(tmp_path)
        self.extensions = {'s': {'document': {'id': 'doc', 'project_id': 'project'}}}
        self.raw, self.kind, self.change, self.fail = raw, kind, change, fail
        self.checked = False
        self.paths = []

    async def call(self, session, operation, p):
        assert session == 's' and operation == 'api.call'
        path = p['path']; self.paths.append(path)
        if path == 'sys_FileManager.getDocumentSource':
            doc_type = 'PCB' if self.kind == 'pcb' else 'SCH_PAGE'
            x = 20 if self.change and self.checked else 10
            return ('{"type":"DOCHEAD"}||{"uuid":"doc","docType":"' + doc_type + '"}|\n'
                    '{"type":"TEXT","id":"t"}||{"x":' + str(x) + ',"value":"test"}|')
        if path in ('sch_PrimitiveComponent.getAll', 'sch_PrimitiveComponent.getAllPrimitiveId'):
            return []  # This native source has TEXT only; component coverage is exactly empty.
        if path == 'sys_Environment.getEditorCurrentVersion':
            return '3.2.149.88089769'
        if path == self.kind + '_Drc.check':
            assert p['args'] == [False, False, True]
            self.checked = True
            if self.fail:
                raise RuntimeError('native check unavailable')
            return deepcopy(self.raw)
        raise AssertionError('Unexpected host call: ' + path)


@pytest.mark.asyncio
async def test_direct_drc_persists_evidence_with_version_and_fingerprint_without_netlist(tmp_path):
    from exiaor_eda_mcp.drc_workflows import run_drc, findings
    host = NativeDRC(tmp_path, [{'type': 'warn', 'count': 20}])
    w = Workflows(host)
    result = await run_drc(w, {'session': 's', 'document_id': 'doc', 'project_id': 'project'})
    assert result['state'] == 'violations_found' and result['host_version'] == '3.2.149.88089769'
    assert result['fingerprint'] == result['after_fingerprint']
    assert result['document']['id'] == 'doc' and 'raw' not in result
    assert host.store.get(result['artifact_id'])['raw'] == [{'type': 'warn', 'count': 20}]
    page = findings(w, {'artifact_id': result['artifact_id']})
    assert page['items'] == [] and page['detail_level'] == 'summary_only'
    assert not any('Netlist' in path for path in host.paths)


@pytest.mark.asyncio
async def test_changed_document_keeps_raw_evidence_but_never_claims_consistency(tmp_path):
    from exiaor_eda_mcp.drc_workflows import run_drc
    host = NativeDRC(tmp_path, [], change=True)
    result = await run_drc(Workflows(host), {'session': 's', 'document_id': 'doc'})
    assert result['state'] == 'incomplete' and result['current_state_verified'] is False
    assert result['fingerprint'] != result['after_fingerprint']
    assert host.store.get(result['artifact_id'])['raw'] == []


@pytest.mark.asyncio
async def test_wrong_document_type_is_rejected_before_native_check(tmp_path):
    from exiaor_eda_mcp.drc_workflows import run_drc
    host = NativeDRC(tmp_path, [], kind='pcb')
    with pytest.raises(ValueError, match='schematic'):
        await run_drc(Workflows(host), {'session': 's', 'document_id': 'doc'})
    assert not host.checked


@pytest.mark.asyncio
async def test_native_failure_is_persisted_as_unavailable(tmp_path):
    from exiaor_eda_mcp.drc_workflows import run_drc
    host = NativeDRC(tmp_path, [], fail=True)
    result = await run_drc(Workflows(host), {'session': 's', 'document_id': 'doc'})
    assert result['state'] == 'unavailable' and result['requires_attention']
    assert host.store.get(result['artifact_id'])['error'] == 'native check unavailable'


def test_findings_filters_then_pages_without_losing_native_identity(tmp_path):
    from exiaor_eda_mcp.drc_workflows import findings
    store = Store(tmp_path)
    raw = [{'type': 'warn', 'rule': 'R', 'net': 'GND', 'primitives': [{'primitiveId': 'u1', 'sheet': 's1'}]},
           {'type': 'error', 'rule': 'R', 'net': 'GND', 'primitives': [{'primitiveId': 'u1', 'sheet': 's2'}]},
           {'type': 'error', 'rule': 'OTHER', 'net': 'VCC', 'primitives': [{'primitiveId': 'u2'}]}]
    artifact = store.save('schematic-drc', {**normalize(raw), 'document': {'id': 'd'}, 'fingerprint': 'fp'})
    w = SimpleNamespace(store=store)
    page = findings(w, {'artifact_id': artifact, 'object_id': 'u1', 'net': 'GND', 'limit': 1})
    assert page['total'] == 2 and page['next_offset'] == 1
    assert page['items'][0]['primitives'][0]['sheet'] == 's1'
    page = findings(w, {'artifact_id': artifact, 'severity': 'error', 'error_type': 'R'})
    assert page['total'] == 1 and page['items'][0]['primitives'][0]['sheet'] == 's2'
    with pytest.raises(ValueError):
        findings(w, {'artifact_id': artifact, 'limit': 51})
    other = store.save('not-drc', {'findings': []})
    with pytest.raises(ValueError, match='DRC'):
        findings(w, {'artifact_id': other})


@pytest.mark.asyncio
async def test_circuit_verification_never_passes_fatal_or_unknown_drc(tmp_path):
    host = NativeDRC(tmp_path, [])
    w = Workflows(host)
    assembly = host.store.save('circuit-assembly', {'document': host.extensions['s']['document'], 'parts': {}})
    async def netlist(p):
        return {'components': {}}
    w.netlist = netlist
    for raw, expected in [([{'type': 'fatalError', 'count': 1}], 'electrical_failed'),
                          ([{'type': 'fatalError', 'rule': 'R', 'primitives': []}], 'electrical_failed'),
                          ([{'mystery': 0}], 'incomplete')]:
        host.raw = raw
        result = await w.circuit_verify({'session': 's', 'document_id': 'doc', 'assembly_id': assembly})
        assert result['state'] == expected


@pytest.mark.asyncio
async def test_design_review_detects_fatal_itemized_native_findings(tmp_path):
    host = NativeDRC(tmp_path, [{'type': 'fatalError', 'rule': 'OUT-OUT', 'primitives': []}])
    host.jobs = SimpleNamespace(checkpoint=lambda *a, **k: None)
    w = Workflows(host)
    async def semantic_snapshot(p):
        return {**await w.capture(p), 'devices': [], 'project_netlist': {'components': {}}, 'warnings': []}
    w.semantic_snapshot = semantic_snapshot
    result = await w.design_review({'session': 's', 'document_id': 'doc'})
    assert result['state'] == 'needs_attention'
    assert result['native_drc']['detail_level'] == 'itemized'
    assert result['native_drc']['errors'] == 1
    assert 'raw' not in result['native_drc'] and 'findings' not in result['native_drc']
    saved = host.store.get(result['review_id'])
    assert saved['native_drc']['raw'] == host.raw
