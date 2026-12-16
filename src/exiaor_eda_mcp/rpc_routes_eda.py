"""Declarative backend RPC routes for EDA documents, raw API, snapshots, review, DRC, schematic dispatch and local PCB NPTH."""
from __future__ import annotations

import asyncio
import re
from typing import Any

from . import catalog
from .capabilities import DEFAULT_PATHS, MIN_RUNTIME, supports_reads, validate_calls, validate_paths
from .rpc_router import RpcRoute
from .updates import version

SEMANTIC_SNAPSHOT = 'schematic.semantic_snapshot'


def _annotate_workspace_warnings(result: dict) -> dict:
    extra = []
    current = result.get('current')
    if isinstance(current, dict) and current.get('type') == 15:
        extra.append('Active tab is a 3D preview (type 15); Chromium may throttle extension timers—switch to a schematic or PCB tab if long operations stall.')
    tabs = result.get('tabs')
    if isinstance(tabs, list):
        dirty_lib = [t for t in tabs if isinstance(t, dict) and t.get('type') in (2, 4) and t.get('unsaved') is True]
        if dirty_lib:
            extra.append(f'Unsaved library editor tab detected ({len(dirty_lib)} tab(s)); save or close library tabs before Save-All workflows.')
    if not extra:
        return result
    existing = list(result.get('warnings') or []) if isinstance(result.get('warnings'), list) else []
    merged = list(dict.fromkeys([*existing, *extra]))
    return {**result, 'warnings': merged}


def _is_semantic_schematic_snapshot(p: dict[str, Any]) -> bool:
    return p.get('kind') == 'sch' and bool(p.get('semantic'))


def _validate_semantic_snapshot(_service: Any, p: dict[str, Any]) -> dict[str, Any]:
    if any(not isinstance(p.get(key), str) or not p[key].strip() for key in ('project_id', 'document_id')):
        raise ValueError('Semantic schematic snapshot requires explicit project_id and document_id')
    return p


def _validate_snapshot_if_semantic(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    if _is_semantic_schematic_snapshot(p):
        return _validate_semantic_snapshot(service, p)
    return p


def _require_schematic_plan_target(_service: Any, p: dict[str, Any]) -> dict[str, Any]:
    if any(not isinstance(p.get(k), str) or not p[k].strip() for k in ('project_id', 'document_id')):
        raise ValueError('Schematic planning requires explicit project_id and document_id')
    return p


def _validate_api_call(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    path = str(p.get('path', '')).removeprefix('eda.')
    if re.match(r'(?:sch|pcb|dmt)_Source', path) and not path.split('.')[-1].startswith(('get', 'is', 'search')):
        raise ValueError('Source API mutations require a scoped workflow; raw source writes are not document-scoped')
    if path in {'sch_Netlist.getNetlist', 'sch_ManufactureData.getNetlistFile'}:
        raise ValueError('Native schematic netlist generation can annotate and Save All; use schematic_export for guarded source, backup and save scope verification')
    readonly = path.split('.')[-1].startswith(('get', 'is', 'search'))
    local_artwork = False
    if 'local_artwork_baseline' in p:
        baseline = p['local_artwork_baseline']
        if (path != 'lib_Footprint.updateDocumentSource' or not p.get('allow_write')
                or not isinstance(baseline, str) or not 0 < len(baseline) <= 4 * 1024 * 1024
                or version(service.extensions.get(p.get('session'), {}).get('version', '0.0.0')) < (0, 1, 176)):
            raise ValueError('PCB-local artwork reconciliation needs a bounded captured baseline and runtime >=0.1.176')
    if path == 'lib_Footprint.updateDocumentSource':
        # This is not a general library-write exemption. Runtime 174
        # validates the complete source delta and proves unique native
        # instance ownership before dispatching the public host API.
        peer = service.extensions.get(p.get('session'), {})
        current = peer.get('document') or {}
        args = p.get('args')
        document = p.get('document_id')
        if (not p.get('allow_write') or current.get('type') != 3
                or not isinstance(document, str) or not document or document != current.get('id')
                or not current.get('project_id') or version(peer.get('version', '0.0.0')) < (0, 1, 174)
                or not isinstance(args, list) or len(args) != 3
                or not isinstance(args[0], str)
                or not re.fullmatch(re.escape(document) + r'_[A-Za-z0-9-]{1,128}', args[0])
                or args[1] != current['project_id']
                or not isinstance(args[2], str) or not 0 < len(args[2]) <= 4 * 1024 * 1024):
            raise ValueError('PCB-local artwork requires the active PCB, exact instance footprint/project, bounded source and runtime >=0.1.174')
        local_artwork = True
    if not readonly and not (path.startswith(('sch_', 'pcb_')) or path == 'sys_FileManager.setDocumentSource' or local_artwork):
        raise ValueError('Raw API writes must target the active schematic/PCB. Use documents.activate for navigation; project/library/system mutations are not document-scoped.')
    return p


def _next_page(workspace):
    page = workspace.get('project_page') or {}
    return page if page.get('anchor') and 0 < page.get('end', 0) < page.get('total', 0) else None


def _merge_projects(previous, result):
    projects = {item['id']: item for item in previous['projects']}
    for item in result['projects']:
        projects[item['id']] = item
    return {**result, 'projects': list(projects.values())}


async def _selection(service: Any, p: dict[str, Any], *, replace: bool):
    for key in ('project_id', 'document_id', 'session'):
        if not isinstance(p.get(key), str) or not p[key].strip():
            raise ValueError('Selection requires a session, project and document')
    peer = service.extensions[p['session']].get('document') or {}
    if (peer.get('project_id') != p['project_id'] or peer.get('id') != p['document_id']
            or not peer.get('tab_id') or peer.get('type') not in (1, 3)):
        raise ValueError('Selection requires the active schematic or PCB. Refresh sessions before continuing.')
    params = {key: p[key] for key in ('project_id', 'document_id')}
    if replace:
        for key, limit in (('primitive_ids', 1000), ('expected_primitive_ids', 20000)):
            value = p.get(key)
            if (not isinstance(value, list) or len(value) > limit
                    or any(not isinstance(pid, str) or not pid.strip() or len(pid) > 512 for pid in value)
                    or len(value) != len(set(value))):
                raise ValueError('Expected distinct primitive IDs within the selection limit')
            params[key] = value
        if p.get('zoom') and not params['primitive_ids']:
            raise ValueError('Cannot zoom to an empty selection')
    for key in (('zoom',) if replace else ('details', 'mouse')):
        if type(p.get(key, False)) is not bool:
            raise ValueError('Expected boolean selection flags')
        params[key] = p.get(key, False)
    return await service.call(p['session'], 'selection.set' if replace else 'selection.read', params)


async def _documents_list(service: Any, p: dict[str, Any]):
    if not p.get('session'):
        from . import dashboard
        from .workspace_discovery import discover_sessions

        async def fetch(session):
            return await service.dispatch('documents.list', {**p, 'session': session})

        sessions = list(service.extensions)
        if p.get('load_more'):
            sessions = [s for s in sessions if _next_page(service.workspaces.get(s, {}))]
        result = await discover_sessions(sessions, fetch)
        return {**result, 'documents': dashboard.document_rows(service)}
    session = p['session']
    previous = service.workspaces.get(session, {})
    if p.get('load_more'):
        page = _next_page(previous)
        if not page:
            raise ValueError('没有更多工程，请重新发现工程。')
        p = {**p, 'include_projects': True, 'refresh': True, 'project_limit': 50,
             'project_offset': page['end'], 'project_anchor': page['anchor']}
    if not p.get('refresh', True) and session in service.workspaces:
        return service.workspaces[session]
    if version(service.extensions[session].get('version', '0.0.0')) < (0, 1, 14):
        raise ValueError('Workspace discovery requires EDA runtime 0.1.14')
    result = await service.call(session, 'documents.list', {k: v for k, v in p.items() if not k.startswith('_')})
    if not isinstance(result, dict) or not isinstance(result.get('projects'), list):
        raise ValueError('EDA returned an invalid workspace inventory')
    result = _annotate_workspace_warnings(result)
    if p.get('load_more'):
        more = result.get('project_page') or {}
        if (service.workspaces.get(session) is not previous or more.get('offset') != page['end']
                or more.get('end', 0) <= page['end'] or more.get('total') != page['total']
                or (previous.get('current') or {}).get('project_id') != (result.get('current') or {}).get('project_id')):
            raise ValueError('工程目录已变化，请重新发现工程。')
        result = _merge_projects(previous, result)
    elif p.get('include_projects') is False and previous.get('project_page'):
        # A focused MCP read must not reset the workbench's paged inventory.
        return result
    service.workspaces[session] = result
    return result


async def _documents_close(service: Any, p: dict[str, Any]):
    session, project, document = p.get('session'), p.get('project_id'), p.get('document_id')
    if not all((session, project, document)):
        raise ValueError('Closing a page requires an explicit session, project_id and document_id')
    if version(service.extensions[session].get('version', '0.0.0')) < (0, 1, 75):
        raise ValueError('Closing a page requires EDA runtime 0.1.75; wait for its update')
    from .document_close_control import EDITOR_CONTROL_ASSUMPTION, require_exclusive_editor_control
    lease = require_exclusive_editor_control(service, p)
    try:
        from .editor_inventory import compact_editor_tabs
        tabs = (await compact_editor_tabs(service, p)).values()
        matches = [tab for tab in tabs if tab.get('document_id') == document and tab.get('project_id') == project]
        if (len(matches) != 1 or not isinstance(matches[0].get('tab_id'), str) or not matches[0]['tab_id']
                or type(matches[0].get('type')) is not int or matches[0]['type'] not in (1, 3)):
            raise ValueError('Target is not a unique opened schematic/PCB tab; close was not attempted')
        current = await service.activate_target(session, project, document, tab_id=matches[0]['tab_id'])
        if current.get('type') == 1:
            from .document_persistence import close_schematic
            return {**await close_schematic(service, p), 'exclusive_editor_control': True,
                    'lease_id': lease['lease_id'], 'editor_control_assumption': EDITOR_CONTROL_ASSUMPTION}
        from .pcb_document_persistence import close_pcb
        return await close_pcb(service, {**p, '_close_tab_id': matches[0]['tab_id']})
    finally:
        service.workspaces.pop(session, None)
        peer = service.extensions.get(session)
        if peer:
            peer['document'] = None
            peer['force_activation'] = True


async def _api_capabilities(service: Any, p: dict[str, Any]):
    peer = service.extensions.get(p.get('session'), {})
    if not supports_reads(peer):
        raise ValueError(f'This operation requires EDA runtime {MIN_RUNTIME} or newer; check extension_update_status')
    paths = validate_paths(p.get('paths', list(DEFAULT_PATHS)))
    result = await service.call(p['session'], 'api.capabilities', {'paths': paths, 'document_id': p.get('document_id', '')})
    return {**result, 'scope': 'Function presence only; signatures, permissions and document-specific behavior are not tested'}


async def _api_read_batch(service: Any, p: dict[str, Any]):
    peer = service.extensions.get(p.get('session'), {})
    if not supports_reads(peer):
        raise ValueError(f'This operation requires EDA runtime {MIN_RUNTIME} or newer; check extension_update_status')
    if not isinstance(p.get('document_id'), str) or not p['document_id']:
        raise ValueError('A target document_id is required for batched geometry reads')
    calls = validate_calls(p.get('calls'))
    return await service.call(p['session'], 'api.read_batch', {'calls': calls, 'document_id': p['document_id']})


async def _api_call(service: Any, p: dict[str, Any]):
    path = p['path'].removeprefix('eda.')
    if not catalog.allowed(path):
        raise ValueError('API path is not in the installed official API index')
    readonly = path.split('.')[-1].startswith(('get', 'is', 'search'))
    if path in {'sch_ManufactureData.getExportDocumentFile', 'sch_ManufactureData.getBomFile',
                'sch_ManufactureData.getNetlistFile', 'sch_ManufactureData.getPngFile',
                'sch_ManufactureData.getSvgFile', 'sch_ManufactureData.getPdfFile'}:
        await service.require_schematic(p)
    if not readonly and not p.get('allow_write'):
        raise ValueError('This API may modify EDA; explicitly set allow_write and document_id')
    if not readonly and not p.get('document_id'):
        raise ValueError('A target document_id is required for modifications')
    if readonly:
        if path in ('pcb_Net.getNetlist', 'pcb_PrimitiveComponent.get', 'pcb_PrimitiveComponent.getAll'):
            target = {**p, 'project_id': p.get('project_id') or service.target_project(p['session'], p)}
            return await service.workflows.api(target, path, p.get('args', []))
        return await service.call(p['session'], 'api.call', {**p, 'path': path})
    current_type = (service.extensions.get(p['session'], {}).get('document') or {}).get('type')
    if current_type is not None and current_type not in (1, 3):
        raise ValueError('Raw schematic/PCB writes cannot modify library editor documents')
    project = (service.extensions.get(p['session'], {}).get('document') or {}).get('project_id')
    async with service.mutation_locks.setdefault(('project', project), asyncio.Lock()):
        from .pcb_command_groups import PATHS as PCB_COMMAND_GROUP_PATHS, call_command_group
        if path in PCB_COMMAND_GROUP_PATHS:
            return await call_command_group(service, p, path)
        result = await service.call(p['session'], 'api.call', {**p, 'path': path, 'document_write_only': True})
        if path in ('pcb_PrimitiveComponent.create', 'pcb_PrimitiveComponent.modify') and result is not None:
            from .pcb_native_reads import component_references
            return component_references(result, document_id=p['document_id'], project_id=service.target_project(p['session'], p))
        return result


async def _snapshot(service: Any, p: dict[str, Any]):
    if p.get('kind') not in ['sch', 'pcb']:
        raise ValueError('Snapshot kind must be sch or pcb')
    from .schematic_snapshot_jobs import save_snapshot
    return save_snapshot(service.workflows, await service.workflows.semantic_snapshot(p))


async def _review(service: Any, p: dict[str, Any]):
    result = {'document': dict(service.extensions[p['session']].get('document') or {}), 'netlist': None, 'warnings': []}
    if p.get('include_drc', True):
        try:
            result['drc'] = await service.workflows.api(p, f'{p.get("kind", "sch")}_Drc.check', [False, False, True])
        except Exception as error:
            result['warnings'].append(f'DRC unavailable: {error}')
        from .drc import normalize_drc
        evidence = normalize_drc(result.get('drc'), p.get('kind', 'sch'))
        result['drc_summary'] = {k: v for k, v in evidence.items() if k not in ('raw', 'findings')}
    try:
        result['netlist'] = await service.workflows.netlist(p)
    except (RuntimeError, ValueError) as error:
        result['warnings'].append(str(error))
    key = service.store.save('review', result)
    return {
        'artifact_id': key, 'document': result.get('document'), 'drc': result.get('drc'),
        'drc_summary': result.get('drc_summary'),
        'netlist_available': result['netlist'] is not None,
        'netlist_components': len((result['netlist'] or {}).get('components', {})), 'warnings': result['warnings'],
    }


async def _schematic_drc(service: Any, p: dict[str, Any]):
    from .drc_workflows import run_drc
    return await run_drc(service.workflows, {**p, 'kind': 'sch'})


def _drc_findings(service: Any, p: dict[str, Any]):
    from .drc_workflows import findings
    return findings(service.workflows, p)


async def _schematic_native_check(service: Any, p: dict[str, Any]):
    if not all(isinstance(p.get(key), str) and p[key] for key in ('session', 'project_id', 'document_id')):
        raise ValueError('原生检查需要明确的 EDA 实例、工程与当前原理图。')
    return await service.workflows.schematic_native(p)


async def _page_create(service: Any, p: dict[str, Any]):
    from .page_workflows import create_page
    return await create_page(service.workflows, p)


async def _page_reorder(service: Any, p: dict[str, Any]):
    from .page_workflows import reorder_pages
    return await reorder_pages(service.workflows, p)


async def _lab_refresh_view(service: Any, p: dict[str, Any]):
    from .document_refresh import refresh_saved_view
    return await refresh_saved_view(service.workflows, p)


async def _pcb_local_npth(service: Any, p: dict[str, Any], action: str):
    from . import pcb_local_npth
    handler = pcb_local_npth.plan if action == 'plan' else pcb_local_npth.apply
    return await handler(service.workflows, p)


def _sch_handler(operation: str):
    async def _run(svc: Any, p: dict[str, Any], op: str = operation):
        from .schematic_dispatch import dispatch as dispatch_schematic
        return await dispatch_schematic(svc.workflows, op, p)
    return _run


def _prepare_save_reopen(service, p):
    from .schematic_persistence_job import prepare
    return prepare(service, p)


async def _verify_save_reopen(service, p):
    from .schematic_persistence_job import verify
    return await verify(service, p)


async def _preview_save_scope(service, p):
    from .schematic_save_scope import preview
    return await preview(service, p)


async def _preview_remove(service, p):
    from .schematic_removal import preview
    return await preview(service, p)


def _prepare_remove(service, p):
    from .schematic_removal import prepare
    return prepare(service, p)


async def _apply_remove(service, p):
    from .schematic_persistence_job import verify
    return await verify(service, p, mutation='remove')


async def _wire_inventory(service, p):
    from .schematic_wire_job import inventory
    return await inventory(service, p)


async def _preview_wires(service, p):
    from .schematic_wire_job import preview
    return await preview(service, p)


def _prepare_wires(service, p):
    from .schematic_wire_job import prepare
    return prepare(service, p)


async def _apply_wires(service, p):
    from .schematic_persistence_job import verify
    return await verify(service, p, mutation='wires')


async def _preview_graphics(service, p):
    from .schematic_graphics_job import preview
    return await preview(service, p)


def _prepare_graphics(service, p):
    from .schematic_graphics_job import prepare
    return prepare(service, p)


async def _apply_graphics(service, p):
    from .schematic_persistence_job import verify
    return await verify(service, p, mutation='graphics')


def _prepare_annotations(service, p):
    from .schematic_annotations import validate
    validate(p.get('changes'))
    return _prepare_save_reopen(service, p)


async def _preview_annotations(service, p):
    from .schematic_annotations import preview
    return await preview(service, p)


async def _apply_annotations(service, p):
    from .schematic_persistence_job import verify
    return await verify(service, p, mutation='annotation')


def build_routes() -> tuple[RpcRoute, ...]:
    return (
        # Documents & pages
        RpcRoute('selection.read', lambda svc, p: _selection(svc, p, replace=False), scope='document',
                 is_read=True, skip_auto_activate=True, explicit_project=True),
        RpcRoute('selection.set', lambda svc, p: _selection(svc, p, replace=True), scope='document',
                 skip_auto_activate=True, explicit_project=True),
        RpcRoute('documents.list', _documents_list, scope='session', is_read=True, skip_auto_activate=True, allow_host_block=True),
        RpcRoute('documents.activate', lambda svc, p: svc.activate_target(p['session'], svc.target_project(p['session'], p), p['document_id'], explicit=True), scope='document', skip_auto_activate=True),
        RpcRoute('documents.close', _documents_close, scope='project', skip_auto_activate=True),
        RpcRoute('schematic.save_scope', _preview_save_scope, scope='project', is_read=True,
                 skip_auto_activate=True, explicit_project=True),
        RpcRoute('schematic.component_remove_plan', _preview_remove, scope='project', is_read=True, skip_auto_activate=True,
                 explicit_project=True, job_capable=True, bounded_plan_operation='schematic.component_remove_plan'),
        RpcRoute('schematic.component_remove_apply', _apply_remove, scope='project', skip_auto_activate=True,
                 explicit_project=True, job_capable=True, prepare_job=_prepare_remove),
        RpcRoute('schematic.wire_inventory', _wire_inventory, scope='document', is_read=True, skip_auto_activate=True,
                 explicit_project=True, job_capable=True, bounded_plan_operation='schematic.wire_inventory'),
        RpcRoute('schematic.wire_plan', _preview_wires, scope='project', is_read=True, skip_auto_activate=True,
                 explicit_project=True, job_capable=True, bounded_plan_operation='schematic.wire_plan'),
        RpcRoute('schematic.wire_apply', _apply_wires, scope='project', skip_auto_activate=True,
                 explicit_project=True, job_capable=True, prepare_job=_prepare_wires),
        RpcRoute('schematic.graphics_plan', _preview_graphics, scope='project', is_read=True, skip_auto_activate=True,
                 explicit_project=True, job_capable=True, bounded_plan_operation='schematic.graphics_plan'),
        RpcRoute('schematic.graphics_apply', _apply_graphics, scope='project', skip_auto_activate=True,
                 explicit_project=True, job_capable=True, prepare_job=_prepare_graphics),
        RpcRoute('schematic.annotation_plan', _preview_annotations, scope='project', is_read=True, skip_auto_activate=True,
                 explicit_project=True, job_capable=True, bounded_plan_operation='schematic.annotation_plan'),
        RpcRoute('schematic.annotation_apply', _apply_annotations, scope='project', skip_auto_activate=True,
                 explicit_project=True, job_capable=True, prepare_job=_prepare_annotations),
        RpcRoute('schematic.save_reopen_verify', _verify_save_reopen, scope='project', skip_auto_activate=True,
                 explicit_project=True, job_capable=True, prepare_job=_prepare_save_reopen),
        RpcRoute('documents.page_create', _page_create, scope='document', job_capable=True),
        RpcRoute('documents.page_reorder', _page_reorder, scope='document', job_capable=True),
        # API capabilities & raw API call
        RpcRoute('api.capabilities', _api_capabilities, scope='session', is_read=True, skip_auto_activate=True, allow_host_block=True),
        RpcRoute('api.read_batch', _api_read_batch, scope='document', is_read=True),
        RpcRoute('api.call', _api_call, scope='document', prepare=_validate_api_call),
        RpcRoute('native.capabilities', lambda svc, p: svc.workflows.native_capabilities(p), scope='session', is_read=True),
        # Snapshots, reviews & DRC
        RpcRoute(
            'snapshot', _snapshot, scope='document',
            prepare=_validate_snapshot_if_semantic,
            bounded_plan_operation=lambda p: SEMANTIC_SNAPSHOT if _is_semantic_schematic_snapshot(p) else None,
            explicit_project=_is_semantic_schematic_snapshot,
            project_scope_fn=_is_semantic_schematic_snapshot,
            require_schematic=_is_semantic_schematic_snapshot,
        ),
        RpcRoute('review', _review, scope='document', job_capable=True),
        RpcRoute('design.review', lambda svc, p: svc.workflows.design_review(p), scope='document', job_capable=True),
        RpcRoute('design.query', lambda svc, p: svc.workflows.design_query(p), scope='local', is_read=True),
        RpcRoute('design.findings', lambda svc, p: svc.workflows.design_findings(p), scope='local', is_read=True),
        RpcRoute('schematic.drc', _schematic_drc, scope='document', job_capable=True, explicit_project=True,
                 prepare=lambda svc, p: svc.schematic_drc_parameters(p),
                 prepare_job=lambda svc, p: svc.schematic_drc_parameters(p)),
        RpcRoute('schematic.native_check', _schematic_native_check, scope='document', is_read=True, skip_auto_activate=True, explicit_project=True),
        RpcRoute('drc.findings', _drc_findings, scope='local', is_read=True),
        # Native schematic BETA & lab fixtures
        RpcRoute('sch.native_plan', lambda svc, p: svc.workflows.sch_native_plan(p), scope='document', job_capable=True),
        RpcRoute('sch.native_apply', lambda svc, p: svc.workflows.sch_native_apply(p), scope='document', job_capable=True),
        RpcRoute('lab.fixture_create', lambda svc, p: svc.workflows.lab_fixture_create(p), scope='document', job_capable=True),
        RpcRoute('lab.fixture_recover', lambda svc, p: svc.workflows.lab_fixture_recover(p), scope='document'),
        RpcRoute('lab.refresh_view', _lab_refresh_view, scope='document'),
        # PCB-local NPTH footprint edits
        RpcRoute('pcb.local_npth.plan', lambda svc, p: _pcb_local_npth(svc, p, 'plan'), scope='project', job_capable=True),
        RpcRoute('pcb.local_npth.apply', lambda svc, p: _pcb_local_npth(svc, p, 'apply'), scope='project', job_capable=True),
        # Schematic dispatch workflows (24 non-library handlers from schematic_dispatch.HANDLERS)
        RpcRoute('schematic.visual.export', _sch_handler('schematic.visual.export'), scope='project', job_capable=True, explicit_project=True, require_schematic=True),
        RpcRoute('schematic.auto.plan', _sch_handler('schematic.auto.plan'), scope='project', job_capable=True, explicit_project=True, require_schematic=True),
        RpcRoute('schematic.auto.apply', _sch_handler('schematic.auto.apply'), scope='project', job_capable=True, explicit_project=True, require_schematic=True),
        RpcRoute('schematic.auto.view', _sch_handler('schematic.auto.view'), scope='project', job_capable=True, explicit_project=True, require_schematic=True),
        RpcRoute('schematic.auto.compare', _sch_handler('schematic.auto.compare'), scope='local', is_read=True),
        RpcRoute('schematic.block.plan', _sch_handler('schematic.block.plan'), scope='document', job_capable=True, explicit_project=True, require_schematic=True),
        RpcRoute('design.compare', _sch_handler('design.compare'), scope='local', is_read=True),
        RpcRoute('design.focus', _sch_handler('design.focus'), scope='document', explicit_project=True, require_schematic=True),
        RpcRoute('schematic.project_index', _sch_handler('schematic.project_index'), scope='project', job_capable=True, explicit_project=True, require_schematic=True),
        RpcRoute('schematic.project_query', _sch_handler('schematic.project_query'), scope='local', is_read=True),
        RpcRoute('schematic.part_inventory', _sch_handler('schematic.part_inventory'), scope='project', job_capable=True, explicit_project=True, require_schematic=True),
        RpcRoute(
            SEMANTIC_SNAPSHOT, _sch_handler(SEMANTIC_SNAPSHOT), scope='project', job_capable=True,
            explicit_project=True, require_schematic=True,
            bounded_plan_operation=SEMANTIC_SNAPSHOT, prepare=_validate_semantic_snapshot,
        ),
        RpcRoute(
            'schematic.export', _sch_handler('schematic.export'), scope='document', job_capable=True,
            explicit_project=True, require_schematic=True,
            project_scope_fn=lambda p: p.get('scope') == 'schematic',
        ),
        RpcRoute('schematic.page.manage', _sch_handler('schematic.page.manage'), scope='document', job_capable=True, explicit_project=True, require_schematic=True),
        RpcRoute('cbb.search', _sch_handler('cbb.search'), scope='session', is_read=True),
        RpcRoute('cbb.inspect', _sch_handler('cbb.inspect'), scope='session', is_read=True),
        RpcRoute('cbb.plan', _sch_handler('cbb.plan'), scope='document', explicit_project=True, require_schematic=True),
        RpcRoute('cbb.apply', _sch_handler('cbb.apply'), scope='document', job_capable=True, explicit_project=True, require_schematic=True),
        RpcRoute('schematic.connected.plan', _sch_handler('schematic.connected.plan'), scope='document', explicit_project=True, require_schematic=True),
        RpcRoute('schematic.connected.apply', _sch_handler('schematic.connected.apply'), scope='document', job_capable=True, explicit_project=True, require_schematic=True),
        RpcRoute(
            'schematic.component_replace.plan', _sch_handler('schematic.component_replace.plan'),
            scope='document', job_capable=True, explicit_project=True, require_schematic=True,
            bounded_plan_operation='schematic.component_replace.plan',
            prepare_job=_require_schematic_plan_target,
        ),
        RpcRoute(
            'schematic.component_replace.apply', _sch_handler('schematic.component_replace.apply'),
            scope='project', job_capable=True, explicit_project=True, require_schematic=True,
        ),
        RpcRoute(
            'schematic.cleanup.plan', _sch_handler('schematic.cleanup.plan'),
            scope='document', job_capable=True, explicit_project=True, require_schematic=True,
            project_scope_fn=lambda p: p.get('mode') == 'markers' and bool(p.get('anchor_moves')),
            bounded_plan_operation='schematic.cleanup.plan',
            prepare_job=_require_schematic_plan_target,
        ),
        RpcRoute(
            'schematic.cleanup.apply', _sch_handler('schematic.cleanup.apply'),
            scope='document', job_capable=True, explicit_project=True, require_schematic=True,
        ),
    )


ROUTES = build_routes()
