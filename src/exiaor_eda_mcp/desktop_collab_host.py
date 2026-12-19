"""WorkbenchBridge collaboration host: UI state snapshot, remote commands and proposal approval bar."""
from __future__ import annotations

import base64

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt

from . import __version__ as DESKTOP_VERSION
from .desktop_widgets import document_parameters, rows
from .features import (
    disabled_error, feature_for_capture_target, feature_for_navigate_params,
    feature_for_page, feature_for_proposal_kind,
)


def snapshot_ui_state(window, page_keys: tuple[str, ...]) -> dict:
    idx = window.pages.currentIndex() if hasattr(window, 'pages') else 0
    page_key = page_keys[idx] if 0 <= idx < len(page_keys) else 'overview'
    sessions = rows(window.state.get('sessions'))
    selected_doc = window._selected_document() if hasattr(window, 'documents_tree') else None
    selected_doc_id = document_parameters(selected_doc) if selected_doc else None
    state = {
        'workbench_id': window.workbench_id,
        'version': DESKTOP_VERSION,
        'window_title': window.windowTitle(),
        'collab_mode': window._collab_mode,
        'revision': window._ui_revision,
        'active_page': page_key,
        'active_page_index': idx,
        'active_page_title': window._nav_labels[idx] if 0 <= idx < len(window._nav_labels) else '',
        'sidebar_collapsed': window._sidebar_collapsed,
        'window_size': [window.width(), window.height()],
        'backend_loaded': window.loaded,
        'eda_sessions_count': len([s for s in sessions if s.get('connected', True)]),
        'documents_count': len(window._documents),
        'selected_document': selected_doc_id,
        'pending_proposals_count': len(window._pending_proposals),
        'banner_visible': window.banner_frame.isVisible() if hasattr(window, 'banner_frame') else False,
        'banner_text': window.banner.text() if hasattr(window, 'banner') and window.banner_frame.isVisible() else '',
        'blocks_count': len(rows(window.state.get('blocks'))),
        'experimental_features': dict(window._feature_flags),
        'visible_pages': [
            key for key in page_keys
            if (feature_for_page(key) is None or window.is_feature_enabled(feature_for_page(key).key))
        ],
    }
    for plugin in window._page_plugins:
        if plugin.ui_state is None:
            continue
        enabled = plugin.feature_key is None or window.is_feature_enabled(plugin.feature_key)
        widget = window._plugin_widgets.get(plugin.page_key)
        state[plugin.page_key] = plugin.ui_state(widget) if (enabled and widget is not None) else None
    return state


def handle_bridge_command(window, page_keys: tuple[str, ...], request_id: str, action: str, params: dict, caller: dict) -> None:
    if window._closed:
        return
    try:
        if action == 'capture':
            target = str(params.get('target') or 'window')
            max_width = max(320, min(2560, int(params.get('max_width') or 1440)))
            capture_plugin = next((p for p in window._page_plugins if target in p.capture_targets), None)
            if capture_plugin is not None and capture_plugin.handle_capture is not None:
                spec = feature_for_capture_target(target)
                if spec is not None and not window.is_feature_enabled(spec.key):
                    raise ValueError(disabled_error(spec))
                pixmap = capture_plugin.handle_capture(window.ensure_plugin_page(capture_plugin.page_key), target, max_width)
            else:
                widget = window.pages.currentWidget() if target == 'current_page' else window
                pixmap = widget.grab()
            if pixmap.width() > max_width:
                pixmap = pixmap.scaledToWidth(max_width, Qt.TransformationMode.SmoothTransformation)
            raw = QByteArray()
            buf = QBuffer(raw)
            buf.open(QIODevice.OpenModeFlag.WriteOnly)
            pixmap.save(buf, 'PNG')
            buf.close()
            result = {
                'workbench_id': window.workbench_id,
                'target': target,
                'mime': 'image/png',
                'width': pixmap.width(),
                'height': pixmap.height(),
                'active_page': page_keys[window.pages.currentIndex()],
                'revision': window._ui_revision,
                'base64': base64.b64encode(bytes(raw)).decode('ascii'),
            }
            window.bridge.send_command_result(request_id, True, result)
            return

        if action == 'navigate':
            nav_spec = feature_for_navigate_params(params)
            if nav_spec is not None and not window.is_feature_enabled(nav_spec.key):
                raise ValueError(disabled_error(nav_spec))
            page_arg = params.get('page')
            for plugin in window._page_plugins:
                if plugin.handle_navigate is None or not any(params.get(f) is not None for f in plugin.navigate_fields):
                    continue
                outcome = plugin.handle_navigate(window, window.ensure_plugin_page(plugin.page_key), params)
                if outcome == '__revision_conflict__':
                    window.bridge.send_command_result(request_id, True, {
                        'accepted': False, 'applied': False, 'reason': 'revision_conflict',
                        'current_revision': window._ui_revision,
                    })
                    return
                if outcome:
                    page_arg = page_arg or outcome
            if page_arg is not None:
                if page_arg not in page_keys:
                    raise ValueError(f'Unknown page key: {page_arg}')
                window.navigate(page_keys.index(page_arg))
            if 'sidebar_collapsed' in params and params['sidebar_collapsed'] is not None:
                window.toggle_sidebar(bool(params['sidebar_collapsed']))
            caller_name = caller.get('name') or '协同工具'
            note = str(params.get('note') or '').strip()
            msg = f'{caller_name} 协同切换至「{window.page_title.text()}」' + (f'：{note}' if note else '')
            window._show_collab_notice(msg)
            window.bridge.send_command_result(request_id, True, {
                'active_page': page_keys[window.pages.currentIndex()],
                'sidebar_collapsed': window._sidebar_collapsed,
                'revision': window._ui_revision,
            })
            return

        if action == 'notify_navigation':
            nav_spec = feature_for_navigate_params(params)
            if nav_spec is not None and not window.is_feature_enabled(nav_spec.key):
                raise ValueError(disabled_error(nav_spec))
            inferred_page = next(
                (p.page_key for p in window._page_plugins if any(params.get(f) is not None for f in p.navigate_fields)),
                None,
            )
            page_arg = params.get('page') or inferred_page
            idx = page_keys.index(page_arg) if page_arg in page_keys else None
            page_label = window._nav_labels[idx] if idx is not None else '指定页面'
            caller_name = caller.get('name') or '协同工具'
            note = str(params.get('note') or '').strip()
            msg = f'{caller_name} 建议查看「{page_label}」' + (f'：{note}' if note else '')
            window._show_collab_notice(msg, suggested_page=idx)
            window.bridge.send_command_result(request_id, True, {
                'notified': True,
                'suggested_page': page_arg,
                'revision': window._ui_revision,
            })
            return

        raise ValueError(f'Unsupported workbench command: {action}')
    except Exception as error:
        window.bridge.send_command_result(request_id, False, None, str(error))


def on_proposal_received(window, proposal: dict) -> None:
    pid = proposal.get('proposal_id')
    if not pid:
        return
    items = [p for p in window._pending_proposals if p.get('proposal_id') != pid]
    if proposal.get('state', 'pending') == 'pending':
        items.insert(0, proposal)
    render_proposals(window, items)


def render_proposals(window, items: list) -> None:
    def _proposal_allowed(item: dict) -> bool:
        spec = feature_for_proposal_kind(item.get('kind'))
        if spec is not None and not window.is_feature_enabled(spec.key):
            return False
        for plugin in window._page_plugins:
            if plugin.filter_proposal is not None and not plugin.filter_proposal(window, item):
                return False
        return True

    pending = [
        item for item in items
        if isinstance(item, dict) and item.get('state', 'pending') == 'pending' and _proposal_allowed(item)
    ]
    window._pending_proposals = pending
    if not pending:
        window.proposal_frame.hide()
        return
    current = pending[0]
    caller_name = ((current.get('caller') or {}).get('name') or '协同工具')
    extra = f'（另有 {len(pending) - 1} 项待定）' if len(pending) > 1 else ''
    window.proposal_title.setText(f'协同提议 #{current.get("proposal_id")} · {current.get("title", "")}{extra}')
    window.proposal_meta.setText(f'发起方：{caller_name} · {current.get("summary", "")}')
    approve_text = next(
        (text for plugin in window._page_plugins if plugin.proposal_approve_label is not None
         for text in (plugin.proposal_approve_label(current),) if text),
        '批准',
    )
    window.proposal_approve_button.setText(approve_text)
    window.proposal_frame.show()


def decide_current_proposal(window, decision: str) -> None:
    if not window._pending_proposals:
        return
    current = window._pending_proposals[0]
    pid = str(current.get('proposal_id') or '')
    if not pid:
        return
    if getattr(window, '_bridge_enabled', False) and window._bridge_connected:
        window.bridge.send_proposal_decision(pid, decision, '')
    else:
        window.perform('workbench.proposal_decide', {'proposal_id': pid, 'decision': decision})
    remaining = [item for item in window._pending_proposals if item.get('proposal_id') != pid]
    render_proposals(window, remaining)
    window._show_banner(f'已提交{"批准" if decision == "approved" else "驳回"}决定 #{pid}，请以回执为准。')
    window._bump_ui_state()
