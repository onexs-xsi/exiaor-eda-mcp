"""Circuit expression policy is explicit and cannot be hidden by electrical pass."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from exiaor_eda_mcp.circuit_workflows import CircuitWorkflows, validate_spec, _verify_finalized_wire_source
from exiaor_eda_mcp.document_source import parse_source, content_fingerprint


def spec(policy="omitted"):
    result={"parts":[{"ref":"U1","uuid":"device","libraryUuid":"library","supplierId":"C1",
                       "x":0,"y":0,"pins":{"1":"N"}}]}
    if policy!="omitted":result["network_expression"]=policy
    return result


def source(records):
    return "|\n".join(json.dumps({"type":r["type"],"id":r.get("id")})+"||"+
                       json.dumps(r["properties"]) for r in records)+"|\n"


class CircuitHost(CircuitWorkflows):
    def __init__(self, policy="omitted", visible_before=False, leak=False):
        self.records=[{"type":"DOCHEAD","properties":{"uuid":"sheet","docType":"SCH_PAGE"}}]
        self.document={"id":"sheet","project_id":"project"}
        self.calls=[];self.leak=leak;self.created=False;self.saved={};self.serial=0
        self.components=[];self.native_override=None;self.return_type=None;self.actual_type=None;self.actual_net=None;self.native_reads=0
        if visible_before:
            self.records.extend([
                {"type":"WIRE","id":"existing","properties":{}},
                {"type":"ATTR","id":"existing-net","properties":{"key":"NET","value":"OLD",
                  "parentId":"existing","valueVisible":True,"keyVisible":False}}])
        initial=self.snapshot()
        self.assembly={"document":self.document,"fingerprint":initial["fingerprint"],"parts":{},
                       "spec":{"parts":[]} if policy=="omitted" else {"parts":[],"network_expression":policy}}
        self.store=SimpleNamespace(get=lambda key:deepcopy(self.assembly),save=self.save)
        self.check_target=AsyncMock()
        self.backup=AsyncMock(return_value={"backup_id":"backup"})
        self.preflight_spec=AsyncMock(return_value={"verified":True})
        self.schematic_component_fonts=AsyncMock()
        self.api_reads=AsyncMock(return_value=[])
        self.service=SimpleNamespace(jobs=SimpleNamespace(checkpoint=lambda *a,**k:None))
        self.netlist=AsyncMock(return_value={"components":{}})

    def save(self, kind, value):
        self.serial+=1;key=f"artifact-{self.serial}"
        self.saved[key]={"kind":kind,"value":deepcopy(value)}
        return key

    def snapshot(self):
        records=deepcopy(self.records)
        if self.leak and self.created:
            next(r["properties"] for r in records if r.get("id")=="net")["valueVisible"]=True
        result=parse_source(source(records),self.document,"sch")
        result["fingerprint"]=content_fingerprint(result)
        return result

    async def capture(self, params):return self.snapshot()

    async def api(self, params, path, args=None):
        self.calls.append((path,deepcopy(args)))
        if path=="sch_PrimitiveWire.create":
            points,net=args;self.created=True
            self.records.extend([
                {"type":"WIRE","id":"wire","properties":{}},
                {"type":"LINE","id":"line","properties":{"lineGroup":"wire","startX":points[0],
                  "startY":-points[1],"endX":points[-2],"endY":-points[-1]}},
                {"type":"ATTR","id":"net","properties":{"parentId":"wire","key":"NET","value":net,
                  "keyVisible":False,"valueVisible":True,"fontSize":10}}])
            return {"PrimitiveId":"wire","Net":net}
        if path=="sch_PrimitiveAttribute.getAll":
            return [{"PrimitiveId":"net","Key":"Name","Value":"N"}]
        if path=="sch_PrimitiveAttribute.modify":
            props=next(r["properties"] for r in self.records if r.get("id")==args[0])
            for key,value in args[1].items():
                if key=="y":value=-value
                if key=="fontSize":value=value
                props[{"alignMode":"align"}.get(key,key)]=value
            return {"PrimitiveId":args[0]}
        if path=="sch_PrimitiveAttribute.get":
            props=next(r["properties"] for r in self.records if r.get("id")==args[0])
            return {"PrimitiveId":args[0],"KeyVisible":props["keyVisible"],"ValueVisible":props["valueVisible"],
                    "FontSize":props["fontSize"],"Rotation":props.get("rotation",0),"AlignMode":props.get("align",5),
                    "X":props.get("x"),"Y":-props["y"] if "y" in props else None,"Bold":props.get("fontWeight",False)}
        if path in ("sch_PrimitiveComponent.createNetPort","sch_PrimitiveComponent.createNetFlag"):
            component_type="netport" if path.endswith("createNetPort") else "netflag"
            self.components.append({"PrimitiveId":"marker","Net":self.actual_net or args[1],"ComponentType":self.actual_type or component_type})
            self.records.append({"type":"COMPONENT","id":"marker","properties":{"x":args[2],"y":-args[3]}})
            return {"PrimitiveId":"marker","Net":args[1],"ComponentType":self.return_type or component_type}
        if path=="sch_PrimitiveComponent.getAll":
            self.native_reads+=1
            return deepcopy(self.components if self.native_override is None else self.native_override)
        if path=="sch_PrimitiveWire.getAll":return [{"PrimitiveId":"wire","Net":"N"}]
        if path=="sch_Drc.check":return []
        raise AssertionError(path)


def wire_request(**extra):
    return {"assembly_id":"assembly","wires":[{"net":"N","points":[[0,0],[30,0]]}],**extra}


def test_deduplication_keeps_primary_net_and_verifies_each_sibling():
    host=CircuitHost()
    host.records.extend([
        {'type':'WIRE','id':'wire','properties':{'zIndex':1}},
        {'type':'ATTR','id':'first','properties':{'key':'NET','parentId':'wire','value':'N','valueVisible':False,'keyVisible':False}},
        {'type':'ATTR','id':'last','properties':{'key':'NET','parentId':'wire','value':'N','valueVisible':False,'keyVisible':False}},
    ])
    before=host.snapshot()
    next(r['properties'] for r in host.records if r.get('id')=='last')['value']=''
    after=host.snapshot()
    assert next(r for r in before['records'] if r.get('id')=='wire')['attributes']['NET']=='N'
    assert next(r for r in after['records'] if r.get('id')=='wire')['attributes']['NET']=='N'
    assert {r['id']:r['properties']['value'] for r in after['records'] if r['type']=='ATTR'}=={'first':'N','last':''}
    wanted={'last':{'value':'','style':{'valueVisible':False,'keyVisible':False}}}
    _verify_finalized_wire_source(before,after,wanted)
    # The derived NET is identical even if the requested duplicate was never cleared.
    with pytest.raises(ValueError,match='Wire NET last value differs'):
        _verify_finalized_wire_source(before,before,wanted)
    next(r['properties'] for r in host.records if r.get('id')=='first')['value']='WRONG'
    with pytest.raises(ValueError,match='unrequested source field'):
        _verify_finalized_wire_source(before,host.snapshot(),wanted)


def test_spec_defaults_to_ports_only_and_preserves_explicit_opt_in():
    assert validate_spec(spec())["network_expression"]=="ports_only"
    assert validate_spec(spec("explicit_labels"))["network_expression"]=="explicit_labels"


@pytest.mark.parametrize("policy",[None,False,"flags","PORTS_ONLY",{},[]])
def test_spec_rejects_unknown_network_expression(policy):
    with pytest.raises(ValueError):validate_spec(spec(policy))


@pytest.mark.asyncio
async def test_plan_records_normalized_expression_in_artifact_and_receipt():
    host=CircuitHost()
    result=await host.circuit_plan({"spec":spec()})
    assert result["network_expression"]=="ports_only"
    assert host.saved[result["plan_id"]]["value"]["spec"]["network_expression"]=="ports_only"


@pytest.mark.asyncio
@pytest.mark.parametrize("decoration",["label","empty_label","flag"])
async def test_ports_only_rejects_explicit_labels_and_flags_before_backup_or_writes(decoration):
    host=CircuitHost();request=wire_request()
    if decoration in ("label","empty_label"):
        request["wires"][0]["label"]={"x":15,"y":5} if decoration=="label" else {}
    else:request["flags"]=[{"net":"GND","x":50,"y":50,"style":"flag"}]
    with pytest.raises(ValueError,match="ports_only"):
        await host.circuit_wiring(request)
    host.backup.assert_not_awaited()
    assert host.calls==[]


@pytest.mark.asyncio
@pytest.mark.parametrize("net,direction",[("GND","BI"),("3V3","IN"),("N","OUT")])
async def test_default_marker_creation_is_real_port_with_validated_direction(net,direction):
    host=CircuitHost();flag={"net":net,"x":50,"y":50}
    if net=="N":flag["direction"]=direction
    result=await host.circuit_wiring(wire_request(flags=[flag]))
    assert result["state"]=="wired_needs_verification",result
    assert result["network_expression"]=="ports_only"
    created=[row for row in host.calls if row[0].startswith("sch_PrimitiveComponent.createNet")]
    assert created==[("sch_PrimitiveComponent.createNetPort",[direction,net,50,50,0])]
    assert host.saved[result["assembly_id"]]["value"]["network_expression"]=="ports_only"


@pytest.mark.asyncio
@pytest.mark.parametrize("direction",[None,"input","in",False,"",[]])
async def test_bad_port_direction_refused_before_backup(direction):
    host=CircuitHost()
    with pytest.raises(ValueError,match="direction"):
        await host.circuit_wiring(wire_request(flags=[{"net":"N","x":50,"y":50,"direction":direction}]))
    host.backup.assert_not_awaited();assert host.calls==[]


@pytest.mark.asyncio
async def test_explicit_policy_allows_requested_flag_and_wire_label_only():
    host=CircuitHost("explicit_labels")
    request=wire_request(flags=[{"net":"GND","x":50,"y":50,"style":"flag"}])
    request["wires"][0]["label"]={"x":15,"y":5}
    result=await host.circuit_wiring(request)
    assert result["state"]=="wired_needs_verification",result
    assert result["network_expression"]=="explicit_labels"
    assert any(path=="sch_PrimitiveComponent.createNetFlag" for path,args in host.calls)
    assert next(r["properties"] for r in host.records if r.get("id")=="net")["valueVisible"] is True


@pytest.mark.asyncio
async def test_explicit_policy_still_defaults_unstyled_markers_to_ports():
    host=CircuitHost("explicit_labels")
    result=await host.circuit_wiring(wire_request(flags=[{"net":"GND","x":50,"y":50}]))
    assert result["state"]=="wired_needs_verification",result
    assert any(path=="sch_PrimitiveComponent.createNetPort" for path,args in host.calls)
    assert not any(path=="sch_PrimitiveComponent.createNetFlag" for path,args in host.calls)


@pytest.mark.asyncio
async def test_visible_before_source_returns_partial_evidence_without_backup_or_mutation():
    host=CircuitHost(visible_before=True)
    result=await host.circuit_wiring(wire_request())
    assert result["state"]=="partial",result
    assert result["network_expression"]["passed"] is False
    host.backup.assert_not_awaited();assert all(path=="sch_PrimitiveComponent.getAll" for path,args in host.calls)
    evidence=host.saved[result["artifact_id"]]["value"]
    assert evidence["source_snapshot"]["source"]==host.snapshot()["source"]
    assert evidence["network_expression"]["violations"][0]["value"]=="OLD"


@pytest.mark.asyncio
async def test_final_visible_net_returns_partial_and_retains_network_value_and_source_evidence():
    host=CircuitHost(leak=True)
    result=await host.circuit_wiring(wire_request())
    assert result["state"]=="partial",result
    assert result["network_expression"]["passed"] is False
    evidence=host.saved[result["artifact_id"]]["value"]
    assert evidence["source_snapshot"]["source"]==host.snapshot()["source"]
    assert next(r["properties"] for r in host.records if r.get("id")=="net")["value"]=="N"
    assert not any(path.startswith("sch_PrimitiveComponent.createNet") for path,args in host.calls)


@pytest.mark.asyncio
async def test_native_marker_merge_reexposing_a_scoped_name_is_repaired_after_the_batch():
    class MergeHost(CircuitHost):
        async def api(self,params,path,args=None):
            value=await super().api(params,path,args)
            if path=='sch_PrimitiveComponent.createNetPort':
                next(r['properties'] for r in self.records if r.get('id')=='net')['valueVisible']=True
            return value
    host=MergeHost()
    host.api_reads=AsyncMock(return_value=[[{'X':50,'Y':50}]])
    result=await host.circuit_wiring(wire_request(flags=[{'net':'N','x':50,'y':50}]))
    assert result['state']=='wired_needs_verification',result
    saved=host.saved[result['assembly_id']]['value']
    assert saved['merged_wire_display_repair']['source_verified'] is True
    props=next(r['properties'] for r in host.records if r.get('id')=='net')
    assert props['value']=='N' and props['valueVisible'] is False
    assert sum(path=='sch_PrimitiveWire.create' for path,args in host.calls)==1
    assert sum(path=='sch_PrimitiveComponent.createNetPort' for path,args in host.calls)==1


@pytest.mark.asyncio
async def test_display_repair_refuses_unrelated_wire_names_and_actual_flags():
    host=CircuitHost(visible_before=True)
    snapshot=host.snapshot()
    audit=await host.circuit_network_expression_audit({},snapshot,'ports_only')
    with pytest.raises(ValueError,match='No native wire'):
        await host.circuit_repair_merged_wire_displays({},
            {'routes':[{'net':'N','points':[[50,0],[80,0]]}]},snapshot,audit)
    flags={**audit,'violations':[{'code':'native_netflag_forbidden','primitive_id':'flag'}]}
    snapshot2,audit2,repair=await host.circuit_repair_merged_wire_displays({}, {},snapshot,flags)
    assert repair is None and audit2['passed'] is False and snapshot2==snapshot
    host.backup.assert_not_awaited()
    assert not any(path.endswith('.modify') for path,args in host.calls)


@pytest.mark.asyncio
async def test_finalize_records_policy_and_refuses_visible_before_source_without_writes():
    host=CircuitHost(visible_before=True)
    result=await host.circuit_finalize({"assembly_id":"assembly"})
    assert result["state"]=="partial",result
    assert result["network_expression"]["passed"] is False
    host.backup.assert_not_awaited();assert all(path=="sch_PrimitiveComponent.getAll" for path,args in host.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("visible",[False,True])
async def test_electrical_pass_cannot_cover_expression_failure_or_claim_persistence(visible):
    host=CircuitHost(visible_before=visible)
    result=await host.circuit_verify({"assembly_id":"assembly"})
    assert result["electrical_state"]=="electrical_pass"
    assert result["network_expression"]["passed"] is (not visible)
    assert result["state"]==("network_expression_failed" if visible else "electrical_pass")
    assert result["persistence_verified"] is False
    assert result.get("requires_attention") is visible


@pytest.mark.asyncio
async def test_expression_check_keeps_pin_short_failures_separate():
    host=CircuitHost(visible_before=True)
    host.assembly["parts"]={"U1":{"runtime":{"UniqueId":"uid"},"intent":{"1":"N"}}}
    host.netlist=AsyncMock(return_value={"components":{"uid":{"props":{"Designator":"U1"},
                         "pinInfoMap":{"1":{"net":"SHORT"}}}}})
    result=await host.circuit_verify({"assembly_id":"assembly"})
    assert result["state"]==result["electrical_state"]=="electrical_failed"
    assert result["errors"][0]["expected"]=="N"
    assert result["network_expression"]["passed"] is False


@pytest.mark.asyncio
async def test_successful_finalization_preserves_normalized_policy_and_no_persistence_claim():
    host=CircuitHost()
    wired=await host.circuit_wiring(wire_request())
    host.assembly=host.saved[wired["assembly_id"]]["value"]
    result=await host.circuit_finalize({"assembly_id":wired["assembly_id"]})
    assert result["state"]=="finalized_needs_verification",result
    assert result["network_expression"]=="ports_only"
    assert result["network_expression_audit"]["passed"] is True
    assert result["persistence_verified"] is False


@pytest.mark.asyncio
async def test_plan_policy_failure_keeps_source_evidence_and_skips_pin_preflight():
    host=CircuitHost(visible_before=True)
    result=await host.circuit_plan({"spec":spec()})
    assert result["state"]=="partial",result
    host.preflight_spec.assert_not_awaited()
    assert host.saved[result["artifact_id"]]["value"]["source_snapshot"]["source"]==host.snapshot()["source"]


def add_existing_component(host, component_type="netflag", identity="existing-marker"):
    host.components.append({"PrimitiveId":identity,"ComponentType":component_type,"Net":"OLD"})
    host.records.append({"type":"COMPONENT","id":identity,"properties":{"x":0,"y":0}})
    host.assembly["fingerprint"]=host.snapshot()["fingerprint"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase",["plan","wiring","finalize","verify"])
async def test_ports_only_audits_actual_netflag_even_with_no_visible_wire_net(phase):
    host=CircuitHost();add_existing_component(host)
    if phase=="plan":result=await host.circuit_plan({"spec":spec()})
    elif phase=="wiring":result=await host.circuit_wiring(wire_request())
    elif phase=="finalize":result=await host.circuit_finalize({"assembly_id":"assembly"})
    else:result=await host.circuit_verify({"assembly_id":"assembly"})
    assert result["state"] in ("partial","network_expression_failed"),result
    assert result["network_expression"]["passed"] is False
    assert host.native_reads>0
    if phase!="verify":host.backup.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicit_labels_accepts_actual_netflag_with_exact_source_coverage():
    host=CircuitHost("explicit_labels");add_existing_component(host)
    result=await host.circuit_verify({"assembly_id":"assembly"})
    assert result["state"]=="electrical_pass",result
    assert result["network_expression"]["passed"] is True
    assert host.native_reads>=2


@pytest.mark.asyncio
@pytest.mark.parametrize("defect",["missing_native","extra_native","duplicate_native","unknown_id","unknown_type","unreadable"])
async def test_actual_component_identity_and_complete_source_coverage_fail_closed(defect):
    host=CircuitHost();add_existing_component(host,"netport")
    item=deepcopy(host.components[0])
    overrides={"missing_native":[],"extra_native":[item,{**item,"PrimitiveId":"extra"}],
               "duplicate_native":[item,item],"unknown_id":[{**item,"PrimitiveId":None}],
               "unknown_type":[{**item,"ComponentType":"unknown"}],"unreadable":{}}
    host.native_override=overrides[defect]
    result=await host.circuit_verify({"assembly_id":"assembly"})
    assert result["state"]=="network_expression_failed",result
    assert result["network_expression"]["passed"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("policy,style,returned",[("ports_only","port","netflag"),
    ("explicit_labels","port","netflag"),("explicit_labels","flag","netport")])
async def test_create_response_must_have_requested_actual_component_type(policy,style,returned):
    host=CircuitHost(policy);host.return_type=returned
    result=await host.circuit_wiring(wire_request(flags=[{"net":"GND","x":50,"y":50,"style":style}]))
    assert result["state"]=="partial",result


@pytest.mark.asyncio
@pytest.mark.parametrize("policy",["ports_only","explicit_labels"])
async def test_create_port_claim_cannot_replace_independent_actual_type_readback(policy):
    host=CircuitHost(policy);host.actual_type="netflag"
    result=await host.circuit_wiring(wire_request(flags=[{"net":"GND","x":50,"y":50}]))
    assert result["state"]=="partial",result
    assert host.native_reads>=2


@pytest.mark.asyncio
async def test_partial_artifact_keeps_assembly_at_top_level_and_receipt_compact():
    host=CircuitHost(visible_before=True)
    result=await host.circuit_wiring(wire_request())
    evidence=host.saved[result["artifact_id"]]["value"]
    assert evidence["parts"]=={}
    assert evidence["document"]==host.document
    assert evidence["spec"]["network_expression"]=="ports_only"
    assert "assembly" not in evidence
    assert "parts" not in result and "routes" not in result and "spec" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("policy",["ports_only","explicit_labels"])
async def test_marker_creation_name_is_independently_verified(policy):
    host=CircuitHost(policy);host.actual_net="WRONG"
    result=await host.circuit_wiring(wire_request(flags=[{"net":"GND","x":50,"y":50}]))
    assert result["state"]=="partial",result
    assert host.native_reads>=2


@pytest.mark.asyncio
@pytest.mark.parametrize("defect",["missing","duplicate","wrong_uuid","wrong_type"])
async def test_component_type_audit_requires_complete_source_for_exact_page(defect):
    host=CircuitHost()
    if defect=="missing":host.records=[]
    elif defect=="duplicate":host.records.append(deepcopy(host.records[0]))
    elif defect=="wrong_uuid":host.records[0]["properties"]["uuid"]="other"
    else:host.records[0]["properties"]["docType"]="PCB"
    result=await host.circuit_verify({"assembly_id":"assembly"})
    assert result["state"]=="network_expression_failed",result
    assert result["network_expression"]["passed"] is False
