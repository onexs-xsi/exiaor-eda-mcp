"""Present desktop readiness without granting any native authority."""

BUSY = {'awaiting_approval':'待审批', 'queued':'排队中', 'writing':'写入中',
        'needs_review':'待核对', 'written_needs_review':'待复核'}


def availability(connected, state, documents, selected, header, plan, status, *, busy=False, submitting=False):
    sessions = state.get('sessions', []) if connected else []
    editor = state.get('editor') or {}
    bound = header.get('capture_target') or {}
    selected = selected or {}
    peer = next((s for s in sessions if s.get('id') == bound.get('session') and s.get('connected',True)), {})
    active = peer.get('document') or {}
    visible = bool(sessions or (connected and (editor.get('unconfirmed_windows') or documents)))
    match = bool(bound.get('instance_id') and bound.get('tab_id') and
                 all(selected.get(k) and selected[k] == bound.get(k) for k in ('session','project_id','document_id'))
                 and peer.get('instance_id') == bound['instance_id']
                 and active.get('project_id') == bound.get('project_id') == header.get('project_id')
                 and active.get('id') == bound.get('document_id') == header.get('document_id')
                 and active.get('tab_id') == bound['tab_id'] and active.get('type') == bound.get('document_type') == 3)
    readonly = bool(peer.get('document_read_only'))
    blocked = bool(peer.get('unsettled_write') or any(
        item.get('session') == bound.get('session') or (
            item.get('project_id') == bound.get('project_id') and item.get('document_id') == bound.get('document_id'))
        for item in state.get('blocks', [])))
    target_ok = match and not readonly and not blocked
    target = ('未连接' if not connected else '无窗口' if not visible else '未选板' if not header else
              '缺少凭据' if not bound else '请选原板' if not match else
              '只读' if readonly else '有未决请求' if blocked else '原板可用')
    receipt = (status or {}).get('state')
    ready_plan = (plan and plan.get('plan_id') and plan.get('ready') and bound and plan.get('capture_target') == bound
                  and all(plan.get(k) == header.get(k) for k in ('mirror_id','branch_id','source_fingerprint')))
    consumed = receipt and status.get('plan_id') == (plan or {}).get('plan_id')
    can_submit = bool(connected and not submitting and not busy and receipt not in BUSY and not consumed
                      and header.get('branch_id') and ready_plan and target_ok)
    reason = ('后台断开' if not connected else '提交中' if submitting else BUSY.get(receipt) or
              ('切换中' if busy else '已结束，请重新审阅' if consumed
               else '请选择候选' if not header.get('branch_id') else '先生成审阅清单' if not plan
               else '清单未就绪' if not ready_plan else target if not target_ok else '可以提交审批'))
    return dict(backend=connected, window_visible=visible, target_available=target_ok,
                can_submit=can_submit, target=target, reason=reason)
