"""Small domain navigation over the actual registered MCP catalog.

Tool membership is owned declaratively by each domain registrar (via ToolRegistrar)
instead of being duplicated here.
"""
from typing import Literal

Domain = Literal['all', 'connection', 'api', 'selection', 'schematic', 'layout', 'review', 'pcb', 'library', 'jobs', 'data', 'recovery']

DOMAINS: dict[str, str] = {
    'connection': '连接、文档与协作',
    'api': '官方 API 与能力探测',
    'selection': '器件选型与商城资料',
    'schematic': '原理图电路意图与自动化',
    'layout': '原理图布局与文字',
    'review': '电气与工程审查',
    'pcb': 'PCB 测量与布局布线',
    'library': '个人库、符号封装与 3D',
    'jobs': '持久任务与工作流',
    'data': '备份、产物、日志与性能',
    'recovery': '测试夹具与界面恢复',
}


def page(tools, domain='all', query='', offset=0, limit=10, *, tool_domains=None, extra_domains=None):
    index = dict(tool_domains or {})
    if extra_domains:
        index.update(extra_domains)
    counts = {key: sum(index.get(t.name) == key for t in tools) for key in DOMAINS}
    result = []
    words = query.casefold().split()
    exact = next((t.name for t in tools if t.name.casefold() == query.strip().casefold()), None)
    for tool in sorted(tools, key=lambda item: item.name):
        key = index.get(tool.name, 'other')
        label = DOMAINS.get(key, '其他')
        if domain != 'all' and key != domain:
            continue
        if exact and tool.name != exact:
            continue
        searchable = ' '.join((tool.name, tool.description or '', key, label)).casefold()
        if not all(word in searchable for word in words):
            continue
        hints = tool.annotations
        result.append({
            'name': tool.name,
            'domain': key,
            'summary': (tool.description or '').split('. ')[0][:200],
            'required': tool.input_schema.get('required', []),
            'read_only': hints.read_only_hint if hints else None,
            'destructive': hints.destructive_hint if hints else None,
        })
    return {
        'total': len(result),
        'offset': offset,
        'items': result[offset:offset + limit],
        'next_offset': offset + limit if offset + limit < len(result) else None,
        'domains': [{'id': key, 'label': label, 'tools': counts[key]} for key, label in DOMAINS.items()],
        'scope': 'Navigation summaries only; actual tool schemas and backend guards define inputs/effects. Does not hide tools from MCP initialization.',
    }
