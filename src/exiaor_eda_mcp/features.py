"""Declarative experimental feature flags shared by desktop, backend and MCP."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

FEATURES_FILENAME = 'features.json'
MAX_FILE_BYTES = 16 * 1024


@dataclass(frozen=True)
class FeatureSpec:
    key: str
    title: str
    summary: str
    experimental: bool = True
    default_enabled: bool = False
    ui_pages: tuple[str, ...] = ()
    rpc_prefixes: tuple[str, ...] = ()
    mcp_tool_prefixes: tuple[str, ...] = ()
    mcp_tools: tuple[str, ...] = ()
    mcp_tool_count_hint: int = 0
    workbench_capture_targets: tuple[str, ...] = ()
    workbench_proposal_kinds: tuple[str, ...] = ()
    workbench_navigate_fields: tuple[str, ...] = ()


BOARD_LAB_FEATURE = FeatureSpec(
    key='board_lab',
    title='绘板实验室',
    summary='离线 PCB 镜像分析、自动布线实验、绘板画布、24 项 board_lab_* MCP 工具及相关后台与协同能力。',
    experimental=True,
    default_enabled=False,
    ui_pages=('board_lab',),
    rpc_prefixes=('board_lab.',),
    mcp_tool_prefixes=('board_lab_',),
    mcp_tool_count_hint=24,
    workbench_capture_targets=('board_canvas',),
    workbench_proposal_kinds=('board_lab_apply', 'board_lab_native_write', 'board_lab_native_restore'),
    workbench_navigate_fields=('board_net', 'board_ref', 'board_viewport_mm'),
)

FEATURES: dict[str, FeatureSpec] = {
    BOARD_LAB_FEATURE.key: BOARD_LAB_FEATURE,
}


def default_flags() -> dict[str, bool]:
    return {key: spec.default_enabled for key, spec in FEATURES.items()}


def features_path(directory: Path) -> Path:
    return Path(directory) / FEATURES_FILENAME


def load_flags(directory: Path) -> dict[str, bool]:
    flags = default_flags()
    path = features_path(directory)
    try:
        stat = path.stat()
        if stat.st_size > MAX_FILE_BYTES:
            return flags
        raw = json.loads(path.read_text(encoding='utf-8-sig'))
    except (FileNotFoundError, OSError, ValueError, TypeError):
        return flags
    source = raw.get('features') if isinstance(raw, dict) and isinstance(raw.get('features'), dict) else raw
    if not isinstance(source, dict):
        return flags
    for key in FEATURES:
        value = source.get(key)
        if type(value) is bool:
            flags[key] = value
    return flags


def save_flags(directory: Path, updates: dict[str, bool]) -> dict[str, bool]:
    if not isinstance(updates, dict) or not updates:
        raise ValueError('请提供要修改的实验性功能开关。')
    for key, value in updates.items():
        if key not in FEATURES:
            raise ValueError(f'未知的实验性功能：{key}')
        if type(value) is not bool:
            raise ValueError(f'实验性功能开关值必须为布尔值：{key}')
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    merged = load_flags(root)
    merged.update(updates)
    payload = {'schema_version': 1, 'features': merged}
    target = features_path(root)
    temporary = root / f'.features-{uuid4().hex}.tmp'
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return merged


def is_enabled(directory: Path, key: str) -> bool:
    if key not in FEATURES:
        return True
    return load_flags(directory).get(key, FEATURES[key].default_enabled)


def feature_states(directory: Path) -> list[dict[str, Any]]:
    flags = load_flags(directory)
    items = []
    for key, spec in FEATURES.items():
        items.append({
            'key': key,
            'title': spec.title,
            'summary': spec.summary,
            'experimental': spec.experimental,
            'default_enabled': spec.default_enabled,
            'enabled': bool(flags.get(key, spec.default_enabled)),
            'ui_pages': list(spec.ui_pages),
            'rpc_prefixes': list(spec.rpc_prefixes),
            'mcp_tool_prefixes': list(spec.mcp_tool_prefixes),
            'mcp_tool_count_hint': spec.mcp_tool_count_hint,
        })
    return items


def disabled_error(spec: FeatureSpec) -> str:
    return f'实验性功能「{spec.title} ({spec.key})」当前已关闭；如需使用，请在工作台左下角「实验性功能」中开启。'


def feature_for_rpc(operation: str) -> FeatureSpec | None:
    if not isinstance(operation, str) or not operation:
        return None
    for spec in FEATURES.values():
        if any(operation.startswith(prefix) for prefix in spec.rpc_prefixes):
            return spec
    return None


def feature_for_mcp_tool(tool_name: str) -> FeatureSpec | None:
    if not isinstance(tool_name, str) or not tool_name:
        return None
    for spec in FEATURES.values():
        if tool_name in spec.mcp_tools or any(tool_name.startswith(prefix) for prefix in spec.mcp_tool_prefixes):
            return spec
    return None


def feature_for_page(page_key: str | None) -> FeatureSpec | None:
    if not isinstance(page_key, str) or not page_key:
        return None
    for spec in FEATURES.values():
        if page_key in spec.ui_pages:
            return spec
    return None


def feature_for_capture_target(target: str | None) -> FeatureSpec | None:
    if not isinstance(target, str) or not target:
        return None
    for spec in FEATURES.values():
        if target in spec.workbench_capture_targets:
            return spec
    return None


def feature_for_proposal_kind(kind: str | None) -> FeatureSpec | None:
    if not isinstance(kind, str) or not kind:
        return None
    for spec in FEATURES.values():
        if kind in spec.workbench_proposal_kinds:
            return spec
    return None


def feature_for_navigate_params(params: dict[str, Any] | None) -> FeatureSpec | None:
    if not isinstance(params, dict):
        return None
    page_spec = feature_for_page(params.get('page'))
    if page_spec is not None:
        return page_spec
    for spec in FEATURES.values():
        if any(params.get(field) is not None for field in spec.workbench_navigate_fields):
            return spec
    return None


def _strip_enum(prop: dict[str, Any], disallowed: set[str]) -> None:
    if 'enum' in prop and isinstance(prop['enum'], list):
        prop['enum'] = [v for v in prop['enum'] if v not in disallowed]
    for branch in prop.get('anyOf', ()):
        if isinstance(branch, dict) and 'enum' in branch and isinstance(branch['enum'], list):
            branch['enum'] = [v for v in branch['enum'] if v not in disallowed]


def sanitize_tool_schema(tool: Any, flags: dict[str, bool]) -> Any:
    """Return a copy of an MCPTool with disabled feature enums/fields removed."""
    disabled_specs = [spec for key, spec in FEATURES.items() if not flags.get(key, spec.default_enabled)]
    if not disabled_specs:
        return tool
    name = getattr(tool, 'name', '')
    if name not in {'workbench_navigate', 'workbench_capture', 'workbench_propose'}:
        return tool
    schema = deepcopy(getattr(tool, 'input_schema', None) or {})
    props = schema.get('properties')
    if not isinstance(props, dict):
        return tool
    changed = False
    if name == 'workbench_navigate':
        disallowed_pages = {p for spec in disabled_specs for p in spec.ui_pages}
        disallowed_fields = {f for spec in disabled_specs for f in spec.workbench_navigate_fields}
        if disallowed_pages and isinstance(props.get('page'), dict):
            _strip_enum(props['page'], disallowed_pages)
            changed = True
        for field in disallowed_fields:
            if field in props:
                props.pop(field, None)
                changed = True
        if isinstance(schema.get('required'), list) and disallowed_fields:
            schema['required'] = [r for r in schema['required'] if r not in disallowed_fields]
    elif name == 'workbench_capture':
        disallowed_targets = {t for spec in disabled_specs for t in spec.workbench_capture_targets}
        if disallowed_targets and isinstance(props.get('target'), dict):
            _strip_enum(props['target'], disallowed_targets)
            changed = True
    elif name == 'workbench_propose':
        disallowed_kinds = {k for spec in disabled_specs for k in spec.workbench_proposal_kinds}
        if disallowed_kinds and isinstance(props.get('kind'), dict):
            _strip_enum(props['kind'], disallowed_kinds)
            changed = True
    if not changed:
        return tool
    return tool.model_copy(update={'input_schema': schema})
