import hashlib
import json
from pathlib import Path
import shutil

import pytest

from exiaor_eda_mcp import project_edit as edit
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server
from exiaor_eda_mcp.project_commands import project_command
from test_jlc_review import demo
from test_project_edit import GRAPHIC, copy_host


@pytest.fixture
def exported(demo, tmp_path, copy_host):
    profile, page, calls = copy_host
    dest = tmp_path/'已验收'
    result = edit.edit(profile, demo, page['id'], data=GRAPHIC, token='a'*64, output=dest)
    assert result['receipt_sha256'] == hashlib.sha256((dest/'receipt.json').read_bytes()).hexdigest()
    assert calls == ['open', 'write', 'closed']
    return dest, result


async def test_verify_cli_mcp_and_moved_copy(exported, demo, tmp_path, copy_host, capsys):
    folder, result = exported
    profile, page, calls = copy_host
    folder = folder.rename(tmp_path/'换位置')
    digest = result['receipt_sha256']
    cmd = ['eprj3-verify', '--source', str(demo.parent), '--copy', str(folder)]
    assert project_command(cmd+['--expected-receipt-sha256', digest], profile) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked['state'] == 'consistent' and checked['document_id'] == page['id']
    assert checked['receipt_hash_checked'] and 'acceptance' not in checked
    assert not edit.verify(demo, folder)['receipt_hash_checked']
    server = create_server(Settings(profile, 18767, 'offline'))
    server.bind_authorization()
    tool = next(t for t in await server.list_tools() if t.name == 'eprj3_verify')
    assert tool.annotations.read_only_hint and not tool.annotations.destructive_hint and not tool.annotations.open_world_hint
    response = await server.call_tool(tool.name, dict(local_files='user_selected', source=str(demo), copy=str(folder/'review.eprj3'),
                                                        expected_receipt_sha256=digest))
    assert response.structured_content == checked and calls == ['open', 'write', 'closed']
    assert project_command(cmd+['--expected-receipt-sha256', 'f'*64], profile) == 2
    assert 'mismatch' in json.loads(capsys.readouterr().out)['message']


@pytest.mark.parametrize('field, value', [
    ('state', 'planned'), ('acceptance', 'done'), ('source_path_sha256', 'b'*64),
    ('document_id', []), ('schematic_id', None), ('source_page_sha256', 'b'*64),
    ('source_fingerprint', 'b'*64), ('output_fingerprint', 'c'*64), ('verified_page_sha256', 'd'*64),
    ('private_window_closed', 1), ('source_unchanged', 1), ('readback', {}), ('receipt_schema', None)])
def test_wrong_evidence_fails_even_without_external_hash(exported, demo, field, value):
    dest, _ = exported
    receipt = dest/'receipt.json'
    record = json.loads(receipt.read_bytes())
    record[field] = value
    receipt.write_text(json.dumps(record), encoding='utf8')
    with pytest.raises(ValueError):
        edit.verify(demo, dest)


def test_independent_hash_detects_receipt_replacement(exported, demo):
    dest, result = exported
    receipt = dest/'receipt.json'
    record = json.loads(receipt.read_bytes())
    record['output'] = 'Z:/untrusted/never-read.eprj3'
    receipt.write_text(json.dumps(record), encoding='utf8')
    # Only caller-specified file locations are used. Unpinned comparison cannot authenticate the receipt.
    assert not edit.verify(demo, dest)['receipt_hash_checked']
    with pytest.raises(ValueError, match='SHA-256 mismatch'):
        edit.verify(demo, dest, result['receipt_sha256'])
    receipt.write_text('{"state":0,"state":1}', encoding='utf8')
    with pytest.raises(ValueError, match='Duplicate'):
        edit.verify(demo, dest)
    receipt.unlink()
    with pytest.raises(ValueError, match='receipt.json'):
        edit.verify(demo, dest)


def test_source_location_and_hard_links(exported, demo, tmp_path):
    dest, _ = exported
    with pytest.raises(ValueError, match='separate'):
        edit.verify(demo, demo)
    other = shutil.copytree(demo.parent, tmp_path/'original')
    with pytest.raises(ValueError, match='location'):
        edit.verify(other, dest)
    (tmp_path/'linked.json').hardlink_to(dest/'receipt.json')
    with pytest.raises(ValueError, match='硬链接'):
        edit.verify(demo, dest)


@pytest.mark.parametrize('change', ['source', 'copy', 'target'])
def test_files_are_rehashed(exported, demo, copy_host, change):
    dest, result = exported
    _, page, calls = copy_host
    path = {'source': demo, 'copy': Path(result['output']), 'target': dest/page['file']}[change]
    path.write_bytes(path.read_bytes()+b'\n')
    with pytest.raises(ValueError, match='Source index|Copy fingerprint|Verified page'):
        edit.verify(demo, dest, result['receipt_sha256'])
    assert calls == ['open', 'write', 'closed']


def test_staged_receipt_must_pass_before_export(demo, tmp_path, copy_host, monkeypatch):
    profile, page, _ = copy_host
    original = edit._receipt_bytes
    monkeypatch.setattr(edit, '_receipt_bytes', lambda index: original(index)+b' ')
    with pytest.raises(ValueError, match='Receipt SHA-256 mismatch'):
        edit.edit(profile, demo, page['id'], data=GRAPHIC, token='a'*64, output=tmp_path/'rejected')
    assert not (tmp_path/'rejected').exists()


def test_followup_pins_previous_output_before_open(exported, demo, copy_host, capsys):
    folder, result = exported
    profile, page, calls = copy_host
    cmd = ['eprj3-edit', '--open-local', '--source', str(folder), '--document-id', page['id'],
           '--expected-source-fingerprint', result['output_fingerprint']]
    sheet = folder / page['file']
    sheet.write_bytes(sheet.read_bytes()+b'\n')
    assert project_command(cmd, profile) == 2
    assert 'Source fingerprint mismatch' in json.loads(capsys.readouterr().out)['message']
    assert calls == ['open', 'write', 'closed']


async def test_editor_matches_input_fingerprint_on_every_request(demo, copy_host):
    from mcp.server.mcpserver.exceptions import ToolError
    profile, page, calls = copy_host
    server = create_server(Settings(profile, 18767, 'offline'))
    server.bind_authorization()
    args = dict(local_open='user_confirmed', source=str(demo), document_id=page['id'], edit=GRAPHIC,
                expected_source_fingerprint=edit._inspect(demo)['fingerprint'])
    plan = (await server.call_tool('eprj3_edit', args)).structured_content
    assert plan['source_fingerprint'] == args['expected_source_fingerprint']
    assert plan['state'] == 'planned'
    args.update(review_token=plan['review_token'], output_dir=str(profile.parent/'unused'),
                expected_source_fingerprint='0'*64)
    with pytest.raises(ToolError, match='Source fingerprint mismatch'):
        await server.call_tool('eprj3_edit', args)
    assert calls == ['open', 'closed'] and not (profile.parent/'unused').exists()


def test_visibility_review_counts_survive_receipt_and_large_results(demo, tmp_path, copy_host, monkeypatch):
    from exiaor_eda_mcp import project_tools
    profile, page, calls = copy_host
    previous = edit.project_edit_session.run
    async def run(*args):
        result = await previous(*args)
        result['plan'] = dict(net_visibility_differences=[{'net': 'RETURN'}], data='x'*50000)
        if 'readback' in result:
            result['readback']['net_visibility_differences'] = [{'net': 'RETURN'}, {'net':'SIGNAL'}]
        return result
    monkeypatch.setattr(edit.project_edit_session, 'run', run)
    args = profile, edit.edit, profile, demo, page['id']
    preview = project_tools._bounded(*args, data=GRAPHIC)
    assert preview['net_display_review'] == {'plan':1}
    packed = project_tools._bounded(*args, data=GRAPHIC, token=preview['review_token'], output=tmp_path/'out')
    assert packed['response_mode'] == 'artifact' and packed['source_fingerprint'] == preview['source_fingerprint']
    assert packed['net_display_review'] == {'plan':1, 'readback':2}
    report = edit.verify(demo, packed['output'], packed['receipt_sha256'])
    assert report['output_fingerprint'] == packed['output_fingerprint']
    assert report['net_display_review'] == packed['net_display_review']
    assert calls.count('write') == 1


async def test_verify_reports_expected_errors_without_disclosing_private_exceptions(
        exported, demo, copy_host, monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError
    profile, _, _ = copy_host
    folder, _ = exported
    server = create_server(Settings(profile, 18767, 'offline'))
    server.bind_authorization()
    args = dict(local_files='user_selected', source=str(demo), copy=str(folder), expected_receipt_sha256='0'*64)
    with pytest.raises(ToolError, match='Receipt SHA-256 mismatch'):
        await server.call_tool('eprj3_verify', args)

    def unexpected(*args):
        raise ValueError('secret project data')
    monkeypatch.setattr(edit, 'verify', unexpected)
    with pytest.raises(ToolError) as exc:
        await server.call_tool('eprj3_verify', args)
    assert 'secret project data' not in str(exc.value)


@pytest.mark.parametrize('existing, proposed, blocked', [
    ('tp2', 'TP22', True), ('Tp22', 'TP22', True), ('TP12', 'TP22', False)])
def test_annotation_preflight_checks_old_and_new_designators_before_open(
        demo, copy_host, monkeypatch, existing, proposed, blocked):
    profile, page, calls = copy_host
    owner = next(c['id'] for c in page['components'] if c['ref']=='TP2')
    change = dict(primitive_id='label', parent_id=owner, key='Designator', value=proposed)
    request = dict(operation='annotation', changes=[change])
    original = edit._inspect(demo)
    original['pages'].append(dict(id='sibling', components=[dict(id=owner, ref=existing)]))
    if blocked:
        monkeypatch.setattr(edit, '_inspect', lambda _: original)
        with pytest.raises(edit.CopyError, match='unique across all pages'):
            edit.edit(profile, demo, page['id'], data=request)
        assert not calls
    else:
        from exiaor_eda_mcp.schematic_annotations import check_saved_designators
        check_saved_designators(original, page['id'], request['changes'])
        assert edit.edit(profile, demo, page['id'], data=request)['state'] == 'planned'
        assert calls == ['open', 'closed']
