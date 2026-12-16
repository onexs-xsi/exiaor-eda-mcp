"""Inventory, preview and export a verified schematic-only copy of a folder project."""
import asyncio
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Literal

from pydantic import Field, ValidationError

from . import eprj3, jlc_cli, jlc_hidden as host, jlc_review, project_edit_session
from .mcp_models import ComponentTransform, Contract, GraphicEdit, Identifier, WireEdit, payload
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


def validate(data):
    if data is None:
        return None
    kinds = dict(graphics=Graphics, wire=Wires, transform=Transform, remove=Remove)
    operation = data.get('operation') if isinstance(data, dict) else None
    if operation == 'annotation' and set(data) == {'operation','changes'}:
        from .schematic_annotations import validate as validate_annotations
        validate_annotations(data['changes'])
        return data
    if not isinstance(operation, str) or operation not in kinds:
        raise ValueError('Use operation graphics, annotation, transform, wire or remove')
    try:
        return payload(kinds[operation].model_validate(data))
    except ValidationError as exc:
        errors = exc.errors(include_input=False,include_url=False,include_context=False)
        detail = ', '.join('.'.join(map(str, row['loc']))+' ('+row['type']+')' for row in errors[:8])
        raise ValueError('Invalid edit fields: ' + detail) from None


def _destination(source, output):
    path = eprj3._local_path(output)
    eprj3._check_path(path.parent)
    if os.path.lexists(path) or path.is_relative_to(source.parent):
        raise ValueError('Choose a new output directory outside the original project')
    return path


def _inspect(index):
    report = eprj3.inspect_eprj3(index, allow_empty=True)
    if report['state'] != 'complete' or not 1 <= len(report['pages']) <= 16:
        raise ValueError('A complete local schematic index with 1..16 pages is required')
    return report


def _compare(original, current, changed=None):
    old = {p['id']:p for p in original['pages']}
    pages = {p['id']:p for p in current['pages']}
    # The schematic-only index detaches the input's board association.
    groups = {r['id']: r['name'] for r in original['schematics']}
    if (pages.keys() != old.keys() or groups != {r['id']: r['name'] for r in current['schematics']}
            or current['boards'] or current['pcbs'] or any(r.get('board') for r in current['schematics'])
            or any(old[k] != p for k,p in pages.items() if k != changed)):
        raise ValueError('Unexpected page, group or sibling content change')
    if changed is not None:
        if (old[changed]['sha256'] == pages[changed]['sha256']
                or any(old[changed][field] != pages[changed][field] for field in ('file','name','schematic'))):
            raise ValueError('Edited page did not retain its identity or has no saved delta')


def _publish(index, completed, destination, source, initial, evidence, authorized):
    # Rebuild a small index from the verified sheets. No host caches or user
    # configuration are carried over. Stage completely before the final rename.
    with TemporaryDirectory(dir=destination.parent, prefix='exiaor-output-') as tmp:
        staged = Path(tmp) / 'schematic'
        staged.mkdir()
        copy = jlc_review._copy(index, completed, staged)
        _compare(completed, _inspect(copy))
        if _inspect(source)['fingerprint'] != initial:
            raise ValueError('Source changed while staging the copy')
        if not authorized():
            raise PermissionError('Authorization withdrawn before publishing the copy')
        _destination(source,destination)
        result = dict(**evidence, output=str(destination / copy.name), output_fingerprint=_inspect(copy)['fingerprint'])
        (staged / 'receipt.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        staged.rename(destination)
    return result


def edit(profile, path, document, *, data=None, token=None, output=None, allow_remove=False, allow_connectivity=False):
    grant = identity(profile)
    def authorized():
        return bool(grant and identity(profile) == grant)
    if not authorized():
        raise PermissionError('Authorization is required for private CLI editing')
    request = validate(data)
    if ((token is None) != (output is None) or token is not None and (
            request is None or not isinstance(token,str) or not re.fullmatch('[0-9a-f]{64}',token))):
        raise ValueError('Apply requires input, --apply REVIEW_TOKEN and --output-dir together')
    if (allow_remove and (not token or request['operation'] != 'remove')
            or allow_connectivity and (not token or request['operation'] != 'wire')):
        raise ValueError('Approval flags are valid only when applying the corresponding operation')
    source = eprj3.resolve_project_file(path)
    destination = _destination(source,output) if output is not None else None
    original = _inspect(source)
    page_id = jlc_cli._id(document)
    matches = [p for p in original['pages'] if p['id'] == page_id]
    if len(matches) != 1:
        raise ValueError('Choose an exact page ID listed by eprj3-check')
    page = matches[0]
    group = page['schematic']
    deadline = monotonic() + 600
    with TemporaryDirectory(prefix='exiaor-edit-') as tmp:
        private = Path(tmp)
        folder = private / 'copy'
        folder.mkdir()
        index = jlc_review._copy(source,original,folder)
        _compare(original,_inspect(index))
        if not authorized():
            raise PermissionError('Authorization withdrawn before opening the copy')
        with host.renderer(index, None, deadline, bind=True) as (version,invoke,window):
            project = jlc_review._tree(invoke(host._TREE),original)
            tab = invoke(host._TARGET+'return {tab};', project=project, group=group, page=page_id, formats=[]).get('tab')
            if tab != f'{page_id}@{project}':
                raise ValueError('The private window has a different target tab')
            _compare(original,_inspect(index))
            base = dict(eda_version=version, document_id=page_id, schematic_id=group,
                        source_fingerprint=original['fingerprint'], source_page_sha256=page['sha256'])
            result = asyncio.run(project_edit_session.run(
                window, private / 'service', authorized, deadline, base, project, tab,
                request, token, allow_remove, allow_connectivity))
        host.checkpoint(None, deadline)
        if not authorized():
            raise PermissionError('Authorization withdrawn')
        completed = _inspect(index)
        _compare(original,completed,page_id if token else None)
        if _inspect(source)['fingerprint'] != original['fingerprint']:
            raise ValueError('Original index or schematic sheets changed during the operation')
        evidence = dict(**base, **result, source_unchanged=True, private_window_closed=True,
                        scope='Schematic sheets only. No PCB, attachments, settings or unsaved editor changes.')
        if not destination:
            return evidence
        if evidence['state'] != 'verified' or evidence.get('acceptance') != 'verified_persistence':
            raise ValueError('Cannot export an unverified edit')
        return _publish(index,completed,destination,source,original['fingerprint'],evidence,authorized)
