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
    response = await server.call_tool(tool.name, dict(source=str(demo), copy=str(folder/'review.eprj3'),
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
