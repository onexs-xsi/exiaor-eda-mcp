"""Declarative backend RPC routes for personal library, symbols, 3D models, component transforms and LCSC catalog/BOM."""
from __future__ import annotations

from typing import Any

from .rpc_router import RpcRoute


def _prep_symbol_edit_apply(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    from .symbol_edit_workflows import saved
    return {**p, 'library_uuid': saved(service.workflows, p['plan_id'])['library_uuid']}


def _prep_model_search_more(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    from . import model_selection
    state = model_selection.load_cursor(service.store, p)
    return {**p, 'library_uuid': state['query'].get('library_uuid', '')}


def _prep_device_update_apply(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    plan = service.workflows.library_device_update_saved_plan(p['plan_id'])
    return {**p, 'library_uuid': plan['values']['library_uuid']}


def _prep_device_footprint_apply(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    plan = service.workflows.library_device_footprint_saved_plan(p['plan_id'])
    return {**p, 'library_uuid': plan['values']['library_uuid']}


def _prep_device_delete_apply(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    from .library_device_delete import saved
    return {**p, 'library_uuid': saved(service.workflows, p['plan_id'])['values']['library_uuid']}


def _prep_model_import_apply(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    from .library_import import saved
    return {**p, 'library_uuid': saved(service.workflows, p['plan_id'])['values']['library_uuid']}


def _prep_merge_plan(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    return {**p, 'library_uuid': service.workflows.library_merge_saved_plan(p['plan_id'])['library_uuid']}


def _prep_library_saved_plan(service: Any, p: dict[str, Any]) -> dict[str, Any]:
    plan = service.workflows.library_saved_plan(p['plan_id'])
    return {**p, 'library_uuid': plan['library_uuid']}


async def _library_models_call(service: Any, p: dict[str, Any], name: str):
    from . import library_models
    return await getattr(library_models, name)(service.workflows, p)


async def _model_fit_plan(service: Any, p: dict[str, Any]):
    from .model_fit import plan
    return await plan(service.workflows, p)


async def _device_delete_call(service: Any, p: dict[str, Any], name: str):
    from . import library_device_delete
    return await getattr(library_device_delete, name)(service.workflows, p)


async def _device_footprint_call(service: Any, p: dict[str, Any], name: str):
    from . import library_device_footprint
    return await getattr(library_device_footprint, name)(service.workflows, p)


def _library_file_plan(service: Any, p: dict[str, Any]):
    from .library_file import file_plan
    return file_plan(service.workflows, p)


async def _library_import_call(service: Any, p: dict[str, Any], name: str):
    from . import library_import
    return await getattr(library_import, name)(service.workflows, p)


def _sch_symbol_handler(operation: str):
    async def _run(svc: Any, p: dict[str, Any], op: str = operation):
        from .schematic_dispatch import dispatch as dispatch_schematic
        return await dispatch_schematic(svc.workflows, op, p)
    return _run


def _prepare_transform(service, p):
    from .schematic_pose_job import prepare
    return prepare(service, p)


def build_routes() -> tuple[RpcRoute, ...]:
    return (
        # Personal library planning, creation, inspection & merge
        RpcRoute('library.libraries', lambda svc, p: svc.workflows.library_libraries(p), scope='session', is_read=True),
        RpcRoute('library.plan', lambda svc, p: svc.workflows.library_plan(p), scope='local'),
        RpcRoute('library.preview', lambda svc, p: svc.workflows.library_preview(p), scope='local', is_read=True),
        RpcRoute('library.file_plan', _library_file_plan, scope='local'),
        RpcRoute('library.apply', lambda svc, p: svc.workflows.library_apply(p), scope='session', job_capable=True,
                 prepare=_prep_library_saved_plan, library_job_project=True),
        RpcRoute('library.remove_test_assets', lambda svc, p: svc.workflows.library_remove_test_assets(p), scope='session', job_capable=True,
                 prepare=_prep_library_saved_plan, library_job_project=True),
        RpcRoute('library.inspect', lambda svc, p: svc.workflows.library_inspect(p), scope='session'),
        RpcRoute('library.merge_plan', lambda svc, p: svc.workflows.library_merge_plan(p), scope='session'),
        RpcRoute('library.merge_apply', lambda svc, p: svc.workflows.library_merge_apply(p), scope='session', job_capable=True,
                 prepare=_prep_merge_plan, library_job_project=True),
        RpcRoute('library.merge_repair_name', lambda svc, p: svc.workflows.library_merge_repair_name(p), scope='session', job_capable=True,
                 prepare=_prep_merge_plan, library_job_project=True),
        # 3D models & device updates / footprint rebinding / deletion
        RpcRoute('library.model_search', lambda svc, p: _library_models_call(svc, p, 'search'), scope='session'),
        RpcRoute('library.model_search_more', lambda svc, p: _library_models_call(svc, p, 'search_more'), scope='session',
                 prepare=_prep_model_search_more),
        RpcRoute('library.model_inspect', lambda svc, p: _library_models_call(svc, p, 'inspect'), scope='session'),
        RpcRoute('library.model_fit_plan', _model_fit_plan, scope='session'),
        RpcRoute('library.model_import_plan', lambda svc, p: _library_import_call(svc, p, 'plan'), scope='session'),
        RpcRoute('library.model_import_apply', lambda svc, p: _library_import_call(svc, p, 'apply'), scope='session', job_capable=True,
                 prepare=_prep_model_import_apply, library_job_project=True),
        RpcRoute('library.device_update_plan', lambda svc, p: _library_models_call(svc, p, 'plan'), scope='session'),
        RpcRoute('library.device_update_apply', lambda svc, p: _library_models_call(svc, p, 'apply'), scope='session', job_capable=True,
                 prepare=_prep_device_update_apply, library_job_project=True),
        RpcRoute('library.device_footprint_plan', lambda svc, p: _device_footprint_call(svc, p, 'plan'), scope='session'),
        RpcRoute('library.device_footprint_apply', lambda svc, p: _device_footprint_call(svc, p, 'apply'), scope='session', job_capable=True,
                 prepare=_prep_device_footprint_apply, library_job_project=True),
        RpcRoute('library.device_delete_plan', lambda svc, p: _device_delete_call(svc, p, 'plan'), scope='session'),
        RpcRoute('library.device_delete_apply', lambda svc, p: _device_delete_call(svc, p, 'apply'), scope='session', job_capable=True,
                 prepare=_prep_device_delete_apply, library_job_project=True),
        # Personal symbol inspection & editing (routed via schematic_dispatch handlers)
        RpcRoute('library.symbol_inspect', _sch_symbol_handler('library.symbol_inspect'), scope='session'),
        RpcRoute('library.symbol_edit_plan', _sch_symbol_handler('library.symbol_edit_plan'), scope='session'),
        RpcRoute('library.symbol_edit_apply', _sch_symbol_handler('library.symbol_edit_apply'), scope='session', job_capable=True,
                 prepare=_prep_symbol_edit_apply, library_job_project=True),
        # Component inspection, compare & transform
        RpcRoute('component.inspect', lambda svc, p: svc.workflows.component_inspect(p), scope='session'),
        RpcRoute('component.compare', lambda svc, p: svc.workflows.component_compare(p), scope='local', is_read=True),
        RpcRoute('component.transform_plan', lambda svc, p: svc.workflows.component_transform_plan(p),
                 scope='project', explicit_project=True, skip_auto_activate=True, is_read=True,
                 job_capable=True, bounded_plan_operation='component.transform_plan'),
        RpcRoute('component.transform_apply', lambda svc, p: svc.workflows.component_transform_apply(p),
                 scope='project', explicit_project=True, skip_auto_activate=True,
                 job_capable=True, prepare_job=_prepare_transform),
        # LCSC public product, datasheet & local BOM
        RpcRoute('lcsc.product', lambda svc, p: svc.workflows.lcsc_product_info(p), scope='local', is_read=True),
        RpcRoute('lcsc.details', lambda svc, p: svc.workflows.lcsc_product_details(p), scope='local', is_read=True),
        RpcRoute('lcsc.document', lambda svc, p: svc.workflows.lcsc_datasheet_read(p), scope='local', is_read=True),
        RpcRoute('lcsc.document_image', lambda svc, p: svc.workflows.lcsc_datasheet_image(p), scope='local', is_read=True),
        RpcRoute('lcsc.bom_audit', lambda svc, p: svc.workflows.lcsc_bom_audit(p), scope='local', is_read=True),
        RpcRoute('lcsc.bom_lines', lambda svc, p: svc.workflows.lcsc_bom_lines(p), scope='local', is_read=True),
        RpcRoute('lcsc.bom_product', lambda svc, p: svc.workflows.lcsc_bom_product(p), scope='local', is_read=True),
    )


ROUTES = build_routes()
