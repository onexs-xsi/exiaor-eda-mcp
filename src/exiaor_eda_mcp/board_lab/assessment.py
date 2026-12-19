"""What was actually observed, independently of whether a job terminated."""
from ..pcb_rules import EXPORT_APIS, RULE_CONFIGURATION_API

GROUPS = 'pcb_Drc.getAllEqualLengthNetGroups'
NETLIST = 'pcb_ManufactureData.getNetlistFile'
LABELS = dict(source='PCB 源', geometry='几何测量', rules='规则', netlist='制造网表',
              ratlines='飞线', groups='工程等长组', inventory='对象清单')


def decision(state, *, ready=None, reason=None):
    proceed = state in {'completed', 'verified', 'restored', 'simulated'} or (
        state == 'planned' and ready is True)
    return dict(can_continue=proceed, requires_attention=not proceed,
                reason=reason or (None if proceed else state))


def limitations(header):
    """Report limits on derived results without discarding a useful local candidate."""
    health = header.get('capture_health')
    if not health or not health['requires_attention']:
        return {}
    return dict(capture_health=health, requires_attention=True, can_continue=False,
                reason='capture_incomplete' if health['warnings'] else 'coverage_warning')


def requires_groups(context):
    return any(row.get('operation') == 'match_length' and row.get('group')
               for row in (context or {}).get('signal_constraints', []))


def assess(board, capture):
    missing = set(capture['unavailable_reads'])
    native = capture['native']
    stats = capture['measurements']
    sections = {}
    blockers = []
    warnings = []

    def add(key, state, detail, *, required=False):
        sections[key] = dict(label=LABELS[key], state=state, detail=detail)
        if state in ('missing', 'not_attempted'):
            message = f'{LABELS[key]} · {detail}'
            warnings.append(message)
            if required:
                blockers.append(message)

    add('source', 'verified', '首尾身份与内容指纹一致')
    gaps = sum(v['missing'] for k, v in board.coverage_audit.items() if k != 'rules')
    bad_geometry = bool(gaps or stats['missing'] or stats['not_attempted'] or
                        any(w.code in {'component_envelope', 'stackup_count', 'child_pad_inventory'}
                            for w in board.coverage_warnings))
    add('geometry', 'missing' if bad_geometry else 'verified',
        f"已确认 {stats['confirmed']}/{stats['total']}，缺失 {len(stats['missing'])}，"
        f"未尝试 {len(stats['not_attempted'])}，解码缺口 {gaps}", required=True)
    sections['geometry'].update({key: len(stats[key]) for key in ('missing','not_attempted')})
    has_spacing = any(board.rules.get(key) for key in ('outline_slot', 'hole_gap', 'copper_zone'))
    rule_ok = board.rules.get('state') == 'available' and has_spacing and RULE_CONFIGURATION_API not in missing
    alt = bool(EXPORT_APIS & missing)
    add('rules', ('alternate' if alt else 'verified') if rule_ok else 'missing',
        (board.rules.get('source_api') or '导出不可用') if rule_ok else '布线规则或间距矩阵未完整核验',
        required=True)
    netlist = capture['netlist_export']
    add('netlist', 'verified' if netlist else 'missing',
        '已核对工程' if netlist else '无法核对制造网表')
    rows = native.get('equal_length_groups')
    valid = isinstance(rows, list) and all(
        isinstance(row, dict) and any(isinstance(row.get(k), str) and row[k]
                                     for k in ('name','groupName','equalLengthNetGroupName'))
        and isinstance(row.get('nets'), list) and all(isinstance(n, str) for n in row['nets'])
        for row in rows)
    fallback = ((netlist or {}).get('data') or {}).get('equalLengthNetGroup')
    def valid_nets(entry):
        if isinstance(entry, dict):
            entry = entry.get('nets', entry.get('netNames'))
        return isinstance(entry, list) and all(isinstance(n, str) for n in entry)
    alternate = isinstance(fallback, dict) and all(valid_nets(group) for group in fallback.values())
    add('groups', 'verified' if valid else 'alternate' if alternate else 'missing',
        f"{len(board.rules.get('equal_length_groups', {}))} 组" if valid or alternate else '未知，不能按工程组调谐')
    ratlines = native.get('ratlines') or {}
    complete = (ratlines.get('complete') and native.get('ratline_calculation_status') == 'active'
                and all(isinstance(item, dict) for item in ratlines['items']))
    add('ratlines', 'verified' if complete else 'missing',
        f"{len(ratlines['items'])} 条" if complete else '飞线分页不完整或计算状态未确认')
    other = sorted(missing - EXPORT_APIS - {NETLIST, GROUPS, RULE_CONFIGURATION_API, 'api.read_batch',
        'pcb_Document.getRatlines', 'pcb_Document.getCalculatingRatlineStatus',
        'pcb_PrimitiveComponent.getAllPinsByPrimitiveId', 'pcb_Primitive.getPrimitivesBBox'})
    add('inventory', 'missing' if other else 'verified', '、'.join(other) or '清单读取完成', required=True)
    return dict(sections=sections, captured_at=capture['captured_at'], warnings=warnings,
                write_blockers=blockers, requires_attention=bool(warnings or board.coverage_warnings))


def blockers(header, context=None):
    health = header.get('capture_health')
    if not health or not header.get('capture_target'):
        return ['缺少采集范围或窗口凭据，请重新采集并审阅']
    result = list(health['write_blockers'])
    if ((context or {}).get('requires_groups') or requires_groups(context)) and health['sections']['groups']['state'] == 'missing':
        result.append('工程等长组未确认，请重新采集后核对信号约束')
    return result
