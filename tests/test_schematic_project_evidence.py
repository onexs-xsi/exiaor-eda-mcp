"""Exact-project native exports and their boundary with folder persistence."""
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
import zipfile

import pytest

from exiaor_eda_mcp import schematic_project_evidence as proof
from exiaor_eda_mcp import schematic_annotations


TARGET = dict(verification='project_export', project_id='p', document_id='a')
HEAD = '{"type":"DOCHEAD"}||{"docType":"SCH_PAGE","uuid":"a"}|'
META = '{"type":"META","id":"META"}||{"title":"Page","schematic":"s"}|'
LINE = '{"type":"LINE","id":"line"}||{"startX":20,"endX":30,"lineGroup":"wire"}|'
WIRE = '{"type":"WIRE","id":"wire"}||{"strokeWidth":1}|'
NET = '{"type":"ATTR","id":"net"}||{"key":"NET","parentId":"wire","value":"SIGNAL","valueVisible":true}|'
SOURCE = '\n'.join((HEAD, LINE, WIRE, NET))


def export(src=SOURCE, meta=META, title='sample'):
    body = io.BytesIO()
    with zipfile.ZipFile(body, 'w') as z:
        z.writestr('project2.json', json.dumps(dict(title=title)))
        z.writestr('sample.epru', src + '\n' + meta)
    return body.getvalue()


def workflow(raw, *, folder=False, drift=False):
    titles = iter(['sample', 'other' if drift else 'sample'])
    async def api(p, path, args=None):
        if path == 'sch_SourceDocument.getPersistState':
            return dict(ok=True, value=dict(isFolder=folder))
        if path == 'dmt_Project.getCurrentProjectInfo':
            return dict(uuid='p', friendlyName=next(titles))
        assert path == 'sys_FileManager.getProjectFileByProjectUuid'
        assert args == ['p', 'exiaor_eda_mcp_schematic_check', {'$undefined': True}, 'epro2']
        return raw
    return SimpleNamespace(api=api, check_target=AsyncMock(return_value=dict(documentType=1, tabId='a@p')))


@pytest.mark.parametrize('fault', ['folder', 'missing', 'title', 'project', 'other', 'group',
                                    'duplicate', 'bad_meta', 'deleted', 'storage', 'tampered', None])
async def test_export_must_have_stable_scope_and_exact_page(fault):
    src = {'duplicate': SOURCE + '\n' + SOURCE, 'other': SOURCE.replace('"a"', '"b"'),
           'deleted': SOURCE + '\n{"type":"DELETE_DOC","id":"x"}||{"isDelete":true}|',
           'tampered': SOURCE.replace('SIGNAL', 'UNKNOWN')}.get(fault, SOURCE)
    meta = {'bad_meta': '', 'group': META.replace('"s"', '"other"')}.get(fault, META)
    raw = b'' if fault == 'missing' else export(src, meta, 'other' if fault == 'title' else 'sample')
    w = workflow(raw, drift=fault == 'project', folder={'folder': True, 'storage': 0}.get(fault, False))
    if fault:
        with pytest.raises(ValueError):
            await proof.compare_export(w, TARGET, 's', SOURCE)
    else:
        reply = await proof.compare_export(w, TARGET, 's', SOURCE)
        assert reply['objects'] == 3 and len(reply['exported_page_digest']) == 64
        assert reply['net_visibility_differences'] == [] and 'SIGNAL' not in json.dumps(reply)


@pytest.mark.parametrize('change', [
    ('"line"', '"other"'), ('"startX":20', '"startX":21'), ('SIGNAL', 'OTHER'),
    ('"parentId":"wire"', '"parentId":"other"'), ('"strokeWidth":1', '"strokeWidth":2'),
    ('"valueVisible":true', '"valueVisible":null'), ('"lineGroup":"wire"', '"lineGroup":"other"'),
])
def test_export_projection_never_normalizes_changed_geometry_values_or_ownership(change):
    archive = proof._unpack(export(SOURCE.replace(*change)), 'p', 'sample')
    with pytest.raises(ValueError, match='export'):
        proof.projection(SOURCE, archive['SCH_PAGE']['a'])


def test_net_visibility_divergence_is_reported_and_cannot_change_between_exports():
    stored = proof._unpack(export(SOURCE.replace('true', 'false')), 'p', 'sample')['SCH_PAGE']['a']
    comparison = proof.projection(SOURCE, stored)
    assert comparison['net_visibility_differences'] == ['net']
    stored['ATTR']['net']['valueVisible'] = True
    assert proof.projection(SOURCE, stored)['exported_page_digest'] != comparison['exported_page_digest']
    with pytest.raises(ValueError):
        proof.projection(SOURCE.replace('true', 'false'), stored)


@pytest.mark.parametrize('fault', [None, 'origin', 'field', 'type', 'max', 'id', 'extra'])
def test_only_default_canvas_and_known_export_counters_are_non_geometry(fault):
    canvas = dict(originX=1 if fault == 'origin' else 0, originY=0)
    src = SOURCE + '\n{"type":"CANVAS","id":"CANVAS"}||' + json.dumps(canvas) + '|'
    stored = proof._unpack(export(), 'p', 'sample')['SCH_PAGE']['a']
    counter = dict(dataType='WIRE', max=1)
    stored['ELE_PLACEHOLDER'] = {'other' if fault == 'id' else 'placeholder4': counter}
    if fault == 'max': counter['max'] = True
    if fault == 'field': counter['x'] = 2
    if fault == 'type': counter['dataType'] = 'unknown'
    if fault == 'extra': stored['LINE']['another'] = {}
    if fault:
        with pytest.raises(ValueError):
            proof.projection(src, stored)
    else:
        before = proof.projection(src, stored)
        counter['max'] += 1
        assert proof.projection(src, stored)['exported_page_digest'] != before['exported_page_digest']


@pytest.mark.parametrize('fault', [None, 'visible', 'field', 'text', 'owner', 'unicode', 'witness', 'count'])
def test_hidden_description_requires_one_triplet_and_native_export_agreement(fault):
    exact = 'A部B'
    live = dict(key='Description', value='A���B', parentId='part', x=None, y=None, valueVisible=None)
    if fault == 'visible': live['valueVisible'] = True
    if fault == 'field': live['key'] = 'Designator'
    if fault == 'text': live['value'] = 'A���C'
    if fault == 'unicode': exact = 'A1B'
    if fault == 'count': live['value'] = 'A��B'
    source = HEAD + '\n{"type":"ATTR","id":"desc"}||' + json.dumps(live) + '|'
    stored = dict(ATTR={'desc':dict(live, value=exact)})
    native = [dict(PrimitiveId='other' if fault == 'owner' else 'part', ComponentType='part',
                   OtherProperty=dict(Description='different' if fault == 'witness' else exact))]
    if fault:
        with pytest.raises(ValueError):
            proof.projection(source, stored, native)
    else:
        assert proof.projection(source, stored, native)['verified_description_differences'] == ['desc']
        assert stored['ATTR']['desc']['value'] == exact


@pytest.mark.parametrize('value', [True, None, 'auto', 'cloud', 'editor', 0, ['folder']])
def test_verification_choice_is_explicit(value):
    with pytest.raises(ValueError):
        proof.mode(dict(verification=value))


async def test_no_silent_export_fallback_on_missing_local_index():
    w = workflow(export())
    w.service = SimpleNamespace(cli_host=SimpleNamespace(active_index=AsyncMock(side_effect=ValueError('no path'))))
    with pytest.raises(ValueError, match='no path'):
        await proof.location(w, dict(project_id='p', document_id='a'))
    w.check_target.assert_not_awaited()


@pytest.mark.parametrize('fault', ['missing', 'foreign', 'duplicate', 'conflict', 'orphan', 'owner', None])
async def test_rename_checks_all_exported_sheets_against_the_project_tree(monkeypatch, fault):
    def page(id1, ref):
        return {'COMPONENT': {id1: {}}, 'ATTR': {id1: dict(key='Designator', value=ref, parentId=id1)},
                'META': {'META': dict(schematic='s')}}
    docs = {'SCH_PAGE': {'a': page('c', 'R1'), 'b': page('other', 'R2' if fault == 'conflict' else 'R4')}}
    if fault == 'orphan':
        docs['SCH_PAGE']['b']['COMPONENT'].clear()
    monkeypatch.setattr(proof, 'documents', AsyncMock(return_value=docs))
    items = ['a'] if fault == 'missing' else ['a', 'a'] if fault == 'duplicate' else ['a', 'b']
    pages = [dict(uuid=item, parentSchematicUuid='z' if fault == 'owner' else 's') for item in items]
    w = SimpleNamespace(api=AsyncMock(return_value=[dict(uuid='s', parentProjectUuid=(
        'q' if fault == 'foreign' else 'p'), page=pages)]))
    check = schematic_annotations._coverage(w, TARGET, (), 's', [], {'c': ('R1', 'R2')})
    if fault:
        with pytest.raises(ValueError):
            await check
    else:
        await check
