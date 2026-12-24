"""Read-only JLCEDA Pro PCB adapter. Current-host geometry stays at this boundary."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import atan2, degrees, dist, isclose, pi
import re

from ...document_source import content_fingerprint, parse_source
from ..geometry import geometry_bounds, merge_bounds, point_bounds, rectangle, rotate
from ..ir import BoardSnapshot, CopperPour, CoverageWarning, Feature, Geometry, Layer, Network, Oval, SourceBinding, StackEntry
from .jlceda_geometry import (
    POURED_UNIT_MM, drill, export_path, line_path, native_bounds, native_paths,
    number, pad_land, point, positive, transform_contour, width,
)

_META = {
    "DOCHEAD", "CANVAS", "LAYER", "LAYER_PHYS", "ACTIVE_LAYER", "NET", "RULE", "RULE_TEMPLATE",
    "RULE_SELECTOR", "PRIMITIVE", "SILK_OPTS", "D3_ATTRIBUTE", "PREFERENCE", "PANELIZE", "PAD_NET",
    "GROUP", "PARTITION", "NETCLASS", "NET_CLASS", "VARIANT",
}
_ROLES = {
    3: ("silk-top", "顶层丝印", "silk"), 4: ("silk-bottom", "底层丝印", "silk"),
    5: ("mask-top", "顶层阻焊", "mask"), 6: ("mask-bottom", "底层阻焊", "mask"),
    7: ("paste-top", "顶层锡膏", "paste"), 8: ("paste-bottom", "底层锡膏", "paste"),
    9: ("assembly-top", "顶层装配", "assembly"), 10: ("assembly-bottom", "底层装配", "assembly"),
    11: ("outline", "板框与槽", "outline"), 12: ("through", "跨层焊盘与孔", "through"),
    13: ("document", "文档", "document"), 14: ("mechanical", "机械", "mechanical"),
    47: ("drill", "钻孔", "drill"), 48: ("body", "器件外形", "body"),
}
_CATEGORIES = ("outline", "components", "pads", "tracks", "vias", "copper", "keepouts", "holes", "rules", "connectivity")
_FORBIDS = {1: "routing-and-fill", 2: "component", 3: "via", 4: "pour-and-plane",
            5: "track", 6: "fill", 7: "pour", 8: "plane"}
_REGION_RULES = {key: _FORBIDS[key] for key in (2, 5, 6, 7, 8)}
_SOURCE_REGION_RULES = {"COMPONENT": "component", "VIA": "via", "TRACK": "track", "FILL": "fill",
                        "COPPER": "pour", "PLANE": "plane"}
_ALL_REGION_RULES = {**_FORBIDS, **_SOURCE_REGION_RULES}
_EXPORT_CIRCLE_TOLERANCE_MM = 0.003
_MECHANICAL = re.compile(r"npth|mounting[ _-]*hole|mechanical[ _-]*hole|安装孔|定位孔", re.I)
_EDGE_CUT = re.compile(r"edge[ _-]*cut", re.I)


def _rows(value):
    return value if isinstance(value, list) else []


def _compound_id(row, at):
    try:
        key = json.loads(row["id"])
        return key[at] if isinstance(key, list) else None
    except (KeyError, TypeError, ValueError, IndexError):
        return None


def _name(value):
    return value if isinstance(value, str) else ""


def copper_pours(features, source_ids, definitions=None):
    """Pair physical copper with the source definition, also for saved older mirrors."""
    boundaries = {source_ids[f.id]: f for f in features if f.kind == "pour" and f.id in source_ids}
    if not boundaries:
        return ()
    fills = defaultdict(list)
    for feature in features:
        if feature.kind != "poured":
            continue
        try:
            record = json.loads(source_ids.get(feature.id, "null"))
        except (TypeError, ValueError):
            continue
        if not isinstance(record, list) or len(record) != 2 or record[0] != "POURED" or not isinstance(record[1], str):
            continue
        boundary = boundaries.get(record[1])
        if boundary and feature.net == boundary.net and feature.layers == boundary.layers:
            fills[boundary.id].append(feature.id)
    result = []
    for source_id, boundary in boundaries.items():
        props = (definitions or {}).get(source_id, {})
        style = props.get("pourType")
        priority, keep = props.get("order"), props.get("keepIsland")
        result.append(CopperPour(boundary.id, tuple(fills[boundary.id]),
                                 _name(style.get("pourType")) if isinstance(style, dict) else _name(style),
                                 priority if type(priority) is int else None,
                                 keep if type(keep) is bool else None))
    return tuple(result)


def plated_spans(features, source_ids):
    """Translate split native land IDs into canonical through-hole groups."""
    groups = defaultdict(list)
    for feature in features:
        if feature.plated is True and feature.hole and feature.id in source_ids:
            groups[source_ids[feature.id]].append(feature.id)
    return {member: min(members) for members in groups.values() if len(members) > 1 for member in members}


def _same_bounds(first, second, tolerance=0.005):
    return first is not None and second is not None and all(
        isclose(a, b, abs_tol=tolerance, rel_tol=0) for a, b in zip(first, second, strict=True)
    )


def _export_circle_radius(polygon, center):
    if len(polygon.segments) < 7 or any(len(segment) != 2 for segment in polygon.segments):
        return None
    vertices = (polygon.start, *polygon.segments)
    radii = [dist(center, xy) for xy in vertices]
    if min(radii) <= 0.1 or max(radii) - min(radii) >= _EXPORT_CIRCLE_TOLERANCE_MM:
        return None
    angles = sorted(atan2(y-center[1], x-center[0]) for x, y in vertices)
    if max(b-a for a, b in zip(angles, (*angles[1:], angles[0]+2*pi))) >= pi/2:
        return None
    return sum(radii) / len(radii)


class JlcedaProAdapter:
    def decode(self, capture: dict) -> BoardSnapshot:
        source = capture.get("source")
        target = capture.get("target") or {}
        identity = capture.get("identity") or {}
        if not isinstance(source, str) or not source or not all(
            isinstance(target.get(k), str) and target[k] for k in ("project_id", "document_id", "tab_id")
        ):
            raise ValueError("A complete PCB source and explicit project, document and tab are required")
        required = {"uuid": target["document_id"], "parentProjectUuid": target["project_id"],
                    "tabId": target["tab_id"], "documentType": 3}
        if identity != required or capture.get("identity_after") != required:
            raise ValueError("The captured project/document/tab identity changed")
        parsed = parse_source(source, identity, "pcb")
        heads = parsed.get("dochead", [])
        if len(heads) != 1 or heads[0]["properties"].get("uuid") != target["document_id"] or heads[0]["properties"].get("docType") != "PCB":
            raise ValueError("The source header does not match the captured PCB")
        fingerprint = content_fingerprint(parsed)
        raw_hash = sha256(source.encode("utf-8")).hexdigest()
        if (capture.get("stable") is not True or fingerprint != capture.get("source_fingerprint")
                or fingerprint != capture.get("after_fingerprint") or raw_hash != capture.get("raw_before_sha256")):
            raise ValueError("The capture failed its source fingerprint verification")
        return _Board(capture, parsed, fingerprint, raw_hash).build()


class _Board:
    def __init__(self, capture, parsed, fingerprint, raw_hash):
        self.capture, self.parsed = capture, parsed
        self.native = capture.get("native") or {}
        self.export = (capture.get("rules_export") or {}).get("data") or {}
        self.geometry = capture.get("component_geometry") or {}
        self.primitive_bounds = capture.get("primitive_bounds") or {}
        self.target = capture["target"]
        self.fingerprint, self.raw_hash = fingerprint, raw_hash
        self.features = []
        self.warnings = []
        self.audit = {category: Counter() for category in _CATEGORIES}
        self.object_ids = {}
        self.layers = {}
        self.component_ids = {}
        self.export_regions = []
        self.export_region_owners = {}
        self.native_regions = []
        self.pad_nets = defaultdict(list)
        self.native_components = {r["PrimitiveId"]: r for r in _rows(self.native.get("components"))
                                  if isinstance(r, dict) and isinstance(r.get("PrimitiveId"), str)}
        self.pours = {r["id"]: r["properties"] for r in parsed.get("pour", [])}
        self.expected_pads = {
            parent + pad: (parent, str(number), row["properties"].get("padNet"))
            for row in parsed.get("pad_net", [])
            for parent, number, pad in [(_compound_id(row, 1), _compound_id(row, 2), _compound_id(row, 3))]
            if isinstance(parent, str) and isinstance(pad, str)
        }

    def warning(self, category, code, message, source="", feature_id=None):
        self.warnings.append(CoverageWarning(category, code, message, source, feature_id))

    def identifier(self, key):
        return sha256(f'{self.target["document_id"]}:{key}'.encode()).hexdigest()[:24]

    def add(self, category, role, key, layers, geometry, *, source=None, outcome="decoded", **attrs):
        feature_id = self.identifier(key)
        if feature_id in self.object_ids:
            self.audit[category]["missing"] += 1
            self.warning(category, "duplicate_id", "源图元标识重复", source or key)
            return None
        self.object_ids[feature_id] = source or key
        self.audit[category][outcome] += 1
        feature = Feature(feature_id, role, tuple(layers), tuple(geometry), **attrs)
        self.features.append(feature)
        return feature

    def protect(self, category, key, reason, layers, bounds=None):
        layers = layers or self.copper
        if bounds:
            feature = self.add(category, "protected", f"protected:{key}", layers, (Geometry((rectangle(bounds),), filled=True),),
                               source=key, outcome="protected", label=reason)
        else:
            self.audit[category]["missing"] += 1
            feature = None
        self.warning(category, "protected_geometry" if feature else "missing_geometry", reason, key, feature.id if feature else None)

    def build_layers(self):
        content = {r["properties"]["layerId"]: r["properties"] for r in self.parsed.get("layer", [])
                   if isinstance(r.get("properties"), dict) and type(r["properties"].get("layerId")) is int}
        api_rows = {r["id"]: r for r in _rows(self.native.get("layers"))
                    if isinstance(r, dict) and type(r.get("id")) is int}
        physical = {i: r["properties"] for r in self.parsed.get("layer_phys", [])
                    if type(i := _compound_id(r, 1)) is int}
        used = {key for key, row in content.items() if row.get("use") is True}
        route = self.export.get("layers", {})
        enabled = set(route.get("route", [])) if isinstance(route, dict) else set()
        if not used:
            used = {i for i, row in api_rows.items() if row.get("layerStatus") in (1, 2)}
        in_layers = set(range(15, 45)) & (used | set(physical) | enabled)
        ids = [1, *sorted(in_layers, key=lambda i: (physical.get(i, {}).get("zIndex", i * 100), i)), 2]
        if 2 not in used and 2 not in enabled and self.native.get("copper_layers") == 1:
            ids.pop()
        for index, native_id in enumerate(ids):
            label = "顶层铜" if native_id == 1 else "底层铜" if native_id == 2 else f"内层 {index}"
            self.layers[native_id] = Layer(f"copper:{index}", label, "copper", True, index)
        count = self.native.get("copper_layers")
        if type(count) is int and count != len(ids):
            self.warning("outline", "stackup_count", f"层叠图元给出 {len(ids)} 层，宿主铜层数为 {count}")
        self.copper = tuple(self.layers[i].id for i in ids)
        self.copper_ids = tuple(ids)
        for index, native_id in enumerate(sorted(used | set(physical) | set(_ROLES))):
            if native_id in self.layers:
                continue
            props = content.get(native_id, {})
            name = props.get("layerName") or api_rows.get(native_id, {}).get("name") or f"图层 {native_id}"
            role = "dielectric" if props.get("layerType") == "SUBSTRATE" else "auxiliary"
            layer, name, role = _ROLES.get(native_id, (f"aux:{index}", name, role))
            self.layers[native_id] = Layer(layer, name, role, props.get("show") is True)
        self.layers["fly"] = Layer("fly", "飞线", "fly", False)
        self.layers["protection"] = Layer("protection", "保护区", "protection", True)
        stackup = []
        for i, props in sorted(physical.items(), key=lambda entry: entry[1].get("zIndex", 0)):
            try:
                thickness = width(props["thickness"])
            except (ValueError, KeyError):
                self.warning("outline", "layer_thickness", "层叠厚度未取得", str(i))
                continue
            stackup.append(StackEntry(self.layers[i].id, _name(props.get("material")), thickness))
        return tuple(stackup)

    def on_layer(self, native_id):
        if native_id == 12:
            return self.copper
        layer = self.layers.get(native_id)
        if layer is None:
            raise ValueError("图元所在图层未确认")
        return (layer.id,)

    def span(self, first, last):
        if first not in self.copper_ids or last not in self.copper_ids:
            raise ValueError("孔的起止铜层未确认")
        lo, hi = sorted((self.copper_ids.index(first), self.copper_ids.index(last)))
        return self.copper_ids[lo:hi + 1]

    def read_component(self, row):
        key, p = row["id"], row["properties"]
        native = self.native_components.get(key, {})
        attrs = row.get("attributes") or {}
        ref = _name(native.get("Designator") or attrs.get("Designator"))
        center = point(p["x"], p["y"])
        rotation = number(p.get("angle", 0))
        layers = self.on_layer(p["layerId"])
        bbox = native_bounds(self.geometry.get(key, {}).get("bbox"))
        part = self.add("components", "component", key, layers, (Geometry((rectangle(bbox),)),) if bbox else (),
                        ref=ref, anchor_mm=center, rotation_deg=rotation, locked=bool(p.get("locked")),
                        device_ref=_name(attrs.get("Device")), footprint_ref=_name(attrs.get("Footprint")),
                        component_uid=_name(native.get("UniqueId") or (p.get("attrs") or {}).get("Unique ID")),
                        device_library_ref=_name((native.get("Component") or {}).get("libraryUuid")),
                        footprint_library_ref=_name((native.get("Footprint") or {}).get("libraryUuid")),
                        label=_name(native.get("ManufacturerId") if native.get("Name") == "={Manufacturer Part}"
                                    and native.get("ManufacturerId") else native.get("Name")),
                        provenance="native component envelope" if bbox else "native source")
        if not part:
            return
        self.component_ids[key] = part
        if bbox is None:
            self.warning("components", "component_envelope", "未取得器件外框", key, part.id)
        marker = " ".join(map(_name, (native.get("Name"), (native.get("Footprint") or {}).get("name"), part.label)))
        child = self.geometry.get(key, {}).get("pads")
        if not child and not native.get("Pads") and _MECHANICAL.search(marker):
            self.read_mechanical(key, part, bbox, slot_region=bool(_EDGE_CUT.search(marker)))
        elif not isinstance(child, list):
            self.warning("pads", "child_pad_inventory", "器件焊盘子项未被原生接口确认", key, part.id)

    def read_mechanical(self, key, part, bbox, *, slot_region):
        # The official router export carries both inner drill and outer clearance
        # contours for these fixtures, even when both pad APIs omit the hole.
        board_component = (self.export.get("components") or {}).get(part.ref, {})
        location = board_component.get("location")
        radii = []
        if isinstance(location, list) and len(location) == 2 and dist(location, part.anchor_mm) < 0.003:
            for region_id, layers, polygon in self.export_regions:
                if (radius := _export_circle_radius(polygon, location)) is not None:
                    radii.append((radius, region_id, layers))
        radii.sort()
        if len(radii) >= 2 and radii[-1][0] - radii[0][0] > 0.05:
            diameter = 2 * radii[0][0]
            slot_region = slot_region and len(radii) == 2 and all(set(layers) == set(self.copper)
                                                                 for _, _, layers in radii)
            if slot_region:
                self.export_region_owners.update((region_id, part.id) for _, region_id, _ in radii)
            oval = Geometry(oval=Oval(part.anchor_mm, diameter, diameter), filled=True)
            self.add("holes", "npth", f"{key}:hole", self.copper, (oval,), source=key,
                     owner_id=part.id, ref=part.ref, anchor_mm=part.anchor_mm, plated=False, slot_region=slot_region,
                     provenance="official export: concentric drill and clearance outlines")
            return
        self.protect("holes", key, "纯机械孔的实体孔形未获确认，保留器件外框作为全层保护区", self.copper, bbox)

    def official_land(self, pad, owner, center, layer_ids):
        if owner is None:
            return None
        component = self.component_ids.get(owner)
        if not component:
            return None
        placed = (self.export.get("components") or {}).get(component.ref, {})
        footprint = (self.export.get("footprints") or {}).get(placed.get("footprint"), {})
        suffix = pad["PrimitiveId"][len(owner):]
        native = (footprint.get("pads") or {}).get(suffix)
        if (not native or str(native.get("number")) != str(pad.get("PadNumber"))
                or (placed.get("nets") or {}).get(suffix) != pad.get("Net")
                or set(native.get("layers") or []) != set(layer_ids)):
            return None
        try:
            local_x, local_y = point(*native["location"], scale=1)
            bottom = placed["layer"] == 2
            local = local_x, -local_y if bottom else local_y
            angle = number(placed["rotation"])
            dx, dy = rotate(local, angle)
            expected = component.anchor_mm[0] + dx, component.anchor_mm[1] + dy
            if dist(center, expected) > 0.003:
                return None
            contour = transform_contour(export_path(native["path"]), component.anchor_mm, angle, flip_y=bottom)
        except (KeyError, TypeError, ValueError):
            return None
        return Geometry((contour,), filled=True)

    def read_pad(self, pad, owner, *, child_units=False):
        key = pad["PrimitiveId"]
        owner_part = self.component_ids.get(owner)
        bounds = native_bounds(self.primitive_bounds.get(key))
        if bounds is None and owner_part:
            bounds = native_bounds(self.geometry.get(owner, {}).get("bbox"))
        try:
            layer = pad["Layer"]
            layer_ids = self.copper_ids if layer == 12 else (layer,)
            center = point(pad["X"], pad["Y"])
            rotation = number(pad.get("Rotation", 0))
            overrides = pad.get("SpecialPad") or []
            plated = pad.get("Metallization") if isinstance(pad.get("Metallization"), bool) else None
            orientation = number(pad.get("HoleRotation") or 0)
            if child_units and pad.get("PrimitiveType") == "ComponentPad" and pad.get("ParentComponentPrimitiveId") == owner:
                # The CLI's typed child getter already reports degrees and mil.
                child_units = False
            if child_units:
                orientation = degrees(orientation)
            if (pad.get("Hole") or [None])[0] == "SLOT":
                # Native HoleRotation describes the long axis relative to the
                # pad. Our unrotated width-by-length Oval is long along +Y.
                orientation += rotation - 90
            hole = drill(pad.get("Hole"), center, (pad.get("HoleOffsetX") or 0, pad.get("HoleOffsetY") or 0),
                         orientation, child_units=child_units)
            exact = self.official_land(pad, owner, center, layer_ids)
            land = exact or pad_land(pad.get("Pad"), center, rotation)
            shapes = {}
            if overrides:
                if not isinstance(overrides, list) or layer != 12:
                    raise ValueError("特殊焊盘层跨度未确认")
                for first, last, shape in overrides:
                    for i in self.span(first, last):
                        if i in shapes:
                            raise ValueError("特殊焊盘的层范围重叠")
                        shapes[i] = pad_land(shape, center, rotation)
            base_layers = tuple(i for i in layer_ids if i not in shapes)
            if not base_layers and not shapes:
                raise ValueError("焊盘没有有效图层")
            pad_net = _name(pad.get("Net"))
            expected = self.expected_pads.get(key)
            if expected and (owner != expected[0] or str(pad.get("PadNumber")) != expected[1] or pad_net != expected[2]):
                raise ValueError("源记录与原生焊盘的网络或身份冲突")
            roles = [(base_layers, land)] if base_layers else []
            roles.extend(((i,), shape) for i, shape in shapes.items())
            for index, (native_layers, shape) in enumerate(roles):
                layers = tuple(self.layers[i].id for i in native_layers)
                feature = self.add("pads", "pad", key if not index else f"{key}:{index}", layers, (shape,), source=key,
                                   net=pad_net, ref=owner_part.ref if owner_part else "", number=str(pad.get("PadNumber") or ""),
                                   owner_id=owner_part.id if owner_part else None, anchor_mm=center,
                                   rotation_deg=rotation, locked=bool(pad.get("PrimitiveLock")), hole=hole, plated=plated,
                                   provenance="official copper contour and native drill" if exact and not index else "native pad")
                if feature and feature.net:
                    self.pad_nets[feature.net].append(feature.id)
        except (KeyError, TypeError, ValueError) as error:
            self.protect("pads", key, str(error), self.copper, bounds)

    def read_internal_via(self, key, owner, number_text, net):
        values = self.geometry.get(owner, {})
        component = self.native_components.get(owner, {})
        part = self.component_ids.get(owner)
        matches = [v for v in _rows(values.get('internal_vias'))
                   if isinstance(v,dict) and v.get('PrimitiveId')==key]
        entries = [v for v in _rows(component.get('Pads'))
                   if isinstance(v,dict) and v.get('primitiveId')==key[len(owner):]]
        if (not part or len(matches)!=1 or len(entries)!=1 or not isinstance(net,str)
                or entries[0].get('net')!=net or str(entries[0].get('padNumber'))!=number_text
                or any(r['id']==key for r in self.parsed.get('via', []))):
            return False
        v = matches[0]
        if (v.get('PrimitiveType')!='Via' or v.get('Net')!=net or type(v.get('ViaType')) is not int or v['ViaType']!=0
                or v.get('DesignRuleBlindViaName') or v.get('UnusedInnerLayers')
                or v.get('ParentComponentPrimitiveId',owner)!=owner):
            return False
        try:
            layers, land, hole = self.read_via(dict(centerX=v['X'],centerY=v['Y'],
                                                   viaDiameter=v['Diameter'],holeDiameter=v['HoleDiameter']))
            bounds = native_bounds(values.get('bbox'))
            x,y = land.oval.center
            if not bounds or not (bounds[0]<=x<=bounds[2] and bounds[1]<=y<=bounds[3]):
                return False
        except (KeyError, TypeError, ValueError):
            return False
        return self.add('vias','via',key,layers,(land,),net=net,hole=hole,plated=True,
                        owner_id=part.id,ref=part.ref,number=number_text,anchor_mm=(x,y),
                        locked=bool(v.get('PrimitiveLock')),provenance='native footprint via') is not None

    def read_pads(self):
        all_pads = {p["PrimitiveId"]: p for p in _rows(self.native.get("free_pads"))
                    if isinstance(p, dict) and isinstance(p.get("PrimitiveId"), str)}
        seen = set()
        for owner, values in self.geometry.items():
            for pad in _rows(values.get("pads")):
                key = pad.get("PrimitiveId")
                if not isinstance(key, str) or key in seen:
                    self.warning("pads", "duplicate_pad", "子焊盘标识缺失或重复", str(key))
                    continue
                seen.add(key)
                native = all_pads.pop(key, None)
                self.read_pad(native or pad, owner, child_units=native is None)
        for key, pad in all_pads.items():
            expected = self.expected_pads.get(key)
            owner = expected[0] if expected else next((part for part in self.component_ids if key.startswith(part)), None)
            self.read_pad(pad, owner)
            seen.add(key)
        for key, (owner, number_text, net) in self.expected_pads.items():
            if key not in seen and not self.read_internal_via(key, owner, number_text, net):
                bbox = native_bounds(self.geometry.get(owner, {}).get("bbox"))
                self.protect("pads", key, "源网表中的端点未返回物理焊盘形状", self.copper, bbox)
        return seen

    def read_line(self, p, kind):
        start, end = point(p["startX"], p["startY"]), point(p["endX"], p["endY"])
        sweep = number(p["angle"]) if kind == "ARC" else 0
        return Geometry((line_path(start, end, sweep),), width_mm=width(p["width"]))

    def read_via(self, p):
        center = point(p["centerX"], p["centerY"])
        outer, bore = positive(p["viaDiameter"]), positive(p["holeDiameter"])
        if bore >= outer:
            raise ValueError("过孔孔径不小于外径")
        variant = p.get("viaType", "NORMAL")
        if variant == "NORMAL":
            ids = self.copper_ids
        elif variant in ("BLIND", "BURIED", "BLIND_BURIED"):
            ids = self.span(p.get("startLayerId"), p.get("endLayerId"))
        else:
            raise ValueError("特殊过孔的层跨度未验证")
        excluded = set(p.get("unusedInnerLayers") or [])
        if not excluded.issubset(self.copper_ids[1:-1]):
            raise ValueError("过孔去除焊环的内层未确认")
        layers = tuple(self.layers[i].id for i in ids if i not in excluded)
        if not layers:
            raise ValueError("过孔没有铜环图层")
        return layers, Geometry(oval=Oval(center, outer, outer), filled=True), Geometry(oval=Oval(center, bore, bore), filled=True)

    def read_poured(self, row):
        parent = _compound_id(row, 1)
        p = self.pours.get(parent)
        if not p:
            raise ValueError("覆铜填充缺少原生边界联结")
        fills = row["properties"]["pourFill"]
        if not isinstance(fills, list) or not fills:
            raise ValueError("覆铜填充未提供形状")
        geometry = []
        for fill in fills:
            solid = fill["fill"]
            stroke = width(fill["strokeWidth"], POURED_UNIT_MM)
            if type(solid) is not bool or not solid and stroke == 0:
                raise ValueError("覆铜形状缺少可确认的填充或描边")
            geometry.append(Geometry(native_paths(fill["path"], scale=POURED_UNIT_MM, closed=solid),
                                     width_mm=stroke, filled=solid))
        return p, geometry

    def read_artwork_text(self, key, p):
        if not (p.get("keyVisible") or p.get("valueVisible")):
            return
        label = " ".join(filter(None, (_name(p.get("key")) if p.get("keyVisible") else "",
                                       _name(p.get("value")) if p.get("valueVisible") else "")))
        self.add("components", "text", key, self.on_layer(p["layerId"]), (), label=label,
                 anchor_mm=point(p["x"], p["y"]), rotation_deg=number(p.get("angle", 0)),
                 provenance="native visible attribute")

    def read_primitive(self, row, seen_pads):
        kind, key = row["type"], row.get("id")
        if kind in _META or kind == "COMPONENT" or kind == "PAD" and key in seen_pads:
            return
        if not isinstance(key, str) or not key:
            self.audit["copper"]["missing"] += 1
            self.warning("copper", "unknown_record", f"无法标识源记录 {kind}")
            return
        p = row.get("properties") or {}
        layer = p.get("layerId")
        category = ("outline" if layer == 11 else "pads" if kind == "PAD" else "vias" if kind == "VIA"
                    else "holes" if kind in ("HOLE", "SLOT") else "tracks" if kind in ("LINE", "ARC", "CARC")
                    else "keepouts" if kind == "REGION" else "components" if kind in ("ATTR", "STRING", "TEXT") else "copper")
        layers = ()
        bbox = native_bounds(self.primitive_bounds.get(_compound_id(row, 1) if kind == "POURED" else key))
        try:
            if kind == "ATTR":
                self.read_artwork_text(key, p)
                return
            if kind == "POURED":
                p, geometry = self.read_poured(row)
                layers = self.on_layer(p["layerId"])
                self.add("copper", "poured", key, layers, geometry, net=_name(p.get("netName")), provenance="native poured contours")
                return
            if kind == "VIA":
                layers, via, hole = self.read_via(p)
                self.add("vias", "via", key, layers, (via,), net=_name(p.get("netName")), hole=hole,
                         anchor_mm=via.oval.center, plated=True, locked=bool(p.get("locked")))
                return
            layers = self.copper if kind in ("HOLE", "SLOT") else self.on_layer(layer)
            if kind in ("LINE", "ARC"):
                shape = self.read_line(p, kind)
                role = "outline" if layer == 11 else "track" if layers[0] in self.copper else "artwork"
            elif kind in ("POLY", "FILL", "REGION", "POUR"):
                role = ("outline" if layer == 11 else "keepout" if kind == "REGION" else
                        "fill" if kind == "FILL" else "pour" if kind == "POUR" else "artwork")
                if kind == "FILL" and p.get("fillStyle", 0) not in (0, "SOLID"):
                    raise ValueError("网格或内电层填充需要原生实际铜形")
                shape = Geometry(native_paths(p["path"], closed=role in ("fill", "keepout", "pour")
                                              or p.get("polyType") in ("BOARD_OUTLINE", "BOARD_CUTOUT")),
                                 width_mm=width(p.get("width", 0)), filled=role in ("fill", "keepout"))
            elif kind in ("HOLE", "SLOT"):
                center = point(p["centerX"], p["centerY"])
                diameter = positive(p["holeDiameter"])
                h = positive(p.get("length", p["holeDiameter"]))
                shape = Geometry(oval=Oval(center, diameter, h, number(p.get("angle", 0)), "slot"), filled=True)
                role, layers = "npth", self.copper
            else:
                raise ValueError(f"图元类型 {kind} 需要原生几何解码")
            props = p.get("prohibitType") or []
            constraints = tuple(dict.fromkeys(_ALL_REGION_RULES[i] for i in props if i in _ALL_REGION_RULES))
            if role == "keepout":
                self.native_regions.append((layers, geometry_bounds(shape)))
            native_rules = constraints if role == "keepout" and props and all(
                i in _REGION_RULES or i in _SOURCE_REGION_RULES for i in props
            ) else ()
            is_slot = kind == "SLOT" or role == "outline" and p.get("polyType") == "BOARD_CUTOUT"
            self.add(category, role, key, layers, (shape,), net=_name(p.get("netName")), label=_name(p.get("name")),
                     locked=bool(p.get("locked")), constraints=constraints, native_keepout_rules=native_rules,
                     plated=False if role == "npth" else None, slot_region=is_slot)
        except (KeyError, TypeError, ValueError) as error:
            self.protect(category, key, str(error), layers, bbox)

    def prepare_regions(self):
        for index, region in enumerate(_rows(self.export.get("prohibitedRegions"))):
            key = f"routing-export:region:{index}"
            try:
                polygon = export_path(region["path"])
                layers = tuple(self.layers[i].id for i in region["layers"])
                if not layers or not set(layers).issubset(self.copper):
                    raise ValueError("官方禁布轮廓图层缺失")
                self.export_regions.append((key, layers, polygon))
            except (KeyError, TypeError, ValueError) as error:
                self.protect("keepouts", key, str(error), self.copper)

    def read_region_inventory(self):
        known = set(self.object_ids.values())
        inventory = {}
        for row in _rows(self.native.get("regions")):
            if not isinstance(row, dict) or row.get("PrimitiveType") != "Region":
                continue
            key, polygon, kinds = row.get("PrimitiveId"), row.get("ComplexPolygon"), row.get("RuleType")
            if not isinstance(key, str) or not key or key in known:
                continue
            if not isinstance(polygon, dict) or polygon.get("kind") != "pcb-polygon":
                continue
            if not isinstance(kinds, list) or not kinds or not all(type(i) is int and i in _REGION_RULES for i in kinds):
                continue
            try:
                layers = self.on_layer(row["Layer"])
                raw = polygon["source"]
                shape = Geometry(native_paths(raw, closed=True), filled=True)
                circle = (point(*raw[1:3]), positive(raw[3])) if raw[0] == "CIRCLE" else None
                inventory[key] = layers, shape, tuple(_REGION_RULES[i] for i in kinds), circle
            except (KeyError, TypeError, ValueError):
                self.warning("keepouts", "native_region_geometry", "原生禁布区几何无法解码，保留官方导出轮廓", key)
        return inventory

    def read_regions(self):
        inventory = self.read_region_inventory()
        # Match circular API geometry to its router tessellation by center and
        # radius, independent of the first exported vertex or polygon winding.
        matches = {}
        for native_id, (layers, _, _, circle) in inventory.items():
            if circle is None:
                continue
            center, radius = circle
            candidates = [key for key, route_layers, path in self.export_regions
                          if set(layers) == set(route_layers)
                          and (r := _export_circle_radius(path, center)) is not None
                          and abs(r - radius) < _EXPORT_CIRCLE_TOLERANCE_MM]
            if len(candidates) == 1:
                matches.setdefault(candidates[0], []).append(native_id)
        for key, layers, polygon in self.export_regions:
            shape = Geometry((polygon,), filled=True)
            if any(set(layers) == set(native_layers) and _same_bounds(geometry_bounds(shape), bounds)
                   for native_layers, bounds in self.native_regions):
                continue
            owner_id = self.export_region_owners.get(key)
            counterparts = matches.get(key, [])
            if len(counterparts) == 1:
                native_id = counterparts[0]
                _, shape, types, _ = inventory.pop(native_id)
                self.add("keepouts", "keepout", key, layers, (shape,), source=native_id,
                         constraints=tuple(dict.fromkeys(("track", "via", *types))), native_keepout_rules=types,
                         owner_id=owner_id, provenance="native region and official routing export")
            else:
                self.add("keepouts", "keepout", key, layers, (shape,), constraints=("track", "via"),
                         owner_id=owner_id, provenance="official export: prohibited region")
        for key, (layers, shape, types, _) in inventory.items():
            self.add("keepouts", "keepout", key, layers, (shape,), constraints=types, native_keepout_rules=types,
                     provenance="native region inventory")

    def read_ratlines(self):
        rows = self.native.get("ratlines")
        if not isinstance(rows, dict) or rows.get("complete") is not True:
            self.audit["connectivity"]["missing"] += 1
            self.warning("connectivity", "ratlines_unavailable", "原生飞线未完整采集")
        if not isinstance(rows, dict):
            return
        for row in _rows(rows.get("items")):
            key = _name(row.get("primitiveId"))
            try:
                if not key:
                    raise ValueError("缺少飞线身份")
                start, end = (point(row[k]["x"], row[k]["y"]) for k in ("start", "end"))
                self.add("connectivity", "ratline", f"fly:{key}", ("fly",), (Geometry((line_path(start, end),)),),
                         source=key, net=_name(row.get("net")), locked=bool(row.get("locked")))
            except (KeyError, TypeError, ValueError) as error:
                self.protect("connectivity", key, str(error), ("fly",))

    def read_networks(self):
        source = {_compound_id(row, 1): row["properties"] for row in self.parsed.get("net", [])}
        names = {k for k in source if isinstance(k, str) and k}
        reported = {v for v in _rows(self.native.get("net_names")) if isinstance(v, str) and v}
        if reported and reported != names:
            self.warning("connectivity", "net_inventory", "原生网络名称与源记录存在差异")
        names.update(reported)
        observed = {item.net for item in self.features if item.net}
        if observed - names:
            self.warning("connectivity", "net_not_listed", "部分图元网络仅在几何数据中出现")
            names.update(observed)
        classes = defaultdict(list)
        for name, members in (self.export.get("classes", {}).get("netClasses") or {}).items():
            for net in _rows(members):
                if isinstance(net, str):
                    classes[net].append(name)
        self.audit["connectivity"]["decoded"] += len(names)
        return tuple(Network(name, tuple(sorted(self.pad_nets[name])), tuple(sorted(classes[name])),
                             source.get(name, {}).get("differentialName"),
                             source.get(name, {}).get("equalLengthGroupName")) for name in sorted(names))

    def build(self):
        stackup = self.build_layers()
        self.prepare_regions()
        for row in self.parsed.get("component", []):
            try:
                self.read_component(row)
            except (KeyError, TypeError, ValueError) as error:
                self.protect("components", row["id"], str(error), self.copper, native_bounds(self.geometry.get(row["id"], {}).get("bbox")))
        seen_pads = self.read_pads()
        for row in self.parsed["records"]:
            self.read_primitive(row, seen_pads)
        self.read_regions()
        self.read_ratlines()
        networks = self.read_networks()
        pours = copper_pours(self.features, self.object_ids, self.pours)
        definitions = {feature.id: feature for feature in self.features if feature.kind == "pour"}
        for pour in pours:
            if not pour.filled_ids:
                boundary = definitions[pour.boundary_id]
                self.audit["copper"]["missing"] += 1
                self.warning("copper", "pour_fill_unavailable",
                             f"铺铜 {boundary.label or boundary.net} 缺少原生实填数据",
                             self.object_ids[boundary.id], boundary.id)
        bounds = merge_bounds(geometry_bounds(shape) for item in self.features if item.kind == "outline" for shape in item.geometry)
        if bounds is None:
            self.audit["outline"]["missing"] += 1
            self.warning("outline", "missing_outline", "未取得可定位的板框形状")
        source = SourceBinding("jlceda-pro", self.target["project_id"], self.target["document_id"], self.target["tab_id"],
                               _name(self.target.get("name")), self.fingerprint, self.raw_hash, _name(self.capture.get("captured_at")),
                               _name(self.capture.get("raw_after_sha256")),
                               {layer.id: str(native) for native, layer in self.layers.items() if isinstance(native, int)}, self.object_ids)
        audit = {}
        for category, counts in self.audit.items():
            audit[category] = {key: counts[key] for key in ("decoded", "protected", "missing")}
        return BoardSnapshot(source, tuple(self.layers.values()), stackup, tuple(self.features), networks, bounds,
                             audit, tuple(self.warnings), copper_pours=pours,
                             plated_spans=plated_spans(self.features, self.object_ids))

