"""Bounded deterministic design review, independent of the drawing's assembly intent.

This is not native ERC, SPICE, or a substitute for component datasheets/PCB checks.
No third-party MCP implementation is used.
"""
from collections import Counter, defaultdict
import re

from .review_models import ReviewConstraints, PinRule, BiasRule, DecouplingRule

ESP_SOURCE='https://docs.espressif.com/projects/esp-hardware-design-guidelines/en/latest/esp32s3/schematic-checklist.html'


def passive_value(text, kind):
    """Parse an explicit unit, keeping milliohms distinct from megohms."""
    units={'R':r'(?:Ω|ohms?|Ohms?)','C':r'F'}
    match=re.fullmatch(r'\s*(\d+(?:\.\d+)?|\.\d+)\s*([pnuµμmkKM]?)\s*'+units[kind]+r'\s*',str(text))
    if not match:return None
    multiplier={'':1,'p':1e-12,'n':1e-9,'u':1e-6,'µ':1e-6,'μ':1e-6,'m':1e-3,'k':1e3,'K':1e3,'M':1e6}
    return float(match[1])*multiplier[match[2]]


def analyze(graph, constraints):
    cfg=ReviewConstraints.model_validate(constraints)
    byref=defaultdict(list)
    for c in graph['parts'].values():byref[c['ref']].append(c)
    findings=[];checks=0;roles={};covered=set();rails={r.net:r for r in cfg.rails}
    grounds=set(cfg.ground_nets)

    def finding(rule,severity,message,ref='',pin='',net='',source='native_snapshot',evidence=None):
        targets=byref.get(ref,[])
        owner=None
        if len(targets)==1:
            owner=targets[0].get('pins',{}).get(pin,{}).get('primitive_id') or targets[0].get('primitive_id')
        findings.append({'id':f'F{len(findings)+1:04d}','rule':rule,'severity':severity,'message':message,
                         'document_id':graph['document'].get('id'),'ref':ref,'pin':pin,'net':net,
                         'primitive_id':owner,
                         'source':source,'evidence':evidence or {}})

    def pin_at(ref,number,source):
        candidates=byref.get(ref,[])
        if len(candidates)!=1:
            finding('TARGET_UNRESOLVED','unknown','Constraint target is missing or ambiguous',ref,number,source=source)
            return None,None
        c=candidates[0];pin=c['pins'].get(number)
        if not pin:finding('PIN_UNRESOLVED','unknown','Constraint pin was not read',ref,number,source=source)
        return c,pin

    def voltage(net):
        return 0 if net in grounds else rails[net].voltage if net in rails else None

    def passives(kind,net,other):
        found=[];unparsed=[]
        for c in graph['parts'].values():
            # Symbol role is a bounded heuristic, exposed as such in findings/limits.
            if not re.fullmatch(kind+r'\d+',c['ref']):continue
            if len(c['pins'])!=2 or {p['net'] for p in c['pins'].values()}!={net,other}:continue
            value=passive_value(c['value'],kind)
            if value is None:unparsed.append(c['ref'])
            else:found.append((c['ref'],value))
        return found,unparsed

    for ref,items in byref.items():
        if not ref or len(items)>1:finding('DUPLICATE_REFERENCE','error','Missing or duplicate page designator',ref)
    for c in graph['parts'].values():
        for n,pin in c['pins'].items():
            if pin.get('nc') is True and pin['net']:
                finding('NC_CONNECTED','error','No-connect pin belongs to a named network',c['ref'],n,pin['net'])
    for warning in graph['warnings']:finding('SNAPSHOT_INCOMPLETE','unknown',warning)

    pinrules=list(cfg.pins);biases=list(cfg.biases);decoupling=list(cfg.decoupling)
    for ref in dict.fromkeys(cfg.esp32_s3_refs):
        candidates=byref.get(ref,[])
        expected={'2':'VDD3P3','3':'VDD3P3','4':'CHIP_PU','20':'VDD3P3_RTC',
                  '46':'VDD3P3_CPU','55':'VDDA','56':'VDDA','57':'EP'}
        if len(candidates)!=1 or candidates[0]['manufacturer_part']!='ESP32-S3' or set(candidates[0]['pins'])!={str(i) for i in range(1,58)}:
            finding('PROFILE_IDENTITY','unknown','Profile requires exact ESP32-S3 bare-chip identity and 57-pin map',ref,source=ESP_SOURCE)
            continue
        chip=candidates[0]
        if any(chip['pins'][n]['name']!=name for n,name in expected.items()):
            finding('PROFILE_PINMAP','unknown','Profile pin names differ; no profile rules applied',ref,source=ESP_SOURCE)
            continue
        if any(r.ref==ref and r.pin in expected for r in cfg.pins):
            raise ValueError('Do not override profile pin rules; remove overlapping explicit pin constraints')
        for n in ['2','3','20','46','55','56']:
            pinrules.append(PinRule(ref=ref,pin=n,role='power_input',min_voltage=3,max_voltage=3.6,source=ESP_SOURCE))
        pinrules.extend([PinRule(ref=ref,pin='57',role='ground',source=ESP_SOURCE),
                         PinRule(ref=ref,pin='4',role='input',source=ESP_SOURCE)])
        rail=chip['pins']['20']['net']
        if rail:biases.append(BiasRule(ref=ref,pin='4',rail=rail,min_ohm=5000,max_ohm=20000,source=ESP_SOURCE))
        for n,cap in [('20',1e-7),('46',1e-7),('4',1e-6)]:
            decoupling.append(DecouplingRule(ref=ref,pin=n,min_farad=cap,source=ESP_SOURCE))

    for rule in pinrules:
        checks+=1;c,pin=pin_at(rule.ref,rule.pin,rule.source)
        if not pin:continue
        covered.add((c['id'],rule.pin));roles[(c['id'],rule.pin)]=rule.role;net=pin['net']
        if rule.required and (not net or pin.get('nc') is True):
            finding('REQUIRED_PIN','error','Required pin is unconnected or marked NC',rule.ref,rule.pin,net,rule.source)
            continue
        if not net:continue
        if rule.role=='ground' and net not in grounds:
            finding('GROUND_DOMAIN','error','Ground pin is not on a declared ground net',rule.ref,rule.pin,net,rule.source)
        if rule.role=='power_input' and net in grounds:
            finding('SUPPLY_GROUNDED','error','Supply input is connected to declared ground',rule.ref,rule.pin,net,rule.source)
        if rule.min_voltage is not None or rule.max_voltage is not None:
            value=voltage(net)
            if value is None:finding('VOLTAGE_UNKNOWN','unknown','Net voltage was not declared',rule.ref,rule.pin,net,rule.source)
            elif rule.min_voltage is not None and value<rule.min_voltage or rule.max_voltage is not None and value>rule.max_voltage:
                finding('VOLTAGE_RANGE','error','Declared rail voltage exceeds pin operating limits',rule.ref,rule.pin,net,rule.source,
                        {'voltage':value,'min':rule.min_voltage,'max':rule.max_voltage,'rail_source':rails[net].source if net in rails else 'declared_ground'})

    for net,nodes in graph['nets'].items():
        outputs=[n for n in nodes if roles.get((n['id'],n['pin']))=='output']
        if len(outputs)>1:
            finding('OUTPUT_CONTENTION','error','Multiple explicitly declared push-pull outputs share a net',net=net,
                    source='explicit_pin_roles',evidence={'drivers':outputs})
        inputs=[n for n in nodes if roles.get((n['id'],n['pin'])) in ('input','open_drain')]
        if not inputs:continue
        checks+=1
        biased=net in grounds or net in rails or any(passives('R',net,other)[0] for other in grounds|set(rails) if other!=net)
        drivers=any(roles.get((n['id'],n['pin'])) in ('output','power_output') for n in nodes)
        unclassified=any(roles.get((n['id'],n['pin']),'unknown')=='unknown' for n in nodes)
        external=graph['external_net_pin_counts'].get(net,0)>0
        if not biased and not drivers:
            finding('INPUT_DRIVE_UNKNOWN' if unclassified or external else 'INPUT_FLOATING',
                    'unknown' if unclassified or external else 'warning',
                    'No verified driver or direct resistive bias was found',net=net,source='declared_roles_and_snapshot',
                    evidence={'inputs':inputs,'unclassified_peer':unclassified,'external_peers':external})

    for rule in biases:
        checks+=1;c,pin=pin_at(rule.ref,rule.pin,rule.source)
        if not pin:continue
        if not pin['net']:
            finding('BIAS_MISSING','warning','Bias target pin has no connected network',rule.ref,rule.pin,source=rule.source)
            continue
        if rule.rail not in graph['nets'] or voltage(rule.rail) is None:
            finding('BIAS_RAIL_UNKNOWN','unknown','Bias rail is absent or its voltage is unspecified',rule.ref,rule.pin,rule.rail,rule.source)
        if pin['net']==rule.rail:
            finding('BIAS_BYPASSED','warning','Pin is directly tied to rail instead of through the specified bias resistor',rule.ref,rule.pin,pin['net'],rule.source)
            continue
        matches,unknown=passives('R',pin['net'],rule.rail)
        if not any(rule.min_ohm<=value<=rule.max_ohm for _,value in matches):
            finding('BIAS_UNKNOWN' if unknown else 'BIAS_MISSING','unknown' if unknown else 'warning',
                    'No direct bias resistor within the declared range',rule.ref,rule.pin,pin['net'],rule.source,
                    {'rail':rule.rail,'candidates':matches,'unparsed_values':unknown})

    for rule in decoupling:
        checks+=1;c,pin=pin_at(rule.ref,rule.pin,rule.source)
        if not pin:continue
        if not pin['net'] or pin['net'] in grounds:
            finding('CAPACITANCE_TARGET','warning','Capacitor target is unconnected or already on ground',rule.ref,rule.pin,pin['net'],rule.source)
            continue
        matches=[];unknown=[]
        for ground in grounds:
            a,b=passives('C',pin['net'],ground);matches+=a;unknown+=b
        if not any(value>=rule.min_farad*(1-1e-9) for _,value in matches):
            finding('CAPACITANCE_UNKNOWN' if unknown else 'CAPACITANCE_MISSING','unknown' if unknown else 'warning',
                    'No single direct ground capacitor meets the declared minimum',rule.ref,rule.pin,pin['net'],rule.source,
                    {'min_farad':rule.min_farad,'candidates':matches,'unparsed_values':unknown})

    for rail in cfg.rails:
        checks+=1
        if rail.net not in graph['nets']:
            finding('RAIL_NOT_FOUND','unknown','Declared rail was not found in the current page',net=rail.net,source=rail.source)
        if rail.available_ma is None or rail.required_peak_ma is None:
            finding('CURRENT_BUDGET_UNKNOWN','unknown','Supply capacity or peak demand is unspecified',net=rail.net,source=rail.source)
        elif rail.required_peak_ma>rail.available_ma:
            finding('CURRENT_BUDGET','error','Declared peak demand exceeds available current',net=rail.net,source=rail.source,
                    evidence={'available_ma':rail.available_ma,'required_peak_ma':rail.required_peak_ma})

    for rule in cfg.regulators:
        checks+=1;_,a=pin_at(rule.ref,rule.input_pin,rule.source);_,b=pin_at(rule.ref,rule.output_pin,rule.source)
        if not a or not b:continue
        if rule.load_ma>rule.max_current_ma:finding('LDO_CURRENT','error','LDO load exceeds declared rating',rule.ref,source=rule.source)
        vin=voltage(a['net']);vout=voltage(b['net'])
        if vin is None or vout is None:
            finding('LDO_VOLTAGE_UNKNOWN','unknown','LDO input/output voltages are unspecified',rule.ref,source=rule.source);continue
        if vin<=vout:
            finding('LDO_HEADROOM','error','LDO input must exceed output; dropout margin also requires datasheet review',rule.ref,source=rule.source);continue
        power=(vin-vout)*rule.load_ma/1000
        if None in (rule.theta_ja,rule.ambient_c,rule.max_junction_c):
            finding('LDO_THERMAL_UNKNOWN','unknown','Thermal resistance, ambient or junction limit is unspecified',rule.ref,source=rule.source,evidence={'estimated_dissipation_w':power})
        else:
            junction=rule.ambient_c+power*rule.theta_ja
            if junction>rule.max_junction_c:
                finding('LDO_THERMAL','error','Estimated junction temperature exceeds declared limit',rule.ref,source=rule.source,
                        evidence={'estimated_dissipation_w':power,'estimated_junction_c':junction,'limit_c':rule.max_junction_c})

    counts={k:sum(f['severity']==k for f in findings) for k in ['error','warning','unknown']}
    if not checks:finding('NO_RULES','unknown','No electrical constraints or supported device profile were selected');counts['unknown']+=1
    total=sum(len(c['pins']) for c in graph['parts'].values())
    return {'state':'needs_attention' if counts['error'] or counts['warning'] else 'incomplete' if counts['unknown'] else 'no_findings_in_checked_rules',
            'rule_set_version':1,'document':graph['document'],'fingerprint':graph['fingerprint'],'scope':'current_page',
            'counts':counts,'checks':checks,'findings':findings,'constraints':cfg.model_dump(),
            'coverage':{'parts':len(graph['parts']),'pins':total,'pins_with_explicit_rules':len(covered),
                        'pins_without_explicit_rules':total-len(covered),
                        'pins_with_native_nc_state':sum(type(p.get('nc')) is bool for c in graph['parts'].values() for p in c['pins'].values())},
            'limits':['Checks do not compare against assembly pin-net intent and do not certify the complete design.',
                      'Rail values are declared inputs, not measured or inferred from net names.',
                      'R/C recognition uses reference prefix, two terminals and explicit Value units; arbitrary symbols are not classified.',
                      'Capacitor checks cover direct topology/capacitance only, not placement, ESR, derating, timing or RF performance.',
                      'LDO thermal calculation is a first-order estimate excluding quiescent current and transient effects.',
                      'Unclassified signal roles, other pages, eFuses, boot timing and full datasheet compliance remain outside this rule set.']}
