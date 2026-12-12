"""Retain the mirror's official rule provenance and unresolved constraints."""
from dataclasses import dataclass, asdict, replace

from ..pcb_rules import copper_zone_rules, hole_gap_rule, outline_slot_rule, parse_autoroute_rules
from .ir import BoardSnapshot, CoverageWarning


@dataclass(frozen=True, slots=True)
class RuleSet:
    state: str
    source_api: str | None
    export_sha256: str | None
    export_precision_mm: float | None
    copper_layers: tuple[str, ...]
    net_rules: dict
    differential_pairs: dict
    differential_presets: dict
    length_presets_mm: dict
    equal_length_groups: dict
    limitations: tuple[str, ...]


def _groups(capture):
    groups = (capture.get("native") or {}).get("equal_length_groups")
    result = {}
    for group in groups if isinstance(groups, list) else ():
        if isinstance(group, dict):
            name = group.get("name") or group.get("groupName") or group.get("equalLengthNetGroupName")
            nets = group.get("nets")
            if isinstance(name, str) and isinstance(nets, list) and all(isinstance(n, str) for n in nets):
                result[name] = list(nets)
    native = ((capture.get("netlist_export") or {}).get("data") or {}).get("equalLengthNetGroup")
    for name, data in native.items() if isinstance(native, dict) else ():
        if isinstance(data, dict):
            data = data.get("nets") or data.get("netNames")
        if isinstance(data, list) and all(isinstance(n, str) for n in data):
            result.setdefault(name, data)
    return result


def with_rules(board: BoardSnapshot, capture: dict) -> BoardSnapshot:
    source = capture.get("rules_export") or {}
    data = source.get("data")
    by_native = {int(native): layer.id for layer in board.layers if layer.copper_index is not None
                 and (native := board.source.layer_ids.get(layer.id)) is not None}
    warnings = []
    try:
        rows = data.get("nets") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("未取得官方自动布线规则")
        rules = parse_autoroute_rules(data, [row.get("net") for row in rows], source_api=source.get("api"), for_mirror=True)
        # Keep host layer numbers at the adapter boundary.
        net_rules = {net: {**rule, "layers": {by_native[i]: value for i, value in rule["layers"].items()}}
                     for net, rule in rules["nets"].items()}
        diff = {name: {by_native[i]: value for i, value in layers.items()}
                for name, layers in rules["differential_presets"].items()}
        missing = sorted({net.name for net in board.nets} - net_rules.keys())
        if missing:
            warnings.append(CoverageWarning("rules", "missing_net_rules", f"{len(missing)} 个网络没有官方规则映射"))
        if set(rules["layers"]) != by_native.keys():
            warnings.append(CoverageWarning("rules", "disabled_layer_rules", "部分物理铜层未启用自动布线规则"))
        rule_set = RuleSet("partial" if warnings else "available", source.get("api"), source.get("sha256"), rules["export_precision_mm"],
                           tuple(by_native[i] for i in rules["layers"]), net_rules, rules["differential_pairs"],
                           diff, rules["length_presets_mm"], _groups(capture),
                           ("过孔导出只含首选外径与钻孔径，最小值和最大值未知。",
                            "间距与线宽以官方导出为准，规则尺寸精度为 0.001 mm。"))
    except (KeyError, TypeError, ValueError) as error:
        warnings.append(CoverageWarning("rules", "rules_unavailable", f"官方规则无法完整解析：{error}"))
        rule_set = RuleSet("unavailable", source.get("api"), source.get("sha256"), None, (), {}, {}, {}, {}, _groups(capture), ())
    pairs = {member: name for name, members in rule_set.differential_pairs.items() for member in members}
    length_groups = {}
    for name, members in rule_set.equal_length_groups.items():
        for member in members:
            length_groups.setdefault(member, name)
    networks = tuple(replace(net, differential_pair=pairs.get(net.name, net.differential_pair),
                             length_group=length_groups.get(net.name, net.length_group)) for net in board.nets)
    audit = {**board.coverage_audit, "rules": {"decoded": len(rule_set.net_rules), "protected": 0, "missing": len(warnings)}}
    rules = asdict(rule_set)
    native = capture.get("native") or {}
    configuration = native.get("rule_configuration")
    if spacing := outline_slot_rule(configuration):
        rules["outline_slot"] = spacing
    if spacing := hole_gap_rule(configuration):
        rules["hole_gap"] = spacing
    names = {rule["rule_names"]["safeClearance"] for rule in rule_set.net_rules.values()}
    if spacing := copper_zone_rules(configuration, names):
        rules["copper_zone"] = spacing
    if native.get("ratline_calculation_status") == "active":
        from .calibration import native_ratline_evidence

        if evidence := native_ratline_evidence(board, native):
            rules["native_ratlines"] = evidence
    return replace(board, nets=networks, rules=rules, coverage_audit=audit,
                   coverage_warnings=(*board.coverage_warnings, *warnings))
