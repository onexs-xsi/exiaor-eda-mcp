"""Standalone rule extraction for the official JLCEDA Pro autoroute JSON format.

Board Lab imports this data as a read-only baseline. The conservative routing
policy is separate from the retained per-layer mirror rules.

The editor's export converts dimensions to mm but emits no unit field. The
rule configuration API supplies a separate, unit-labelled spacing matrix.
Raw document RULE records use a different representation.
"""
import math


EXPORT_APIS=frozenset({'pcb_ManufactureData.getAutoRouteJsonFile',
                       'pcb_ManufactureData.getAutoRouteJsonFileForJRouter'})
COPPER_CLEARANCES=('trackToTrack','trackToVia','trackToPad','trackToFillRegion',
                   'trackToProhibitedRegion','viaToVia','viaToPad','viaToFillRegion',
                   'viaToProhibitedRegion')
EDGE_CLEARANCES=('trackToBoardOutline','viaToBoardOutline')
RULE_CONFIGURATION_API = 'pcb_Drc.getCurrentRuleConfiguration'
_ZONE = 'Copper/Plane Zone'
_ZONE_COUNTERPARTS = {
    'track': ('Track',), 'via': ('Via',),
    'pad': ('SMD Pad', 'TH Pad', 'SMD Test Point', 'TH Test Point'),
    'fill': ('Fill Region/Teardrop',), 'poured': (_ZONE,),
    'outline': ('Board Outline',), 'slot': ('Slot Region',), 'hole': ('Hole',),
}


def _number(value,label,positive=False):
    if (isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value)
            or value<0 or positive and value==0):
        raise ValueError(f'{label} must be a finite {"positive" if positive else "nonnegative"} number')
    return float(value)


def outline_slot_rule(configuration):
    """Read the enabled default spacing for the board outline and slot region."""
    try:
        spacing = configuration['config']['Spacing']['Safe Spacing']
        [(name, rule)] = [(name, row) for name, row in spacing.items()
                          if isinstance(row, dict) and row.get('isSetDefault') is True]
        scale = {'mm': 1, 'mil': .0254}[rule['unit'].lower()]
        rows, columns = rule['row'], rule['column']
        if (not isinstance(rows, list) or not isinstance(columns, list)
                or rows.count('Board Outline') != 1 or columns.count('Slot Region') != 1):
            return None
        row, column = rows.index('Board Outline'), columns.index('Slot Region')
        limits = {_number(table['content'][row][column], 'Board Outline to Slot Region') * scale
                  for table in rule['tables'].values() if table.get('status') == 1}
        [minimum] = limits
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None
    return {'source_api': RULE_CONFIGURATION_API, 'name': name, 'minimum_mm': minimum}


def hole_gap_rule(configuration):
    """Read the default hole-to-hole rule from the native, unit-labelled configuration."""
    try:
        spacing = configuration['config']['Spacing']['Other Spacing']
        [(name, rule)] = [(name, row) for name, row in spacing.items()
                          if isinstance(row, dict) and row.get('isSetDefault') is True]
        scale = {'mm': 1, 'mil': .0254}[rule['unit'].lower()]
        minimum = _number(rule['form']['hole2Hole'], 'Hole to Hole') * scale
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return {'source_api': RULE_CONFIGURATION_API, 'name': name, 'minimum_mm': minimum}


def copper_zone_rules(configuration, names):
    """Read zone clearances by the same native preset names used in the routing export."""
    try:
        spacing = configuration['config']['Spacing']['Safe Spacing']
    except (KeyError, TypeError):
        return {}
    result = {}
    for name in names:
        try:
            rule = spacing[name]
            scale = {'mm': 1, 'mil': .0254}[rule['unit'].lower()]
            rows, columns = rule['row'], rule['column']
            if rows.count(_ZONE) != 1 or columns.count(_ZONE) != 1:
                continue
            zone_row, zone_column = rows.index(_ZONE), columns.index(_ZONE)
            tables = [table['content'] for table in rule['tables'].values() if table.get('status') == 1]
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
        gaps = {}
        for kind, labels in _ZONE_COUNTERPARTS.items():
            try:
                indices = [(zone_row, columns.index(label)) if rows.index(label) <= zone_row
                           else (rows.index(label), zone_column) for label in labels]
                for label in labels:
                    if rows.count(label) != 1 or (label != 'Hole' and columns.count(label) != 1):
                        raise ValueError(f'Ambiguous spacing matrix label: {label}')
                # Keep values known to apply across the pad kinds and enabled layer tables.
                [minimum] = {_number(table[row][column], 'Copper/Plane Zone') * scale for table in tables
                             for row, column in indices}
            except (IndexError, KeyError, TypeError, ValueError):
                continue
            gaps[kind] = minimum
        if gaps:
            result[name] = {'source_api': RULE_CONFIGURATION_API, 'clearances_mm': gaps}
    return result


def _layers(value,label):
    if (not isinstance(value,list) or not value or
            any(isinstance(v,bool) or not isinstance(v,int) or v not in (1,2,*range(15,45)) for v in value) or
            len(value)!=len(set(value))):
        raise ValueError(f'{label} must identify distinct physical copper layers')
    return list(value)


def _rule_records(rules,kind,name,layers):
    table=rules.get(kind)
    records=table.get(name) if isinstance(table,dict) and isinstance(name,str) else None
    if not isinstance(records,list) or not records:
        raise ValueError(f'Official {kind} rule is missing: {name!r}')
    result={}
    for row in records:
        if not isinstance(row,dict) or ('layer' in row)==('layers' in row):
            raise ValueError(f'{kind}.{name} needs exactly one layer or layers selector')
        # The official exporter uses singular `layer` when rules differ by layer.
        covered=_layers(row['layers'] if 'layers' in row else [row['layer']],f'{kind}.{name}')
        for layer in covered:
            if layer in result:raise ValueError(f'{kind}.{name} has ambiguous coverage for layer {layer}')
            result[layer]=row
    if set(layers)-result.keys():
        raise ValueError(f'{kind}.{name} has no rule for requested layers: {sorted(set(layers)-result.keys())}')
    return {layer:result[layer] for layer in layers}


def _width(value,label):
    if not isinstance(value,list) or len(value)!=3:
        raise ValueError(f'{label} needs the official [minimum, default, maximum] tuple')
    minimum,preferred,maximum=[_number(v,label,True) for v in value]
    if not minimum<=preferred<=maximum:raise ValueError(f'{label} has inconsistent minimum/default/maximum')
    return dict(minimum_mm=minimum,preferred_mm=preferred,maximum_mm=maximum)


def parse_autoroute_rules(source,nets,*,source_api,layers=None,for_mirror=False):
    """Read layer-specific rules without replacing unknown values with defaults.

    Via exports contain preferred diameter/drill only, not their native min/max.
    The result reports that distinction for callers instead of inventing minima.
    """
    if source_api not in EXPORT_APIS:
        raise ValueError('Dimensions require provenance from the official autoroute export API')
    if not isinstance(source,dict):raise ValueError('Official autoroute JSON is unavailable or is not an object')
    if any(key in source and source[key]!='mm' for key in ('unit','units')):
        raise ValueError('Unit declaration conflicts with the official millimetre export format')
    if (not isinstance(nets,list) or not nets and not for_mirror or
            any(not isinstance(n,str) or not n for n in nets) or len(set(nets))!=len(nets)):
        raise ValueError('Provide distinct named networks')
    raw_layers=source.get('layers')
    if isinstance(raw_layers,list):
        if any(not isinstance(row,dict) or not isinstance(row.get('isRoute'),bool) for row in raw_layers):
            raise ValueError('Official routing layer records are incomplete')
        active=_layers([row.get('layerID') for row in raw_layers if row['isRoute']],'Export routing layers')
    elif isinstance(raw_layers,dict):
        active=_layers(raw_layers.get('route'),'Export routing layers')
    else:raise ValueError('Official routing layers are unavailable')
    selected=active if layers is None else _layers(layers,'Requested layers')
    if set(selected)-set(active):raise ValueError('Requested layers include layers disabled by the official export')
    rules=source.get('rules');entries=source.get('nets');classes=source.get('classes')
    if not isinstance(rules,dict) or not isinstance(entries,list) or not isinstance(classes,dict):
        raise ValueError('Official rules, network mapping or class membership is unavailable')
    index={}
    for row in entries:
        if not isinstance(row,dict) or not isinstance(row.get('net'),str):
            raise ValueError('Invalid official network rule mapping')
        if row['net'] in index:raise ValueError(f'Ambiguous official network rule mapping: {row["net"]}')
        index[row['net']]=row
    pairs=classes.get('differentialPairClasses')
    if not isinstance(pairs,dict):raise ValueError('Official differential pair membership is unavailable')
    members={}
    for name,pair in pairs.items():
        if (not isinstance(pair,list) or len(pair)!=2 or pair[0]==pair[1] or
                any(not isinstance(v,str) or not v for v in pair)):
            raise ValueError(f'Invalid official differential pair class: {name}')
        for net in pair:
            if net in members:raise ValueError(f'Network belongs to multiple differential pairs: {net}')
            members[net]=name
    # Shared presets avoid reinterpreting the same layer rows for every network.
    common = {}
    def layer_rules(kind, name):
        key = kind, name
        if key not in common:
            common[key] = _rule_records(rules, kind, name, selected)
        return common[key]

    result={}
    for net in nets:
        if net not in index:raise ValueError(f'Network missing from the official autoroute export: {net}')
        row=index[net]
        if not for_mirror and row.get('routing') is not True:raise ValueError(f'Network is disabled for routing in the official export: {net}')
        safe=layer_rules('safeClearances',row.get('safeClearance'))
        widths=layer_rules('trackWidths',row.get('trackWidth'))
        by_layer={}
        for layer in selected:
            gaps={key:_number(safe[layer].get(key),f'{net}.L{layer}.{key}')
                  for key in (*COPPER_CLEARANCES,*EDGE_CLEARANCES)}
            by_layer[layer]=dict(clearances_mm=gaps,clearance_mm=max(gaps[k] for k in COPPER_CLEARANCES),
                                 edge_clearance_mm=max(gaps[k] for k in EDGE_CLEARANCES),
                                 track_width=_width(widths[layer].get('trackWidth'),f'{net}.L{layer}.trackWidth'))
        via_table=rules.get('viaSizes');via_name=row.get('viaSize')
        via=via_table.get(via_name) if isinstance(via_table,dict) and isinstance(via_name,str) else None
        if not isinstance(via,list) or len(via)!=2:raise ValueError(f'Official via diameter/drill tuple missing: {net}')
        diameter,hole=[_number(value,f'{net}.viaSize',True) for value in via]
        if hole>=diameter:raise ValueError(f'Official via hole must be smaller than its diameter: {net}')
        minimum=max(v['track_width']['minimum_mm'] for v in by_layer.values())
        maximum=min(v['track_width']['maximum_mm'] for v in by_layer.values())
        preferred=max(v['track_width']['preferred_mm'] for v in by_layer.values())
        if minimum > maximum and not for_mirror:
            raise ValueError(f'No common trace width satisfies all requested layers: {net}')
        shared_width = (dict(minimum_mm=minimum, preferred_mm=min(preferred, maximum), maximum_mm=maximum)
                        if minimum <= maximum else None)
        result[net]=dict(rule_names={key:row.get(key) for key in ('safeClearance','trackWidth','viaSize')},
            layers=by_layer,clearance_mm=max(v['clearance_mm'] for v in by_layer.values()),
            edge_clearance_mm=max(v['edge_clearance_mm'] for v in by_layer.values()),
            track_width=shared_width,
            via=dict(preferred_diameter_mm=diameter,preferred_hole_mm=hole,minimums_known=False,maximums_known=False),
            differential_pair=members.get(net))
        if for_mirror:
            result[net].update(routing_enabled=row.get('routing') is True,
                               differential_preset=row.get('differentialPair'),
                               length_preset=row.get('trackLength'))
    differential = {}
    if for_mirror:
        pair_presets = rules.get('differentialPairs', {})
        if not isinstance(pair_presets, dict):
            raise ValueError('Invalid official differential-pair presets')
        for name in pair_presets:
            differential[name] = {}
            for layer, rule in layer_rules('differentialPairs', name).items():
                gaps = rule.get('clearance')
                if not isinstance(gaps, list) or len(gaps) != 2:
                    raise ValueError(f'Invalid differential-pair clearance tuple: {name}')
                differential[name][layer] = {
                    'track_width': _width(rule.get('width'), f'{name}.L{layer}.width'),
                    'clearances_mm': [_number(v, f'{name}.clearance') for v in gaps],
                    'length_tolerance_mm': _number(rule.get('lengthTolerance'), f'{name}.lengthTolerance'),
                }
    parsed = dict(source_api=source_api,units='mm',unit_evidence='official_export_conversion',
                export_precision_mm=.001,
                layers=selected,nets=result,
                limitations=['Official viaSizes contains default geometry; native via min/max are not exported',
                             'Exported rule dimensions are rounded to 0.001 mm; host DRC remains authoritative'])
    if for_mirror:
        length_presets = rules.get('trackLengths', {})
        if not isinstance(length_presets, dict):
            raise ValueError('Invalid official length presets')
        parsed.update(differential_pairs=pairs, differential_presets=differential, length_presets_mm={})
        for name, values in length_presets.items():
            if not isinstance(values, list) or len(values) != 2:
                raise ValueError(f'Invalid official track length tuple: {name}')
            parsed['length_presets_mm'][name] = [_number(value, name) for value in values]
    return parsed


def routing_policy(source,nets,*,source_api,layers=None,widths_mm=None,clearance_mm=None,
                   via_diameter_mm=None,via_hole_mm=None):
    """Resolve conservative scalar router parameters from the extracted rules.

    Explicit widths/clearance take precedence when they satisfy native limits.
    A via override cannot reduce the exported default diameter, drill or annulus,
    because this format does not prove the actual native minimums.
    """
    parsed=parse_autoroute_rules(source,nets,source_api=source_api,layers=layers)
    if any(v['differential_pair'] is not None for v in parsed['nets'].values()):
        raise ValueError('Selected differential-pair members require a coupled routing policy')
    if widths_mm is None:widths_mm={}
    if not isinstance(widths_mm,dict) or set(widths_mm)-set(nets):
        raise ValueError('Width overrides must name only the requested networks')
    widths={}
    for net,rule in parsed['nets'].items():
        bounds=rule['track_width']
        chosen=_number(widths_mm.get(net,bounds['preferred_mm']),f'{net}.widths_mm',True)
        if not bounds['minimum_mm']-1e-9<=chosen<=bounds['maximum_mm']+1e-9:
            raise ValueError(f'Width override violates the official minimum/maximum: {net}')
        widths[net]=chosen
    clearance=max(rule['clearance_mm'] for rule in parsed['nets'].values())
    if clearance_mm is not None:
        value=_number(clearance_mm,'clearance_mm')
        if value<clearance-1e-9:raise ValueError('Clearance override is below the official minimum')
        clearance=value
    vias=[rule['via'] for rule in parsed['nets'].values()]
    hole_floor=max(v['preferred_hole_mm'] for v in vias)
    diameter_floor=max(v['preferred_diameter_mm'] for v in vias)
    annulus_floor=max(v['preferred_diameter_mm']-v['preferred_hole_mm'] for v in vias)
    hole=hole_floor if via_hole_mm is None else _number(via_hole_mm,'via_hole_mm',True)
    diameter=max(diameter_floor,hole+annulus_floor) if via_diameter_mm is None else _number(via_diameter_mm,'via_diameter_mm',True)
    if hole<hole_floor-1e-9 or diameter<diameter_floor-1e-9 or diameter-hole<annulus_floor-1e-9:
        raise ValueError('Via override reduces exported geometry; native minimum evidence is required')
    if hole>=diameter:raise ValueError('Via hole must be smaller than its diameter')
    return dict(layers=parsed['layers'],widths_mm=widths,clearance_mm=clearance,
                edge_clearance_mm=max(rule['edge_clearance_mm'] for rule in parsed['nets'].values()),
                via_diameter_mm=diameter,via_hole_mm=hole,rule_evidence=parsed)
