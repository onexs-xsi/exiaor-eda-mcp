"""Readable summaries of already-redacted persisted diagnostics."""
ATTENTION_RESULTS={'partial','failed','verification_failed','needs_review','needs_layout','electrical_failed',
    'save_failed','delete_partial','needs_layout_review','needs_attention','incomplete','recovery_failed',
    'failed_restored','drawn_needs_review','poured_needs_review'}

def error_text(row):
    value=row.get('error_message') or row.get('error') or row.get('interruption_reason')
    if isinstance(value,dict):value=value.get('message') or value.get('reason') or value.get('code')
    if value:return str(value)
    warnings=row.get('warning_messages') or row.get('warnings')
    if warnings:return '警告：'+str(warnings[0] if isinstance(warnings,list) else warnings)
    if row.get('result_state') in ATTENTION_RESULTS:return '业务结果待核查：'+row['result_state']
    return ''


def detail_text(row, diagnostics=None):
    fields=[('调用',row.get('tool_name') or row.get('operation') or row.get('event')),
            ('执行状态',row.get('state') or row.get('level')),('业务结果',row.get('result_state') or row.get('acceptance')),
            ('开始时间',row.get('started') or row.get('time')),('结束时间',row.get('finished')),
            ('耗时（毫秒）',row.get('elapsed_ms',row.get('observed_elapsed_ms'))),
            ('调用者',row.get('client_name') or row.get('client_id')),('调用者 ID',row.get('client_id')),
            ('工程',row.get('project_id')),('图纸',row.get('document_id')),('EDA 会话',row.get('session')),
            ('任务',row.get('job_id')),('API',row.get('api_path')),('阶段',row.get('stage')),
            ('原始响应（字节）',row.get('raw_response_bytes')),('返回响应（字节）',row.get('response_bytes')),
            ('参数字段',', '.join(row.get('argument_keys') or [])),('调用 ID',row.get('id')),
            ('Trace',row.get('trace_id')),('请求 ID',row.get('request_id')),('大响应 ID',row.get('artifact_id'))]
    groups = (
        ('调用信息', ('调用', '执行状态', '业务结果', '阶段', 'API', '调用者')),
        ('执行与响应', ('开始时间', '结束时间', '耗时（毫秒）', '原始响应（字节）', '返回响应（字节）', '参数字段')),
        ('关联对象', ('工程', '图纸', 'EDA 会话', '任务')),
        ('追踪标识', ('调用者 ID', '调用 ID', 'Trace', '请求 ID', '大响应 ID')),
    )
    values = dict(fields)
    lines = []
    for heading, names in groups:
        section = [f'{title}：{values[title]}' for title in names if values[title] not in ('', None)]
        if section:
            if lines:
                lines.append('')
            lines.extend([heading, *section])
    entries=[row]+(diagnostics or {}).get('items',[])
    seen=set();details=[]
    for entry in entries:
        text=error_text(entry)
        if not text and entry.get('state') not in ('failed','interrupted','cancelled') and not entry.get('requires_attention'):continue
        identity=(entry.get('id'),text)
        if identity in seen:continue
        seen.add(identity)
        context = ' / '.join(str(entry.get(k)) for k in ('stage','api_path','operation') if entry.get(k))
        if context:
            details.append(context)
        if text:details.append(text)
        elif entry.get('warning_count'):details.append(f'警告 {entry["warning_count"]} 项；旧记录未保存警告正文，请查看任务结果或大响应。')
        else:details.append('此记录未保存具体原因；请检查关联阶段、任务结果或大响应。')
        for key,title in [('error_type','错误类型'),('error_code','错误代码'),('error_details','错误详情')]:
            if entry.get(key):details.append(f'{title}：{entry[key]}')
        for warning in (entry.get('warning_messages') or [])[1:]:details.append('警告：'+str(warning))
        if entry.get('warning_count',0)>len(entry.get('warning_messages') or []):
            details.append('警告正文为有限摘要，完整结果见任务／响应。')
        details.append('')
    if details:lines=['异常与警告',*details,*lines]
    if diagnostics and diagnostics.get('truncated'):lines.insert(0,f'关联异常共 {diagnostics["total"]} 条，显示最近 50 条；其余可在所有阶段中筛选或导出。')
    return '\n'.join(lines)
