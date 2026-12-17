"""Inventory, preview and export a verified schematic-only copy of a folder project."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, ValidationError

from . import copy_steps, eprj3, jlc_cli, jlc_hidden as host, jlc_review, project_edit_session
from .build_info import runtime_build_info
from .mcp_models import ComponentTransform, Contract, GraphicEdit, Identifier, WireEdit, payload
from .project_edit_session import CopyError
from .usage_reporting import identity


class Graphics(Contract):
    operation: Literal['graphics']
    changes: list[GraphicEdit] = Field(min_length=1, max_length=100)


class Wires(Contract):
    operation: Literal['wire']
    changes: list[WireEdit] = Field(min_length=1, max_length=32)


class Transform(Contract):
    operation: Literal['transform']
    routing: Literal['chains','tails'] = 'chains'
    changes: list[ComponentTransform] = Field(min_length=1, max_length=100)


class Remove(Contract):
    operation: Literal['remove']
    primitive_ids: list[Identifier] = Field(min_length=1, max_length=32)


class AnnotationChange(Contract):
    primitive_id: str = Field(min_length=1, max_length=128)
    parent_id: str = Field(min_length=1, max_length=128)
    key: Literal['Designator', 'Name', 'NET']
    value: str | None = Field(default=None, min_length=1, max_length=128)
    x: int | float | None = None
    y: int | float | None = None
    keyVisible: bool | None = None
    valueVisible: bool | None = None


class Annotations(Contract):
    operation: Literal['annotation']
    changes: list[AnnotationChange] = Field(min_length=1, max_length=32)


EditRequest = Annotated[Graphics | Wires | Transform | Remove | Annotations | copy_steps.Module
                        | copy_steps.Step, Field(discriminator='operation')]
EDIT = TypeAdapter(EditRequest)


def validate(data):
    if data is None:
        return None
    try:
        request = payload(EDIT.validate_python(data))
    except ValidationError as exc:
        errors = exc.errors(include_input=False,include_url=False,include_context=False)
        detail = ', '.join('.'.join(map(str, row['loc']))+' ('+row['type']+')' for row in errors[:8])
        raise ValueError('Invalid edit fields: ' + detail) from None
    if request['operation'] == 'annotation':
        from .schematic_annotations import validate as validate_annotations
        validate_annotations(request['changes'])
    return request


def _destination(source, output):
    path = eprj3._local_path(output)
    eprj3._check_path(path.parent)
    if os.path.lexists(path) or path.is_relative_to(source.parent):
        raise CopyError('Choose a new output directory outside the original project')
    return path


def _inspect(index):
    report = eprj3.inspect_eprj3(index, allow_empty=True)
    if report['state'] != 'complete' or not 1 <= len(report['pages']) <= 16:
        raise CopyError('A complete local schematic index with 1..16 pages is required')
    return report


def _compare(original, current, changed=None):
    old = {p['id']:p for p in original['pages']}
    pages = {p['id']:p for p in current['pages']}
    # The schematic-only index detaches the input's board association.
    groups = {r['id']: r['name'] for r in original['schematics']}
    if (pages.keys() != old.keys() or groups != {r['id']: r['name'] for r in current['schematics']}
            or current['boards'] or current['pcbs'] or any(r.get('board') for r in current['schematics'])
            or any(old[k] != p for k,p in pages.items() if k != changed)):
        raise CopyError('Unexpected page, group or sibling content change')
    if changed is not None:
        if (old[changed]['sha256'] == pages[changed]['sha256']
                or any(old[changed][field] != pages[changed][field] for field in ('file','name','schematic'))):
            raise CopyError('Edited page did not retain its identity or has no saved delta')


def _target_digest(report, document):
    return next(page['sha256'] for page in report['pages'] if page['id'] == document)


RECEIPT_SCHEMA = 'exiaor.copy-receipt.v1'


def _source_key(source):
    return hashlib.sha256(os.fsencode(os.path.normcase(str(source)))).hexdigest()


def _receipt_bytes(index):
    from .tool_commands import INPUT_LIMIT
    try:
        return eprj3._read(index.parent / 'receipt.json', INPUT_LIMIT)
    except OSError as exc:
        raise CopyError('Cannot read receipt.json beside the copy index') from exc


def _display_review(result):
    counts = {}
    for phase in ('plan', 'readback'):
        details = result.get(phase)
        rows = details.get('net_visibility_differences') if isinstance(details, dict) else None
        if isinstance(rows, list) and rows:
            counts[phase] = len(rows)
    return {'net_display_review': counts} if counts else {}


def verify(path, copy, expected_receipt_sha256=None):
    """Recheck saved files only. Never use the output path supplied by a receipt."""
    from .tool_commands import _read_json
    if expected_receipt_sha256 is not None and (
            not isinstance(expected_receipt_sha256, str) or not re.fullmatch('[0-9a-f]{64}', expected_receipt_sha256)):
        raise CopyError('Expected receipt SHA-256 must be 64 lowercase hex digits')
    source = eprj3.resolve_project_file(path)
    index = eprj3.resolve_project_file(copy)
    if index.parent.is_relative_to(source.parent) or source.parent.is_relative_to(index.parent):
        raise CopyError('Choose separate source and copy folders')
    raw = _receipt_bytes(index)
    digest = hashlib.sha256(raw).hexdigest()
    if expected_receipt_sha256 is not None and digest != expected_receipt_sha256:
        raise CopyError('Receipt SHA-256 mismatch')
    receipt = _read_json(raw)
    if receipt.get('receipt_schema') != RECEIPT_SCHEMA:
        raise CopyError('Unsupported copy receipt. Use a copy exported with shutdown verification')
    proof = receipt.get('readback')
    if (receipt.get('state') != 'verified' or receipt.get('acceptance') != 'verified_persistence'
            or receipt.get('source_unchanged') is not True or receipt.get('private_window_closed') is not True
            or not isinstance(proof, dict) or any(proof.get(k) is not True for k in
                ('closed', 'reopened', 'current_state_verified', 'persistence_verified'))):
        raise CopyError('The receipt lacks complete native readback evidence')
    if receipt.get('source_path_sha256') != _source_key(source):
        raise CopyError('Original source location mismatch')
    original = _inspect(source)
    if receipt.get('source_fingerprint') != original['fingerprint']:
        raise CopyError('Source index or sheets changed since review')
    doc = receipt.get('document_id')
    page = next((p for p in original['pages'] if p['id'] == doc), None)
    if (not page or receipt.get('schematic_id') != page['schematic']
            or receipt.get('source_page_sha256') != page['sha256']):
        raise CopyError('Receipt does not identify the original page')
    current = _inspect(index)
    _compare(original, current, doc)
    target = _target_digest(current, doc)
    if receipt.get('verified_page_sha256') != target:
        raise CopyError('Verified page SHA-256 mismatch')
    if receipt.get('output_fingerprint') != current['fingerprint']:
        raise CopyError('Copy fingerprint mismatch')
    if _receipt_bytes(index) != raw:
        raise CopyError('Receipt changed during verification')
    return dict(state='consistent', data_source='disk', document_id=doc, schematic_id=page['schematic'],
                source_fingerprint=original['fingerprint'], output_fingerprint=current['fingerprint'],
                verified_page_sha256=target, unchanged_pages=len(current['pages'])-1,
                receipt_sha256=digest, receipt_hash_checked=expected_receipt_sha256 is not None,
                **_display_review(receipt),
                scope='Local index, schematic sheets and receipt consistency only. No signature, native reopen or ERC.')


def _publish(index, completed, destination, source, evidence, authorized):
    # Rebuild a small index from the verified sheets. No host caches or user
    # configuration are carried over. Stage completely before the final rename.
    with TemporaryDirectory(dir=destination.parent, prefix='exiaor-output-') as tmp:
        staged = Path(tmp) / 'schematic'
        staged.mkdir()
        copy = jlc_review._copy(index, completed, staged)
        staged_report = _inspect(copy)
        _compare(completed, staged_report)
        result = dict(**evidence, receipt_schema=RECEIPT_SCHEMA, output=str(destination / copy.name),
                      output_fingerprint=staged_report['fingerprint'])
        raw = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')
        with (staged / 'receipt.json').open('xb') as stream:
            stream.write(raw)
        # The digest is returned separately so clients can pin it outside the exported directory.
        result['receipt_sha256'] = hashlib.sha256(raw).hexdigest()
        verify(source, copy, result['receipt_sha256'])
        _destination(source, destination)
        if not authorized():
            raise PermissionError('Authorization withdrawn before publishing the copy')
        staged.rename(destination)
    return result


def edit(profile, path, document, *, data=None, token=None, output=None, allow_remove=False,
         allow_connectivity=False, cancel=None, expected_source_fingerprint=None):
    deadline = monotonic() + 600
    grant = identity(profile)
    def authorized():
        return bool(grant and (cancel is None or not cancel.is_set()) and monotonic() < deadline
                    and identity(profile) == grant)
    host.checkpoint(cancel, deadline)
    if not authorized():
        raise PermissionError('Authorization is required for private CLI editing')
    if type(allow_remove) is not bool or type(allow_connectivity) is not bool:
        raise CopyError('Explicit boolean approvals required')
    request = validate(data)
    if ((token is None) != (output is None) or token is not None and (
            request is None or not isinstance(token,str) or not re.fullmatch('[0-9a-f]{64}',token))):
        raise CopyError('Apply requires input, --apply REVIEW_TOKEN and --output-dir together')
    module = bool(request and request['operation'] in copy_steps.OPERATIONS)
    if (allow_remove and (not token or request['operation'] != 'remove')
            or allow_connectivity and (not token or not (
                request['operation'] == 'wire' or module and copy_steps.changes_connections(request)))):
        raise CopyError('Approval flags are valid only when applying the corresponding operation')
    if module and token and copy_steps.changes_connections(request) and not allow_connectivity:
        raise CopyError('Explicit connectivity approval is required to publish this module')
    source = eprj3.resolve_project_file(path)
    destination = _destination(source,output) if output is not None else None
    original = _inspect(source)
    if expected_source_fingerprint is not None and (
            not isinstance(expected_source_fingerprint, str) or expected_source_fingerprint != original['fingerprint']):
        raise CopyError('Source fingerprint mismatch. Check the previous output before starting a new edit')
    page_id = jlc_cli._id(document)
    matches = [p for p in original['pages'] if p['id'] == page_id]
    if len(matches) != 1:
        raise CopyError('Choose an exact page ID listed by eprj3-check')
    page = matches[0]
    if request and request['operation'] == 'annotation':
        from .schematic_annotations import check_saved_designators
        try:
            check_saved_designators(original, page_id, request['changes'])
        except ValueError:
            raise CopyError('Check the component ID and ensure the old and new designators are unique across all pages') from None
    group = page['schematic']
    build = runtime_build_info()
    if not build.get('source_sha256'):
        raise CopyError('Cannot identify the copy editor build')
    with TemporaryDirectory(prefix='exiaor-edit-') as tmp:
        private = Path(tmp)
        folder = private / 'copy'
        folder.mkdir()
        index = jlc_review._copy(source,original,folder)
        _compare(original,_inspect(index))
        if not authorized():
            raise PermissionError('Authorization withdrawn before opening the copy')
        with host.renderer(index, cancel, deadline, bind=True) as (version,invoke,window):
            project = jlc_review._tree(invoke(host._TREE),original)
            tab = invoke(host._TARGET+'return {tab};', project=project, group=group, page=page_id, formats=[]).get('tab')
            if tab != f'{page_id}@{project}':
                raise CopyError('The private window has a different target tab')
            _compare(original,_inspect(index))
            base = dict(eda_version=version, document_id=page_id, schematic_id=group,
                        editor_version=build['version'], editor_source_sha256=build['source_sha256'],
                        source_path_sha256=_source_key(source),
                        source_fingerprint=original['fingerprint'], source_page_sha256=page['sha256'])
            result = asyncio.run(project_edit_session.run(
                window, private / 'service', authorized, deadline, base, project, tab,
                request, token, allow_remove, allow_connectivity))
            host.checkpoint(cancel, deadline)
            if token is not None or module:
                # Before closing the renderer, pin the exact bytes that passed native readback.
                verified = _inspect(index)
                _compare(original, verified, page_id)
                result['verified_page_sha256'] = _target_digest(verified, page_id)
        host.checkpoint(cancel, deadline)
        if not authorized():
            raise PermissionError('Authorization withdrawn')
        completed = _inspect(index)
        _compare(original, completed, page_id if token or module else None)
        if (token is not None or module) and _target_digest(completed, page_id) != result['verified_page_sha256']:
            raise CopyError('Verified page changed during renderer shutdown. No copy published')
        if _inspect(source)['fingerprint'] != original['fingerprint']:
            raise CopyError('Original index or schematic sheets changed during the operation')
        evidence = dict(**base, **result, **_display_review(result), source_unchanged=True, private_window_closed=True,
                        scope='Schematic sheets only. No PCB, attachments, settings or unsaved editor changes.')
        if not destination:
            return evidence
        if evidence['state'] != 'verified' or evidence.get('acceptance') != 'verified_persistence':
            raise CopyError('Cannot export an unverified edit')
        return _publish(index,completed,destination,source,evidence,authorized)
