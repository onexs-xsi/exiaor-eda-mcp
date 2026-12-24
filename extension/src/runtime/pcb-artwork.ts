/* PCB-local footprint artwork patching, NPTH hole workflows, and nested child write guards. */
import { sha256 } from '@noble/hashes/sha2.js';
import { bytesToHex, utf8ToBytes } from '@noble/hashes/utils.js';
import {
  Data,
  NativeObjectRecord,
  RuntimeContext,
  nativeObjectRecords,
  objectData,
  stableValue,
  withoutNativeHandles,
} from './context';

export type FootprintHole = { x_mil: number; y_mil: number; diameter_mil: number };
export type NativeComponentPads = NonNullable<Awaited<ReturnType<typeof eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId>>>;

export function pcbGraphicDelta(before: unknown, after: unknown, uuid: string, title?: string): string[] {
  const old = nativeObjectRecords(before), fresh = nativeObjectRecords(after);
  const heads = old.filter(row => row.header.type === 'DOCHEAD');
  if (!heads.length || heads.some(row => row.props?.docType !== 'FOOTPRINT' || row.props.uuid !== uuid))
    throw new Error('Local footprint source identity does not match the PCB instance');
  const graphic = (row: NativeObjectRecord): boolean => row.header.type === 'POLY' && typeof row.header.id === 'string'
    && !!row.props && [3, 4, 13, 48].includes(Number(row.props.layerId))
    && !row.props.netName && row.props.polyType === 'NORMAL';
  const text = (row: NativeObjectRecord): boolean => row.header.type === 'STRING' && typeof row.header.id === 'string'
    && !!row.props && [3, 4, 13, 48].includes(Number(row.props.layerId)) && !row.props.netName && !row.props.parentId;
  const valid = (row: NativeObjectRecord, added = false): void => {
    const p = row.props!;
    if (!graphic(row) && !text(row)) throw new Error('Local artwork must be a non-electrical line or text');
    if (typeof p.locked !== 'boolean') throw new Error('Local artwork must specify its lock state');
    if (graphic(row)) {
      const path = p.path;
      if (!Array.isArray(path) || path.length < 4 || path.length > 1024 || path.some(value =>
          typeof value === 'number' ? !Number.isFinite(value) || Math.abs(value) > 1e6 :
          typeof value !== 'string' || !['R', 'L', 'ARC', 'CIRCLE', 'CIRCLE_CAP', 'CIRCLE_FULL', 'Z', 'M', 'Q', 'C'].includes(value))
          || typeof p.width !== 'number' || !Number.isFinite(p.width) || p.width <= 0 || p.width > 100)
        throw new Error('Invalid bounded local artwork geometry');
    } else {
      const finite = (key: string, min: number, max: number) => typeof p[key] === 'number' && Number.isFinite(p[key]) && Number(p[key]) >= min && Number(p[key]) <= max;
      if (!finite('x', -1e6, 1e6) || !finite('y', -1e6, 1e6) || !finite('angle', -360, 360)
          || !finite('fontSize', 1, 200) || !finite('strokeWidth', 0.1, 100)
          || typeof p.text !== 'string' || !p.text.length || p.text.length > 160 || /[\x00-\x1f\x7f]/.test(p.text)
          || typeof p.fontFamily !== 'string' || p.fontFamily.length > 80
          || !['LEFT_BOTTOM', 'LEFT_MIDDLE', 'LEFT_TOP', 'CENTER_BOTTOM', 'CENTER_MIDDLE', 'CENTER_TOP', 'RIGHT_BOTTOM', 'RIGHT_MIDDLE', 'RIGHT_TOP'].includes(String(p.origin))
          || !['bold', 'italic', 'reverse', 'mirror'].every(key => [false, true, 0, 1].includes(p[key] as any)))
        throw new Error('Invalid bounded local artwork text');
    }
    if (added) {
      const keys = graphic(row)
        ? ['partitionId', 'groupId', 'netName', 'layerId', 'width', 'path', 'locked', 'zIndex', 'polyType']
        : ['partitionId', 'groupId', 'layerId', 'x', 'y', 'text', 'fontFamily', 'fontSize', 'strokeWidth', 'bold', 'italic', 'origin', 'angle', 'reverse', 'expansion', 'mirror', 'locked', 'zIndex', 'specialColor'];
      if (Object.keys(p).some(key => !keys.includes(key)) || p.partitionId && p.partitionId !== '' || p.groupId !== 0
          || p.zIndex !== -1 || text(row) && (p.expansion !== 0 || p.specialColor !== null))
        throw new Error('Added local artwork contains unsupported source properties');
    }
  };
  const changed: string[] = []; let index = 0;
  for (const row of old) {
    const next = fresh[index];
    if (next?.raw === row.raw) { index++; continue; }
    if (title && row.header.type === 'ATTR' && next && stableValue(next.header) === stableValue(row.header)
        && row.props?.key === 'Footprint' && row.props.parentId === '' && row.props.keyVisible === false && row.props.valueVisible === false
        && row.props.value === 'undefined' && next.props?.value === title) {
      const rest = (p: Data) => Object.fromEntries(Object.entries(p).filter(([key]) => key !== 'value'));
      if (stableValue(rest(row.props)) !== stableValue(rest(next.props))) throw new Error('Hidden label repair changed other properties');
      changed.push(String(row.header.id)); index++; continue;
    }
    if (!graphic(row) && !text(row)) throw new Error('Local artwork patch changed a protected source record');
    if (next && stableValue(next.header) === stableValue(row.header)) {
      if (row.header.type !== next.header.type) throw new Error('Local artwork record kind changed');
      valid(next);
      const editable = graphic(row) ? ['path', 'width', 'locked'] : ['x', 'y', 'text', 'fontSize', 'strokeWidth', 'angle', 'mirror', 'locked'];
      const keep = (p: Data) => Object.fromEntries(Object.entries(p).filter(([key]) => !editable.includes(key)));
      if (stableValue(keep(row.props!)) !== stableValue(keep(next.props!)))
        throw new Error('Local artwork patch changed unrequested graphic properties');
      index++;
    }
    changed.push(String(row.header.id));
  }
  const existingIds = new Set(old.map(row => row.header.id));
  for (const row of fresh.slice(index)) {
    const id = row.header.id;
    if (typeof id !== 'string' || !id || id.length > 160 || existingIds.has(id)
        || Object.keys(row.header).some(key => !['type', 'id', 'ticket'].includes(key))
        || !Number.isSafeInteger(row.header.ticket) || Number(row.header.ticket) < 0)
      throw new Error('Added local artwork requires a unique bounded new identity');
    valid(row, true); existingIds.add(id); changed.push(id);
  }
  if (!changed.length || changed.length > 32 || new Set(changed).size !== changed.length)
    throw new Error('Local artwork patch may only add/edit/delete 1..32 unique graphics');
  return changed;
}

export function pcbArtworkPath(path: unknown): unknown {
  const coordinate = (value: unknown) => typeof value === 'number' && Number.isFinite(value);
  if (!Array.isArray(path) || !coordinate(path[0]) || !coordinate(path[1])) return path;
  const packed = path.slice(0, 2);
  let previous = '';
  for (let offset = 2; offset < path.length;) {
    const command = path[offset++];
    if (typeof command !== 'string') return path;
    const start = offset;
    while (offset < path.length && coordinate(path[offset])) offset++;
    const count = offset - start;
    // Each L consumes complete XY pairs. The compiler may put several
    // consecutive pairs under one L without changing the vertices or order.
    if (command === 'L' && (!count || count % 2)) return path;
    if (command !== 'L' || previous !== 'L') packed.push(command);
    for (let index = start; index < offset; index++) packed.push(path[index]);
    previous = command;
  }
  return packed;
}

export function pcbActiveRecords(source: unknown, pcb = false): Map<string, Data> {
  const active = new Map<string, Data>();
  for (const row of nativeObjectRecords(source)) {
    if (row.header.type === 'DOCHEAD' || pcb && row.header.type === 'POURED') continue;
    const key = `${row.header.type}:${String(row.header.id ?? '')}`;
    if (row.props) active.set(key, row.props); else active.delete(key);
  }
  return active;
}

export function pcbActiveSource(source: unknown, pcb = false): string {
  return stableValue([...pcbActiveRecords(source, pcb)].sort(([a], [b]) => a.localeCompare(b)));
}

export function samePcbFootprintSource(
  expected: unknown,
  actual: unknown,
  title: string,
  inheritedSilkDefaults?: Map<string, Data>,
): boolean {
  const label = nativeObjectRecords(expected).find(row => row.header.type === 'ATTR' && row.props?.key === 'Footprint' && row.props.parentId === '')?.props?.value;
  const normalize = (source: unknown): string => {
    const records = pcbActiveRecords(source), active = new Map<string, Data>();
    for (const [key, value] of records) {
      const type = key.split(':', 1)[0];
      if (type === 'PRIMITIVE') continue;
      const props = { ...value };
      const hiddenLabel = type === 'ATTR' && props.key === 'Footprint' && props.parentId === '' && props.keyVisible === false && props.valueVisible === false;
      // The current compiler omits the empty partition field on local artwork.
      if ((type === 'POLY' || type === 'STRING') && props.partitionId === '') delete props.partitionId;
      if (type === 'POLY' && props.polyType === 'NORMAL' && !props.netName && [3, 4, 13, 48].includes(Number(props.layerId)))
        props.path = pcbArtworkPath(props.path);
      if (type === 'PAD') {
        if (props.propagationDelay === 0) delete props.propagationDelay;
        if (props.attrsMap && typeof props.attrsMap === 'object' && !Array.isArray(props.attrsMap) && !Object.keys(props.attrsMap).length)
          delete props.attrsMap;
        const hole = objectData(props.hole);
        // 4.1.126 materializes this slot-radius default even on round drills.
        if (hole.holeType === 'ROUND' && hole.cornerRadius === 11.811) {
          const { cornerRadius: _, ...roundHole } = hole;
          props.hole = roundHole;
        }
      }
      if (type === 'FILL') {
        if (props.preNet === '') delete props.preNet;
        if (props.refs === null || Array.isArray(props.refs) && props.refs.length === 0) delete props.refs;
      }
      if (type === 'STRING' || hiddenLabel) {
        for (const name of ['bold', 'italic']) if ([false, true, 0, 1].includes(props[name] as any)) props[name] = Boolean(props[name]);
        const silkOptions = `SILK_OPTS:${JSON.stringify(['SILK_OPTS', props.layerId])}`;
        if (props.specialColor === '#000000' && records.get(silkOptions)?.defaultColor === props.specialColor
            && inheritedSilkDefaults?.get(silkOptions)?.defaultColor === props.specialColor) delete props.specialColor;
      }
      if ((type === 'FILL' || type === 'POLY' || type === 'STRING' || hiddenLabel) && props.specialColor === null) delete props.specialColor;
      if (hiddenLabel) {
        if (props.value === 'undefined' || ![title, label].includes(props.value)) throw new Error('Native compiler lost the local footprint title');
        props.value = title;
        if (props.groupID === 0) {
          if (props.groupId !== undefined && props.groupId !== 0) throw new Error('Conflicting hidden label group');
          props.groupId = 0; delete props.groupID;
        }
        if ([0, -1].includes(props.zIndex as number)) delete props.zIndex;
      }
      active.set(key, props);
    }
    return stableValue([...active].sort(([a], [b]) => a.localeCompare(b)));
  };
  return normalize(expected) === normalize(actual);
}

export function pcbArtworkPadStates(value: unknown): string {
  if (!Array.isArray(value)) throw new Error('PCB-local artwork requires a readable instance pad inventory');
  return stableValue(value.map(raw => {
    const pad = objectData(raw);
    const rotation = pad.Rotation;
    // The 4.1.126 renderer can recompute a rotated pad by floating-point
    // trigonometry while the protected native pad geometry remains identical.
    return typeof rotation === 'number' && Number.isFinite(rotation)
      ? { ...pad, Rotation: Math.round(rotation * 1e9) / 1e9 } : pad;
  }));
}

export async function preservingPcbLocalGraphicSource(ctx: RuntimeContext, args: unknown[], p: Data): Promise<boolean> {
  const current = await ctx.assertDocument(p.document_id);
  if (current?.type !== 3 || typeof current.project_id !== 'string' || args.length !== 3)
    throw new Error('Local artwork editing requires an explicit current PCB');
  const [uuid, libraryUuid, source] = args;
  if (typeof uuid !== 'string' || libraryUuid !== current.project_id)
    throw new Error('Shared/personal library writes are outside the PCB-local artwork contract');
  const components = await eda.pcb_PrimitiveComponent.getAll();
  if (components.length > 2000) throw new Error('PCB component inventory exceeds the local artwork bound');
  const matches = components.filter(component => component.getState_Footprint()?.uuid === uuid);
  if (matches.length !== 1 || uuid !== `${current.id}_${matches[0].getState_PrimitiveId()}`
      || matches[0].getState_Footprint()?.libraryUuid !== libraryUuid)
    throw new Error('The footprint must belong exclusively to this exact PCB component instance');
  const component = matches[0], id = component.getState_PrimitiveId();
  const before = await eda.lib_Footprint.getDocumentSource(uuid, libraryUuid);
  const libraryMeta = await eda.lib_Footprint.get(uuid, libraryUuid);
  const title = libraryMeta?.name;
  if (libraryMeta?.uuid !== uuid || typeof title !== 'string' || !title || title === 'undefined'
      || !nativeObjectRecords(before).some(row => row.header.type === 'META' && row.props?.title === title))
    throw new Error('Local footprint title is not independently confirmed');
  const pcbBefore = await eda.sys_FileManager.getDocumentSource();
  const pcbRecords = pcbActiveRecords(pcbBefore, true);
  const componentColor = pcbRecords.get(`COMPONENT:${id}`)?.specialColor;
  const inheritedSilkDefaults = componentColor == null || componentColor === '#000000' ? pcbRecords : undefined;
  const resume = p.local_artwork_baseline !== undefined;
  if (resume) {
    const baseline = p.local_artwork_baseline;
    const baseRows = nativeObjectRecords(baseline), currentRows = nativeObjectRecords(before);
    const baseIds = new Set(baseRows.map(row => row.header.id));
    const additions = currentRows.filter(row => !['DOCHEAD', 'PRIMITIVE'].includes(String(row.header.type)) && !baseIds.has(row.header.id));
    // Reconstruct only validated additions onto the captured original source.
    // Compiler tickets/display defaults may differ; protected effective content
    // must match. No setter is replayed when reconciling this exact dirty editor.
    const reconstructed = String(baseline).trimEnd() + '\n' + additions.map(row => row.raw).join('\n');
    pcbGraphicDelta(baseline, reconstructed, uuid, title);
    if (!samePcbFootprintSource(reconstructed, before, title, inheritedSilkDefaults)
        || !samePcbFootprintSource(source, before, title, inheritedSilkDefaults))
      throw new Error('Local artwork reconciliation differs from the captured baseline or current expected source');
  } else pcbGraphicDelta(before, source, uuid, title);
  const padsBefore = pcbArtworkPadStates(await ctx.encode(await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id)));
  const expectedComponent = objectData(withoutNativeHandles(await ctx.encode(component)));
  const expectedFootprint = objectData(expectedComponent.Footprint), expectedProperties = objectData(expectedComponent.OtherProperty);
  // A previous hidden-preview compile can have materialized the same invalid
  // label in these derived getters. Only that literal invalid value is repaired.
  if (expectedFootprint.name === 'undefined') expectedFootprint.name = title;
  if (expectedProperties.Footprint === 'undefined') expectedProperties.Footprint = title;
  const componentBefore = stableValue(expectedComponent);
  await ctx.assertDocument(p.document_id);
  if (await eda.lib_Footprint.getDocumentSource(uuid, libraryUuid) !== before)
    throw new Error('Local footprint changed during preflight; no write was made');
  const attempt = JSON.stringify([uuid, before, source]);
  if (ctx.pcbLocalGraphicAttempts.has(attempt) || ctx.pcbLocalGraphicAttempts.size >= 16)
    throw new Error('Local artwork write was already dispatched or its runtime bound was reached; no retry');
  ctx.pcbLocalGraphicAttempts.add(attempt);
  const beforeTabs: Data[] = [];
  const visit = (node: any): void => {
    if (!node || typeof node !== 'object') throw new Error('Unreadable editor tree');
    beforeTabs.push(...(node.tabs ?? [])); for (const child of node.children ?? []) visit(child);
  };
  visit(await eda.dmt_EditorControl.getSplitScreenTree());
  if (beforeTabs.length > 200) throw new Error('Editor inventory exceeds the local artwork bound');
  const expectedTab = `${uuid}@${libraryUuid}`, existing = beforeTabs.filter(tab => tab.tabId === expectedTab);
  if (existing.length > 1 || existing.some(tab => tab.isUnSaved) && !resume
      || resume && (existing.length !== 1 || !existing[0].isUnSaved))
    throw new Error('Local footprint editor has unacknowledged unsaved changes or no exact pending editor');
  let saved = false, openedTab: string | undefined;
  try {
    // A hidden preview omits document-title metadata and compiles the label as
    // "undefined". Use the official named editor, without mouse/UI automation.
    const tab = await eda.lib_Footprint.openInEditor(uuid, libraryUuid);
    if (tab !== expectedTab) throw new Error('Native local footprint editor identity differs; no source write');
    openedTab = tab;
    if (await eda.dmt_EditorControl.activateDocument(tab) !== true) throw new Error('Local footprint editor did not activate');
    const assertLocal = async (): Promise<void> => {
      const info = objectData(await eda.dmt_SelectControl.getCurrentDocumentInfo());
      if (info.uuid !== uuid || info.tabId !== tab || Number(info.documentType) !== 4
          || info.parentLibraryUuid && ![libraryUuid, libraryMeta.libraryUuid].includes(String(info.parentLibraryUuid)))
        throw new Error('Local footprint editor focus/identity changed; no write retry');
    };
    await assertLocal();
    if (!resume) {
      const accepted = await eda.lib_Footprint.updateDocumentSource(uuid, libraryUuid, String(source));
      if (accepted !== true) throw new Error('Local footprint write was not confirmed; inspect before any recovery');
    }
    await assertLocal();
    const actual = await eda.lib_Footprint.getDocumentSource(uuid, libraryUuid);
    if (!samePcbFootprintSource(source, actual, title, inheritedSilkDefaults))
      throw new Error('Native local footprint differs from the planned geometry; no write retry');
    // Verify the active document on either side of its native save.
    if (await eda.pcb_Document.save() !== true) throw new Error('Local footprint persistence was not confirmed');
    await assertLocal(); saved = true;
    if (!samePcbFootprintSource(source, await eda.lib_Footprint.getDocumentSource(uuid, libraryUuid), title, inheritedSilkDefaults))
      throw new Error('Saved native local artwork differs from the plan; inspect without replaying the setter');
  } finally {
    try {
      if (saved && openedTab && !existing.length) {
        const tree = await eda.dmt_EditorControl.getSplitScreenTree();
        const tabs: Data[] = [];
        const collect = (node: any): void => { tabs.push(...(node.tabs ?? [])); for (const child of node.children ?? []) collect(child); };
        collect(tree);
        const exact = tabs.filter(tab => tab.tabId === openedTab);
        if (exact.length !== 1 || exact[0].isUnSaved) throw new Error('Saved local editor is still dirty; it was not closed');
        if (await eda.dmt_EditorControl.closeDocument(openedTab) !== true) throw new Error('Local editor close was not confirmed; no retry');
      }
    } finally {
      if (await eda.dmt_EditorControl.activateDocument(String(current.tab_id)) !== true)
        throw new Error('Original PCB focus could not be restored');
    }
  }
  await ctx.assertDocument(p.document_id);
  const fresh = await eda.pcb_PrimitiveComponent.get(id);
  const padsAfter = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  if (!fresh || stableValue(withoutNativeHandles(await ctx.encode(fresh))) !== componentBefore
      || pcbArtworkPadStates(await ctx.encode(padsAfter)) !== padsBefore
      || pcbActiveSource(await eda.sys_FileManager.getDocumentSource(), true) !== pcbActiveSource(pcbBefore, true))
    throw new Error('PCB identity, metadata, pads or unrelated source changed; inspect the saved backup, no retry');
  return true;
}

export function validateFootprintHoles(source: unknown, holes: unknown): FootprintHole[] {
  const finite = (n: unknown): n is number => typeof n === 'number' && Number.isFinite(n) && Math.abs(n) <= 1e6;
  // The 4.1.126 footprint editor stores PAD coordinates and sizes to four decimal mils.
  const native = (n: number): number => Math.round(n * 1e4) / 1e4;
  if (!Array.isArray(holes) || !holes.length || holes.length > 32) throw new Error('Provide 1..32 round NPTH holes');
  const normalized = holes.map(hole => {
    const { x_mil: x, y_mil: y, diameter_mil: diameter } = objectData(hole);
    if (!finite(x) || !finite(y) || !finite(diameter) || native(diameter) <= 0)
      throw new Error('Finite local NPTH coordinates and a positive native diameter required');
    return { x_mil: native(x), y_mil: native(y), diameter_mil: native(diameter) };
  });
  const exclusions: Array<{ x: number; y: number; radius: number }> = [];
  for (const [key, pad] of pcbActiveRecords(source)) {
    if (!key.startsWith('PAD:')) continue;
    const { centerX: x, centerY: y } = pad;
    const outer = objectData(pad.defaultPad);
    if (!finite(x) || !finite(y) || !finite(outer.width) || !finite(outer.height) || outer.width <= 0 || outer.height <= 0 ||
        !['ELLIPSE', 'RECT', 'OVAL', 'ROUNDRECT', 'ROUNDED_RECT', 'ROUND_RECT'].includes(String(outer.padType)) ||
        !Array.isArray(pad.specialPad) || pad.specialPad.length)
      throw new Error('Cannot establish the existing footprint pad envelope');
    const radius = outer.padType === 'ELLIPSE' ? Math.max(outer.width, outer.height) / 2 : Math.hypot(outer.width, outer.height) / 2;
    exclusions.push({ x, y, radius });
    if (pad.hole) {
      const { width, height } = objectData(pad.hole);
      if (!finite(width) || !finite(height) || !finite(pad.padOffsetX) || !finite(pad.padOffsetY))
        throw new Error('Cannot establish the existing drill envelope');
      exclusions.push({ x, y, radius: Math.max(width, height) / 2 + Math.hypot(pad.padOffsetX, pad.padOffsetY) });
    }
  }
  for (const hole of normalized) {
    const x = hole.x_mil, y = hole.y_mil, radius = hole.diameter_mil / 2;
    if (exclusions.some(existing => Math.hypot(x - existing.x, y - existing.y) <= radius + existing.radius))
      throw new Error('The proposed NPTH overlaps an existing pad, drill or another proposed hole');
    exclusions.push({ x, y, radius });
  }
  return normalized;
}

export function verifyFootprintHoleDelta(before: unknown, after: unknown, created: Array<FootprintHole & { primitive_id: string }>): void {
  const old = pcbActiveRecords(before), fresh = pcbActiveRecords(after);
  const matches = (a: unknown, b: number) => typeof a === 'number' && Math.abs(a - b) <= 1e-6;
  for (const hole of created) {
    const key = `PAD:${hole.primitive_id}`, pad = fresh.get(key), drill = pad?.hole as Data | undefined, outer = pad?.defaultPad as Data | undefined;
    if (old.has(key) || !pad || pad.num !== '' || pad.netName !== '' || pad.layerId !== 12 || pad.plated !== false ||
        drill?.holeType !== 'ROUND' || outer?.padType !== 'ELLIPSE' ||
        !matches(pad.centerX, hole.x_mil) || !matches(pad.centerY, hole.y_mil) ||
        !matches(drill.width, hole.diameter_mil) || !matches(drill.height, hole.diameter_mil) ||
        !matches(outer.width, hole.diameter_mil) || !matches(outer.height, hole.diameter_mil) ||
        pad.padOffsetX !== 0 || pad.padOffsetY !== 0 || !Array.isArray(pad.specialPad) || pad.specialPad.length)
      throw new Error('The native footprint did not preserve the planned unnumbered, unplated round hole');
    fresh.delete(key);
  }
  if (old.size !== fresh.size || [...old].some(([key, row]) => stableValue(row) !== stableValue(fresh.get(key))))
    throw new Error('The footprint changed outside the new NPTH pads');
}

export function verifyFootprintBoardDelta(before: unknown, after: unknown, componentId: string, holeIds: string[]): number {
  const old = pcbActiveRecords(before, true), fresh = pcbActiveRecords(after, true);
  let placeholders = 0;
  for (const id of holeIds) {
    const key = `PAD_NET:${JSON.stringify(['PAD_NET', componentId, '', id])}`;
    if (old.has(key)) throw new Error('New hole identity collides with an existing board pad mapping');
    const placeholder = fresh.get(key);
    if (placeholder) {
      if (stableValue(placeholder) !== stableValue({ partitionId: '', padNet: '', padLen: null, propagationDelay: null, attrsMap: {} }))
        throw new Error('The host attached electrical data to a new mechanical hole');
      fresh.delete(key); placeholders++;
    }
  }
  const componentKey = `COMPONENT:${componentId}`, original = old.get(componentKey), compiled = fresh.get(componentKey);
  if (!original || !compiled) throw new Error('The exact PCB footprint instance is missing from source');
  const pins = { ...objectData(compiled.pinSwapInfo) };
  for (const id of holeIds) {
    const key = componentId + id;
    if (!(key in pins)) continue;
    if (stableValue(pins[key]) !== stableValue({ pinClass: '', differentialPairClass: '' }))
      throw new Error('A new NPTH acquired a pin class');
    delete pins[key];
  }
  fresh.set(componentKey, { ...compiled, pinSwapInfo: pins });
  if (old.size !== fresh.size || [...old].some(([key, row]) => stableValue(row) !== stableValue(fresh.get(key))))
    throw new Error('The PCB changed beyond the native empty placeholders for the new holes');
  return placeholders;
}

export async function localPadStates(ctx: RuntimeContext, pads: NativeComponentPads): Promise<Data> {
  const byId = Object.fromEntries(pads.map(pad => [pad.getState_PrimitiveId(), pad]));
  return objectData(withoutNativeHandles(await ctx.encode(byId)));
}

export async function localNpthTarget(ctx: RuntimeContext, p: Data) {
  const doc = await ctx.assertDocument(p.document_id);
  if (doc?.type !== 3 || doc.project_id !== p.project_id || typeof doc.tab_id !== 'string' ||
      typeof p.component_id !== 'string' || typeof p.footprint_uuid !== 'string' || typeof p.project_id !== 'string')
    throw new Error('Provide an exact current PCB, project instance and embedded footprint');
  const id = p.component_id, uuid = p.footprint_uuid, project = p.project_id;
  const instances = (await eda.pcb_PrimitiveComponent.getAll()).filter(c => c.getState_Footprint()?.uuid === uuid);
  if (instances.length !== 1 || instances[0].getState_PrimitiveId() !== id || instances[0].getState_Footprint()?.libraryUuid !== project)
    throw new Error('An explicit project-owned footprint with one matching instance on this PCB is required');
  const meta = await eda.lib_Footprint.get(uuid, project);
  const footprint = await eda.lib_Footprint.getDocumentSource(uuid, project);
  const records = nativeObjectRecords(footprint);
  const head = records.find(r => r.header.type === 'DOCHEAD')?.props;
  if (meta?.uuid !== uuid || !meta.name || meta.name === 'undefined' || head?.uuid !== uuid || head.docType !== 'FOOTPRINT' ||
      !records.some(r => r.header.type === 'META' && r.props?.title === meta.name))
    throw new Error('Project footprint source identity or title is unverified');
  const holes = validateFootprintHoles(footprint, p.holes);
  const board = await eda.sys_FileManager.getDocumentSource();
  const boardHead = nativeObjectRecords(board).find(r => r.header.type === 'DOCHEAD')?.props;
  if (boardHead?.uuid !== doc.id || boardHead?.docType !== 'PCB') throw new Error('Current PCB source identity is unverified');
  const measured = await localPadStates(ctx, await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(id) || []);
  const digest = (value: string) => bytesToHex(sha256(utf8ToBytes(value)));
  const guard = { board: digest(pcbActiveSource(board, true)), footprint: digest(pcbActiveSource(footprint)), pads: digest(stableValue(measured)) };
  await ctx.assertDocument(doc.id);
  return { doc, id, uuid, project, meta, footprint: footprint!, board: board!, holes, measured, guard };
}

export async function verifyLocalNpthBoard(
  ctx: RuntimeContext,
  current: Awaited<ReturnType<typeof localNpthTarget>>,
  holeIds: string[],
  epoch: number,
) {
  const planned = new Set(holeIds.map(id => current.id + id));
  const previousCount = Object.keys(current.measured).length;
  const previousStates = stableValue(current.measured);
  async function assertBoard(): Promise<void> {
    const doc = await ctx.assertDocument(current.doc.id);
    if (!ctx.isRunning() || ctx.getGeneration() !== epoch || !doc || doc.tab_id !== current.doc.tab_id || doc.project_id !== current.project || doc.type !== 3)
      throw new Error('The exact PCB tab changed during NPTH verification');
  }
  let detail = 'PCB pad inventory has not refreshed';
  // The saved footprint and the reactivated board compile independently. Read
  // the board source before measuring its pads and allow the instance to refresh.
  for (let reads = 1; reads <= 16; reads++) {
    if (reads > 1) {
      await new Promise<void>((resolve, reject) => ctx.runtimeTimeout(
        `exiaor-eda-mcp-npth-readback-${Date.now()}-${reads}`,
        250,
        resolve,
        () => reject(new Error('EXIAOR stopped during saved NPTH verification')),
      ));
    }
    await assertBoard();
    const board = await eda.sys_FileManager.getDocumentSource();
    const pads = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(current.id) || [];
    const existing = pads.filter(pad => !planned.has(pad.getState_PrimitiveId()));
    const matching = new Set(pads.filter(pad => planned.has(pad.getState_PrimitiveId()) && pad.getState_PadNumber() === '' &&
      pad.getState_Net() === '' && pad.getState_Metallization() === false).map(pad => pad.getState_PrimitiveId()));
    const padStates = await localPadStates(ctx, existing);
    await assertBoard();
    const originalPadsMatch = stableValue(padStates) === previousStates;
    if (matching.size !== planned.size || existing.length !== previousCount || !originalPadsMatch || pads.length !== existing.length + planned.size) {
      detail = `confirmed holes ${matching.size}/${planned.size}, existing pads ${existing.length}/${previousCount}, existing states ${originalPadsMatch ? 'matched' : 'different'}`;
      continue;
    }
    try { return { placeholders: verifyFootprintBoardDelta(current.board, board, current.id, holeIds), reads }; }
    catch (error) { detail = String(error); }
  }
  throw new Error(`The saved footprint could not be verified on the active PCB; inspect the backups (${detail})`);
}

export async function inspectLocalNpth(ctx: RuntimeContext, p: Data): Promise<Data> {
  const current = await localNpthTarget(ctx, p);
  return {
    document: current.doc,
    footprint_uuid: current.uuid,
    footprint_name: current.meta.name,
    component_id: current.id,
    numbered_pads: Object.values(current.measured).filter(pad => objectData(pad).PadNumber).length,
    guard: current.guard,
    ...(p.include_sources === true ? { footprint_source: current.footprint, board_source: current.board } : {}),
  };
}

export async function addLocalNpth(ctx: RuntimeContext, p: Data): Promise<Data> {
  const epoch = ctx.getGeneration(), current = await localNpthTarget(ctx, p);
  if (stableValue(current.guard) !== stableValue(p.guard)) throw new Error('The reviewed PCB, footprint or pad inventory changed');
  const namedTab = `${current.uuid}@${current.project}`;
  async function tabs(): Promise<Data[]> {
    const found: Data[] = [];
    const walk = (node: any) => { found.push(...(node.tabs ?? [])); for (const child of node.children ?? []) walk(child); };
    walk(await eda.dmt_EditorControl.getSplitScreenTree());
    return found.filter(tab => tab.tabId === namedTab);
  }
  const prior = await tabs();
  if (prior.length > 1 || prior.some(tab => tab.isUnSaved)) throw new Error('The exact footprint editor has pending edits');
  const created: Array<FootprintHole & { primitive_id: string }> = [];
  let opened = false, saved = false;
  async function assertEditor(): Promise<void> {
    const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
    if (!ctx.isRunning() || ctx.getGeneration() !== epoch || doc?.uuid !== current.uuid || doc.tabId !== namedTab || Number(doc.documentType) !== 4 ||
        (doc.parentLibraryUuid && ![current.project, current.meta.libraryUuid].includes(doc.parentLibraryUuid)))
      throw new Error('The exact project footprint editor changed during NPTH editing');
  }
  try {
    if (await eda.lib_Footprint.openInEditor(current.uuid, current.project) !== namedTab)
      throw new Error('Could not open the exact named project footprint');
    opened = true;
    if (await eda.dmt_EditorControl.activateDocument(namedTab) !== true) throw new Error('Could not activate the named project footprint');
    await assertEditor();
    if (pcbActiveSource(await eda.lib_Footprint.getDocumentSource(current.uuid, current.project)) !== pcbActiveSource(current.footprint))
      throw new Error('Footprint source changed while opening the named editor');
    for (const hole of current.holes) {
      await assertEditor();
      const size = hole.diameter_mil;
      const outer = ['ELLIPSE', size, size] as TPCB_PrimitivePadShape;
      const drill = ['ROUND', size] as TPCB_PrimitivePadHole;
      const pad = await eda.pcb_PrimitivePad.create(12, '', hole.x_mil, hole.y_mil, 0, outer, '', drill, 0, 0, 0, false, 0);
      if (!pad?.getState_PrimitiveId() || pad.getState_PadNumber() !== '' || pad.getState_Metallization() !== false)
        throw new Error('The native editor did not acknowledge an unnumbered NPTH');
      created.push({ ...hole, primitive_id: pad.getState_PrimitiveId() });
    }
    await assertEditor();
    verifyFootprintHoleDelta(current.footprint, await eda.lib_Footprint.getDocumentSource(current.uuid, current.project), created);
    if (await eda.pcb_Document.save() !== true) throw new Error('Named footprint save was not acknowledged');
    await assertEditor();
    verifyFootprintHoleDelta(current.footprint, await eda.lib_Footprint.getDocumentSource(current.uuid, current.project), created);
    saved = true;
  } finally {
    try {
      if (opened && saved && !prior.length) {
        const confirmed = await tabs();
        if (confirmed.length !== 1 || confirmed[0].isUnSaved || await eda.dmt_EditorControl.closeDocument(namedTab) !== true)
          throw new Error('Could not close the saved temporary footprint editor');
      }
    } finally {
      if (opened && await eda.dmt_EditorControl.activateDocument(String(current.doc.tab_id)) !== true)
        throw new Error('Could not restore the original PCB tab');
    }
  }
  const { placeholders, reads } = await verifyLocalNpthBoard(ctx, current, created.map(hole => hole.primitive_id), epoch);
  return {
    holes: created,
    saved: true,
    electrical_pads_preserved: true,
    empty_pad_net_placeholders: placeholders,
    board_verification_reads: reads,
  };
}

// A footprint via can acknowledge modify, read back the new geometry and
// survive a canvas save while only PAD_NET is stored in the board. Resolve
// handles once and dispatch only identities owned by this board's VIA table.
export async function boardViaTarget(ctx: RuntimeContext, documentId: unknown, target: unknown, batch: boolean) {
  const current = await ctx.assertDocument(documentId);
  if (typeof documentId !== 'string' || !documentId || current?.type !== 3 || !current.tab_id || !current.project_id)
    throw new Error('Via writes require the exact active PCB document');
  const decoded = ctx.decode(target);
  if (Array.isArray(decoded) && !batch) throw new Error('Via modify requires one primitive');
  const ids = (Array.isArray(decoded) ? decoded : [decoded]).map(value => {
    const id = typeof value === 'string' ? value : value?.getState_PrimitiveId?.();
    if (typeof id !== 'string' || !id.trim()) throw new Error('Via writes require actual primitive identities');
    return id;
  });
  if (!ids.length || new Set(ids).size !== ids.length) throw new Error('Expected distinct via identities');
  const records = nativeObjectRecords(await eda.sys_FileManager.getDocumentSource());
  const heads = records.filter(row => row.header.type === 'DOCHEAD');
  if (heads.length !== 1 || heads[0].props?.docType !== 'PCB' || heads[0].props.uuid !== documentId)
    throw new Error('Via write refused before dispatch: PCB source identity is unverified');
  const requested = new Set(ids), standalone = new Set<string>();
  for (const {header, props} of records) {
    if (header.type === 'PAD_NET' && props && typeof header.id === 'string' && header.id.startsWith('[')) {
      const key = JSON.parse(header.id);
      if (Array.isArray(key) && key[0] === 'PAD_NET' && requested.has(key[1] + key[3]))
        throw new Error('Footprint via write refused before dispatch. PAD_NET binds the net only. Canvas readback and PCB save cannot verify footprint VIA geometry.');
    }
    if (header.type !== 'VIA' || typeof header.id !== 'string' || !requested.has(header.id)) continue;
    if (!props) standalone.delete(header.id);
    else if (!props.parentId && !props.parentComponentPrimitiveId && Number.isFinite(props.centerX)
        && Number.isFinite(props.centerY) && Number.isFinite(props.holeDiameter) && Number.isFinite(props.viaDiameter))
      standalone.add(header.id);
    else throw new Error('Via write refused before dispatch: unverified board VIA geometry or ownership');
  }
  if (standalone.size !== requested.size)
    throw new Error('Via write refused before dispatch: every target must be a standalone VIA in the active PCB source. Footprint vias cannot be edited here.');
  const active = await ctx.assertDocument(documentId);
  if (active?.type !== 3 || active.tab_id !== current.tab_id || active.project_id !== current.project_id)
    throw new Error('PCB changed during via ownership check. No via write was dispatched.');
  return Array.isArray(decoded) ? ids : ids[0];
}

export async function rejectPcbChildArtworkWrite(ctx: RuntimeContext, path: string, args: unknown[]): Promise<void> {
  const match = /^pcb_Primitive(Polyline|String)\.(modify|delete)$/.exec(path);
  if (!match) return;
  const current = await ctx.currentDocument(); if (current?.type !== 3) return;
  const decoded = ctx.decode(args[0]);
  const values = Array.isArray(decoded) ? decoded : [decoded];
  const ids = values.map(value => typeof value === 'string' ? value :
    (value as { getState_PrimitiveId?: () => string } | null)?.getState_PrimitiveId?.());
  if (ids.some(id => typeof id !== 'string' || !id)) throw new Error(`${match[1]} writes require actual primitive identities`);
  const componentIds = await eda.pcb_PrimitiveComponent.getAllPrimitiveId();
  const possibleChildren = ids.filter(id => componentIds.some(componentId => id?.startsWith(componentId)));
  if (!possibleChildren.length) return;
  if (match[1] === 'Polyline')
    throw new Error('Unsafe nested polyline write refused: use a validated PCB-local footprint source artwork patch');
  // A native instance child can appear edited and saved on the canvas while the
  // board and its exported manufacturing artwork still inherit the template.
  // Legacy component IDs may also prefix a genuine top-level text ID.
  const board = pcbActiveRecords(await eda.sys_FileManager.getDocumentSource(), true);
  for (const id of possibleChildren) {
    const ownText = board.get(`STRING:${id}`);
    if (ownText && !ownText.parentId) continue;
    throw new Error('Direct PCB footprint text write refused before dispatch. The scoped footprint artwork workflow requires an existing PCB-local footprint');
  }
}
