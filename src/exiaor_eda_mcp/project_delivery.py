"""Reviewed, all-or-nothing folder-project edits and delivery."""
import hashlib
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from pydantic import Field, ValidationError, model_validator

from . import (copy_steps, eprj3, jlc_hidden as host, project_assets as assets, project_edit,
               project_net_diff, project_pages, project_proof)
from .build_info import runtime_build_info
from .project_checks import Intent
from .cli_host import adapter_source
from .mcp_models import Contract, Identifier, payload
from .project_edit_session import CopyError
from .store import fingerprint
from .usage_reporting import identity


class Block(Contract):
    document_id: Identifier | None = None
    new_page: project_pages.Title | None = None
    steps: list[copy_steps.Step] = Field(min_length=1, max_length=12)

    @model_validator(mode='after')
    def target(self):
        if (self.document_id is None) == (self.new_page is None):
            raise ValueError('Supply an existing ID or a new title from this layout')
        return self


class Request(Contract):
    checks: Intent | None = None
    layout: project_pages.Layout | None = None
    edits: list[Block] = Field(default_factory=list, max_length=24)


def validate(data):
    try:
        request = payload(Request.model_validate(data))
    except ValidationError as exc:
        raise CopyError('Invalid project request. Check layout, active document IDs and step fields') from exc
    blocks = request.get('edits', [])
    if sum(len(b['steps']) for b in blocks) > 24:
        raise CopyError('Choose at most 24 steps in one project transaction')
    for block in blocks:
        project_edit.validate(dict(operation='module', steps=block['steps']))
    return request


def approvals(request, token, output, remove, connect):
    if ((token is None) != (output is None) or token is not None and (
            not isinstance(token, str) or not re.fullmatch('[0-9a-f]{64}',token))):
        raise CopyError('Apply requires both the review token and a new output directory')
    edits = [dict(operation='module',steps=b['steps']) for b in request.get('edits', [])]
    delete = bool(request.get('layout', {}).get('remove_ids'))
    required = (delete or any(map(copy_steps.removes,edits)), delete or any(map(copy_steps.changes_connections,edits)))
    if (type(remove) is not bool or type(connect) is not bool
            or (remove,connect) != (required if token else (False,False))):
        raise CopyError('Apply only the exact removal and connectivity approvals listed in the preview')
    return dict(allow_remove=required[0], allow_connectivity_change=required[1])


def prepare(source, files, request, seed):
    data = assets.metadata(source,files)
    added = {}
    if layout := request.get('layout'):
        pages = project_pages.layout(data, files, layout, seed)
        added = {p['name']:p['document_id'] for p in pages if p['added']}
        files[source.name] = project_pages.encode(data)
    targets = []
    counts = {}
    for block in request.get('edits', []):
        doc = block.get('document_id') or added.get(block.get('new_page'))
        if doc not in data['profile']['sheets']:
            raise CopyError('Choose a surviving page by existing ID or newly created title')
        counts[doc] = counts.get(doc, 0) + len(block['steps'])
        if counts[doc] > 12:
            raise CopyError('Choose at most 12 steps across all visits to each page')
        targets.append((doc,dict(operation='module', steps=block['steps'])))
    return data, targets


def edit_blocks(profile, name, files, targets, check, cancel, version, deadline):
    exports = project_net_diff.BlockExports(deadline)
    reviewed, receipts, last = [], [], {}
    verified, spent = {}, {}
    for visit, (doc, module) in enumerate(targets, 1):
        check()
        start = monotonic()
        exports.deadline = min(deadline, start + 600 - spent.get(doc, 0))
        host.checkpoint(cancel, exports.deadline)
        with TemporaryDirectory(prefix='exiaor-block-') as tmp:
            root = Path(tmp)/'input'
            assets.write(files, root)
            if doc in verified:
                path, digest = verified[doc]
                if hashlib.sha256(files[path]).hexdigest() != digest:
                    raise CopyError('Previously verified page changed before the next visit')
            try:
                result, relative, raw = project_edit.edit(profile, root/name, doc, data=module, cancel=cancel,
                                                          _transaction=exports)
            except CopyError as exc:
                raise CopyError(f'Block {visit}: {exc}') from None
        host.checkpoint(cancel, exports.deadline)
        spent[doc] = spent.get(doc, 0) + monotonic() - start
        if (result['eda_version'] != version or result['state'] != 'planned'
                or hashlib.sha256(raw).hexdigest() != result['verified_page_sha256']
                or len(result['step_receipts']) != len(module['steps'])):
            raise CopyError('Missing verified step or page in the transaction')
        plan = result['plan']
        group = result['schematic_id']
        if group in last and plan['electrical']['before'] != last[group]:
            raise CopyError('Endpoints changed between consecutive page edits')
        last[group] = plan['electrical']['after']
        reviewed.append(dict(document_id=doc, plan=plan))
        receipts.append(dict(document_id=doc, steps=result['step_receipts']))
        files[relative] = raw
        verified[doc] = (relative, result['verified_page_sha256'])
    return reviewed, receipts, last


def deliver(profile, path, data, *, token=None, output=None, allow_remove=False, allow_connectivity=False,
            expected_source_manifest_sha256=None, cancel=None):
    deadline = monotonic()+2400
    grant = identity(profile)
    def check():
        host.checkpoint(cancel, deadline)
        if not grant or identity(profile) != grant:
            raise PermissionError('Project delivery requires uninterrupted authorization')
    check()
    request = validate(data)
    required = approvals(request, token, output, allow_remove, allow_connectivity)
    source = eprj3.resolve_project_file(path)
    dest = project_edit._destination(source, output) if output is not None else None
    original = project_edit._inspect(source)
    files = assets.scan(source)
    previous = assets.manifest(files)
    digest = fingerprint(previous)
    if expected_source_manifest_sha256 is not None and digest != expected_source_manifest_sha256:
        raise CopyError('Source manifest mismatch. Check project files and attachments')
    build = runtime_build_info()['source_sha256']
    if not build:
        raise CopyError('Editor build identity unavailable')
    adapter = hashlib.sha256(adapter_source().encode('utf-8')).hexdigest()
    base = dict(source_manifest_sha256=digest, source_fingerprint=original['fingerprint'],
                editor_source_sha256=build, adapter_sha256=adapter)
    signature = fingerprint(dict(schema=assets.SCHEMA, source=project_edit._source_key(source),
                                 request=request, **base))[:32]
    if token and token[:32] != signature:
        raise CopyError('Project input, location, assets or editor changed since preview')
    prepared = files.copy()
    try:
        metadata, targets = prepare(source, prepared, request, digest)
        project_pages.describe(metadata)
    except (KeyError, TypeError, AttributeError):
        raise CopyError('Need complete schematic names, sheet titles, IDs and order in the project index') from None
    check()
    with host.batch():
        before = project_proof.measure(source.name, files, cancel, deadline)
        if before['fingerprint'] != original['fingerprint']:
            raise CopyError('Source changed while preparing the isolated project')
        reviewed, receipts, last = edit_blocks(profile, source.name, prepared, targets, check, cancel,
                                               before['version'], deadline)
        check()
        options = {'intent': request['checks']} if 'checks' in request else {}
        after = project_proof.measure(source.name, prepared, cancel, deadline, visual=True, **options)
    changed = {doc for doc,_ in targets} | set(request.get('layout', {}).get('remove_ids',[]))
    delta = project_proof.compare(before, after, changed, last)
    current = assets.manifest(prepared)
    differences = sorted(k for k in previous.keys() | current.keys() if previous.get(k) != current.get(k))
    if any(k != source.name and not (k.startswith('sch/') and k.lower().endswith('.esch2')) for k in differences):
        raise CopyError('Unexpected project asset changes')
    plan = dict(eda_version=after['version'], approvals=required, schematics=project_pages.describe(metadata),
                default_page_id=metadata['config'].get('defaultSheet'), edits=reviewed, changed_files=differences,
                project_files=sorted(k for k in current if not k.endswith('/')), net_changes=delta,
                electrical=after['electrical'], pdf_labels=after['labels'],
                topology=after.get('topology', {}), pdf_text=after.get('typography', {}))
    check()
    if 'checks' in request:
        plan['checks'] = after['checks']
        if not plan['checks']['matched']:
            if token:
                raise CopyError('Electrical requirements did not match. No package published')
            return dict(state='blocked', plan=plan, source_unchanged=assets.manifest(assets.scan(source)) == previous,
                        reason='design_mismatch')
    expected = signature+fingerprint(plan)[:32]
    if token and expected != token:
        raise CopyError('Native result differs from the reviewed project. No package published')
    check()
    if assets.manifest(assets.scan(source)) != previous:
        raise CopyError('Source project changed during review')
    evidence = dict(**base, plan=plan, source_unchanged=True, native_verified=True,
                    private_windows_closed=True, changed_files=differences,
                    layout_review_required=(any(s['needs_layout'] for b in reviewed for s in b['plan']['steps'])
                                            or any(row['review_required'] for row in plan['pdf_text'].values())),
                    topology_review_required=bool(plan['topology'].get('review_required')),
                    label_review_required=any(r['review_required'] for rows in after['labels'].values() for r in rows),
                    scope='All saved local project files. Schematic checks cover manufacturing pins. '
                          'Only requested schematic checks. No board synchronization, hierarchy expansion or linked assets.')
    if runtime_build_info()['source_sha256'] != build:
        raise CopyError('The project editor build changed during execution')
    check()
    if dest is None:
        return dict(state='planned', **evidence, review_token=expected)
    return assets.publish(source, dest, prepared, dict(
        state='delivered', **evidence, output_manifest_sha256=fingerprint(current),
        output_fingerprint=after['fingerprint'], verified_pages=after['verified_pages'],
        step_receipts=receipts), check)
