/* Scoped schematic component replacement, verified wire/component patches, marker geometry, and pin NC mutations. */
import { sha256 } from '@noble/hashes/sha2.js';
import { bytesToHex, utf8ToBytes } from '@noble/hashes/utils.js';
import {
  Data,
  RuntimeContext,
  WireSegment,
  nativeObjectRecords,
  record,
  stableValue,
} from './context';

export async function replacementSource(ctx: RuntimeContext, p: Data, before: Data | null, epoch: number): Promise<string> {
  if (before?.type !== 1 || before.project_id !== p.project_id || !before.tab_id ||
      typeof p.source_body_sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(p.source_body_sha256) ||
      !p.source_head || typeof p.source_head !== 'object')
    throw new Error('Replacement source requires an exact backed-up schematic tab');
  const source = await eda.sys_FileManager.getDocumentSource();
  if (typeof source !== 'string') throw new Error('Replacement cannot read the current native source');
  const lineEnd = source.indexOf('\n');
  const firstLine = source.slice(0, lineEnd).trim();
  const separator = firstLine.indexOf('||');
  if (lineEnd < 0 || separator < 0 || !firstLine.endsWith('|')) throw new Error('Replacement cannot verify the native DOCHEAD');
  const header = record(JSON.parse(firstLine.slice(0, separator)), 'DOCHEAD header');
  const properties = record(JSON.parse(firstLine.slice(separator + 2, -1)), 'DOCHEAD properties');
  const { client, updateTime, version, ...retained } = properties;
  if (header.type !== 'DOCHEAD' || properties.uuid !== p.document_id ||
      stableValue({ header, properties: retained }, true) !== stableValue(p.source_head, true))
    throw new Error('Replacement source differs from the backed-up page (DOCHEAD)');
  if (bytesToHex(sha256(utf8ToBytes(source.slice(lineEnd + 1)))) !== p.source_body_sha256)
    throw new Error('Replacement source differs from the backed-up page (body SHA-256)');
  const current = await ctx.currentDocument();
  if (!ctx.isRunning() || ctx.getGeneration() !== epoch || stableValue(current) !== stableValue(before))
    throw new Error('Replacement target changed before the native write');
  return source;
}

export async function scopedComponentReplacement(ctx: RuntimeContext, p: Data): Promise<unknown> {
  const epoch = ctx.getGeneration();
  const { project_id, document_id, primitive_id, unique_id, designator, new_library_uuid, new_device_name } = p;
  if (typeof project_id !== 'string' || !project_id || typeof document_id !== 'string' || !document_id ||
      typeof primitive_id !== 'string' || !primitive_id || typeof unique_id !== 'string' || !unique_id ||
      typeof designator !== 'string' || !designator || typeof new_library_uuid !== 'string' || !new_library_uuid ||
      typeof new_device_name !== 'string' || !new_device_name)
    throw new Error('Replacement requires exact page, component and library identities');
  const before = await ctx.assertDocument(document_id);
  if (before?.type !== 1 || before.project_id !== project_id || !before.tab_id)
    throw new Error('Replacement target is not the requested active schematic');
  const schematic = await eda.dmt_Schematic.getCurrentSchematicInfo();
  const pages = schematic?.page?.filter(page => page.uuid === document_id) ?? [];
  if (!schematic?.name || schematic.parentProjectUuid !== project_id || pages.length !== 1 || !pages[0].name)
    throw new Error('Cannot verify the replacement source page identity');
  const original = await eda.sch_PrimitiveComponent.get(primitive_id);
  if (!original || original.getState_ComponentType() !== 'part' || original.getState_PrimitiveId() !== primitive_id ||
      original.getState_UniqueId() !== unique_id || original.getState_Designator() !== designator)
    throw new Error('Replacement instance identity changed before writing');
  await replacementSource(ctx, p, before, epoch);
  return await eda.sch_SourcePrimitiveComponent.replace({
    projectId: project_id,
    schematicName: schematic.name,
    pageName: pages[0].name,
    primitiveId: primitive_id,
    libraryUuid: new_library_uuid,
    name: new_device_name,
  });
}

export async function scopedReplacementStage(ctx: RuntimeContext, p: Data): Promise<unknown> {
  const epoch = ctx.getGeneration();
  const { phase, project_id, document_id, primitive_id, designator, unique_id, stage_id, stage_ref } = p;
  const required = [project_id, document_id, primitive_id, designator, unique_id];
  if (required.some(value => typeof value !== 'string' || !value) ||
      !['add', 'remove_original', 'transfer'].includes(String(phase)))
    throw new Error('Staged replacement requires an exact original instance and phase');
  const docId = document_id as string;
  const originalId = primitive_id as string;
  const before = await ctx.assertDocument(docId);
  const schema = await eda.dmt_Schematic.getCurrentSchematicInfo();
  const page = schema?.page?.find(row => row.uuid === docId);
  if (!schema?.name || schema.parentProjectUuid !== project_id || !page?.name)
    throw new Error('Cannot establish the staged replacement page identity');
  const identity = { projectId: project_id as string, schematicName: schema.name, pageName: page.name };
  const original = await eda.sch_PrimitiveComponent.get(originalId);
  if (phase !== 'transfer' && (!original || original.getState_ComponentType() !== 'part' ||
      original.getState_Designator() !== designator || original.getState_UniqueId() !== unique_id))
    throw new Error('Original replacement instance changed');
  if (phase === 'add') {
    const { new_library_uuid, new_device_name, x, y, rotation, mirror } = p;
    if (typeof new_library_uuid !== 'string' || !new_library_uuid || typeof new_device_name !== 'string' || !new_device_name ||
        typeof x !== 'number' || !Number.isFinite(x) || typeof y !== 'number' || !Number.isFinite(y) ||
        typeof rotation !== 'number' || !Number.isFinite(rotation) || typeof mirror !== 'boolean')
      throw new Error('Staged replacement requires the verified part and pose');
    if (!original || original.getState_X() !== x || original.getState_Y() !== y ||
        original.getState_Rotation() !== rotation || original.getState_Mirror() !== mirror)
      throw new Error('Original schematic pose changed');
    // Never change the original instance. Only a reviewed four-contact plan
    // can request the half turn on the newly staged symbol.
    const halfTurn = p.switch_half_turn;
    if (halfTurn !== undefined && (halfTurn !== true || rotation !== 0 || mirror ||
        original.getState_SupplierId() !== 'C87494' || new_device_name !== '1TS026A-1400-0550-CT'))
      throw new Error('Unverified switch staging pose or identity');
    await replacementSource(ctx, p, before, epoch);
    return await eda.sch_SourcePrimitiveComponent.add({
      ...identity,
      libraryUuid: new_library_uuid,
      name: new_device_name,
      x,
      y,
      rotation: halfTurn === true ? 180 : rotation,
      mirror,
    });
  }
  if (typeof stage_id !== 'string' || stage_id === originalId || !stage_id || typeof stage_ref !== 'string' || !stage_ref || stage_ref === designator)
    throw new Error('Staged part identity is missing or conflicts with the original');
  const staged = await eda.sch_PrimitiveComponent.get(stage_id);
  if (!staged || staged.getState_ComponentType() !== 'part' || staged.getState_Designator() !== stage_ref)
    throw new Error('Staged schematic instance changed');
  if (phase === 'remove_original') {
    await replacementSource(ctx, p, before, epoch);
    return await eda.sch_SourcePrimitiveComponent.remove({ ...identity, primitiveId: originalId, withWires: false });
  }
  if (original || typeof p.add_into_bom !== 'boolean' || typeof p.add_into_pcb !== 'boolean')
    throw new Error('Identity transfer requires the original removed and the verified assembly flags');
  const current = await eda.sch_PrimitiveComponent.getAll();
  if (current.some(c => c.getState_Designator() === designator || c.getState_UniqueId() === unique_id))
    throw new Error('The original designator or unique ID is occupied');
  await replacementSource(ctx, p, before, epoch);
  const modified = await eda.sch_PrimitiveComponent.modify(stage_id, {
    designator: designator as string,
    uniqueId: unique_id as string,
    addIntoBom: p.add_into_bom,
    addIntoPcb: p.add_into_pcb,
  });
  const result = await eda.sch_PrimitiveComponent.get(stage_id);
  if (!modified || !result || result.getState_Designator() !== designator || result.getState_UniqueId() !== unique_id ||
      result.getState_AddIntoBom() !== p.add_into_bom || result.getState_AddIntoPcb() !== p.add_into_pcb)
    throw new Error('Staged replacement identity/assembly flags did not read back');
  return { ok: true, value: { primitiveId: stage_id, designator } };
}

export function wireSegments(value: unknown, nativeRead = false): WireSegment[] {
  if (!Array.isArray(value) || !value.length) throw new Error('Wire geometry requires nonempty finite paths');
  const paths: unknown[][] = Array.isArray(value[0]) ? value as unknown[][] : [value];
  const result: WireSegment[] = [];
  for (const path of paths) {
    if (!Array.isArray(path) || path.length < 4 || path.length % 2 || path.length > 20000
        || path.some(v => typeof v !== 'number' || !Number.isFinite(v))) throw new Error('Invalid wire geometry');
    // Current native getters flatten independent LINE records in groups of 4.
    const stride = nativeRead && !Array.isArray(value[0]) && path.length % 4 === 0 ? 4 : 2;
    for (let i = 0; i + 3 < path.length; i += stride) {
      const s = path.slice(i, i + 4) as WireSegment;
      if (Math.hypot(s[2] - s[0], s[3] - s[1]) > 1e-8) result.push(s);
    }
  }
  if (!result.length || result.length > 5000) throw new Error('Wire geometry has no bounded nonzero segments');
  return result;
}

export function sameWireCoverage(a: WireSegment[], b: WireSegment[]): boolean {
  const covers = (wanted: WireSegment, observed: WireSegment[]): boolean => {
    const [x, y, z, w] = wanted, dx = z - x, dy = w - y, length = Math.hypot(dx, dy), square = length * length;
    const intervals: number[][] = [];
    for (const [p, q, r, s] of observed) {
      if (Math.abs(dx * (q - y) - dy * (p - x)) / length > 1e-6 || Math.abs(dx * (s - y) - dy * (r - x)) / length > 1e-6) continue;
      const first = ((p - x) * dx + (q - y) * dy) / square, last = ((r - x) * dx + (s - y) * dy) / square;
      const lo = Math.max(0, Math.min(first, last)), hi = Math.min(1, Math.max(first, last));
      if (lo <= hi) intervals.push([lo, hi]);
    }
    intervals.sort((u, v) => u[0] - v[0]); let end = 0;
    for (const [lo, hi] of intervals) { if ((lo - end) * length > 1e-6) return false; end = Math.max(end, hi); }
    return (1 - end) * length <= 1e-6;
  };
  return a.every(s => covers(s, b)) && b.every(s => covers(s, a));
}

export async function scopedReplacementTails(ctx: RuntimeContext, p: Data): Promise<Data> {
  const epoch = ctx.getGeneration();
  if (typeof p.document_id !== 'string' || !p.document_id || typeof p.project_id !== 'string' || !p.project_id ||
      !Array.isArray(p.wire_updates) || !p.wire_updates.length || p.wire_updates.length > 256)
    throw new Error('Replacement tail edits require explicit document and wire identities');
  const before = await ctx.assertDocument(p.document_id);
  const groups = new Map<string, { old: WireSegment[]; planned: WireSegment[] }>();
  for (const item of p.wire_updates) {
    const wire = record(item, 'terminal-wire update');
    if (typeof wire.wire_id !== 'string' || !wire.wire_id || groups.has(wire.wire_id))
      throw new Error('Replacement terminal wires must have distinct identities');
    const old = wireSegments(wire.before), planned = wireSegments(wire.after);
    if (old.length !== planned.length) throw new Error('Replacement cannot add or remove wire spans');
    groups.set(wire.wire_id, { old, planned });
  }
  await replacementSource(ctx, p, before, epoch);
  const assertScope = async () => {
    if (!ctx.isRunning() || ctx.getGeneration() !== epoch || stableValue(await ctx.currentDocument()) !== stableValue(before))
      throw new Error('Replacement target changed while updating terminal LINE records');
  };
  const readWire = async (id: string) => {
    const wire = await eda.sch_PrimitiveWire.get(id);
    if (!wire || wire.getState_PrimitiveId() !== id) throw new Error('A scoped native wire is missing');
    return {
      net: wire.getState_Net(),
      line: wireSegments(wire.getState_Line(), true),
      style: [wire.getState_Color(), wire.getState_LineWidth(), wire.getState_LineType()],
    };
  };
  const originals = new Map<string, Awaited<ReturnType<typeof readWire>>>();
  for (const [id, group] of groups) {
    const original = await readWire(id);
    if (typeof original.net !== 'string' || !sameWireCoverage(original.line, group.old))
      throw new Error('Native wire baseline differs from the backed-up source');
    originals.set(id, original);
  }
  await replacementSource(ctx, p, before, epoch);
  for (const [id, group] of groups) {
    const original = originals.get(id)!;
    if (sameWireCoverage(group.old, group.planned)) continue;
    await assertScope();
    // The host can restore the old geometry when line and net are submitted
    // together. Verify geometry first, then restore the original name.
    await eda.sch_PrimitiveWire.modify(id, { line: group.planned });
    const geometry = await readWire(id);
    if (!sameWireCoverage(geometry.line, group.planned)) throw new Error('Terminal geometry was not confirmed');
    if (geometry.net !== original.net) {
      await assertScope();
      await eda.sch_PrimitiveWire.modify(id, { net: original.net });
    }
    const outcome = await readWire(id);
    if (!sameWireCoverage(outcome.line, group.planned) || outcome.net !== original.net ||
        stableValue(outcome.style) !== stableValue(original.style))
      throw new Error('Replacement terminal geometry, network or style differs after NET restoration');
  }
  await assertScope();
  return { ok: true, wires: groups.size };
}

export async function verifiedWirePatch(ctx: RuntimeContext, args: unknown[]): Promise<unknown> {
  const document = await ctx.currentDocument(), epoch = ctx.getGeneration();
  if (!document || Number(document.type) !== 1) throw new Error('Wire patch requires the active schematic page');
  const assertScope = async (): Promise<void> => {
    if (!ctx.isRunning() || epoch !== ctx.getGeneration() || stableValue(await ctx.currentDocument()) !== stableValue(document))
      throw new Error('Wire patch document changed; no write retry');
  };
  const target = ctx.decode(args[0]) as any, patch = ctx.decode(args[1]) as Data;
  const id = typeof target === 'string' ? target : target?.getState_PrimitiveId?.();
  const fieldMap: Record<string, string> = { line: 'Line', net: 'Net', color: 'Color', lineWidth: 'LineWidth', lineType: 'LineType' };
  if (typeof id !== 'string' || !id || id.length > 128 || !patch || typeof patch !== 'object' || Array.isArray(patch)
      || Object.keys(patch).some(key => !Object.hasOwn(fieldMap, key))) throw new Error('Unsupported wire patch');
  if ('net' in patch && typeof patch.net !== 'string') throw new Error('Wire net must be text');
  const original: any = await ctx.host.sch_PrimitiveWire.get(id);
  if (!original || original.getState_PrimitiveId() !== id) throw new Error(`Wire ${id} is absent before modification; no write started`);
  const before: Data = {};
  for (const [key, field] of Object.entries(fieldMap)) {
    if (typeof original[`getState_${field}`] !== 'function') throw new Error(`Wire getter unavailable: ${field}`);
    before[key] = original[`getState_${field}`]();
  }
  const wanted = 'line' in patch ? wireSegments(patch.line) : wireSegments(before.line, true);
  const full: Data = { ...before, ...patch, line: wanted.map(s => [...s]) };
  await assertScope();
  // Populate every native wire field, then independently read the actual
  // stored object. A returned DTO alone did not prove existence on 4.1.99.
  await ctx.host.sch_PrimitiveWire.modify(id, full);
  await assertScope();
  const fresh: any = await ctx.host.sch_PrimitiveWire.get(id);
  if (!fresh || fresh.getState_PrimitiveId() !== id)
    throw new Error(`Wire ${id} missing after one modification; inspect native source before further writes; no retry`);
  if (!sameWireCoverage(wanted, wireSegments(fresh.getState_Line(), true)))
    throw new Error(`Wire ${id} geometry differs after one modification; no retry`);
  for (const [key, field] of Object.entries(fieldMap)) if (key !== 'line') {
    const actual = fresh[`getState_${field}`](), expected = full[key];
    if (stableValue(actual ?? null) !== stableValue(expected ?? null)) throw new Error(`Wire ${id} ${key} differs after modification; no retry`);
  }
  return fresh;
}

export function schematicFlagRecords(source: string, documentId: string): Map<string, { header: Data; properties: Data }> {
  const rows = nativeObjectRecords(source);
  const heads = rows.filter(row => row.header.type === 'DOCHEAD');
  if (!heads.length || heads.some(row => row.props?.docType !== 'SCH_PAGE' || row.props.uuid !== documentId))
    throw new Error('Native schematic source identity differs during component flag verification');
  const active = new Map<string, { header: Data; properties: Data }>();
  for (const row of rows) {
    const { ticket, ...header } = row.header;
    if (header.type === 'DOCHEAD') continue;
    const key = `${header.type}:${String(header.id ?? '')}`;
    if (row.props) active.set(key, { header, properties: row.props }); else active.delete(key);
  }
  return active;
}

// Public setter names double as readback keys. Only these states are writable.
const poseStates = ['X', 'Y', 'Rotation', 'Mirror'];
const partStates = [
  'Designator', 'Name', 'UniqueId', 'Manufacturer', 'ManufacturerId',
  'Supplier', 'SupplierId', 'OtherProperty', 'AddIntoBom', 'AddIntoPcb',
];
const componentFields = Object.fromEntries(
  [...poseStates, ...partStates].map(state => [state[0].toLowerCase() + state.slice(1), state]),
);

export async function preservingComponentPatch(
  ctx: RuntimeContext,
  args: unknown[],
  netPortGeometry: boolean | 'netflag' = false,
): Promise<unknown> {
  const epoch = ctx.getGeneration();
  const document = await ctx.currentDocument();
  if (!document) throw new Error('A component patch requires an active document');
  const assertScope = async (): Promise<void> => {
    if (!ctx.isRunning() || epoch !== ctx.getGeneration()) throw new Error('EXIAOR stopped during component verification; no write retry');
    if (stableValue(await ctx.currentDocument()) !== stableValue(document))
      throw new Error('Component patch target document changed; no write retry');
  };
  const target = ctx.decode(args[0]) as any;
  const id = typeof target === 'string' ? target : target?.getState_PrimitiveId?.();
  const patch = ctx.decode(args[1]) as Data;
  const fieldMap = componentFields;
  if (!id || !patch || Array.isArray(patch) || typeof patch !== 'object' || Object.keys(patch).some(k => !Object.hasOwn(fieldMap, k)))
    throw new Error('Unsupported component patch fields');
  const original: any = await ctx.host.sch_PrimitiveComponent.get(id);
  if (!original || original.getState_ComponentType() !== (netPortGeometry === 'netflag' ? 'netflag' : netPortGeometry ? 'netport' : 'part'))
    throw new Error('Component patches require an ordinary part; use explicit net-label tools for markers');
  if (netPortGeometry && Object.keys(patch).some(key => !['x', 'y', 'rotation'].includes(key)))
    throw new Error('Port geometry only accepts x/y/rotation');
  const operations = Object.entries(patch).filter(([, v]) => v !== undefined);
  const assemblyFlags = operations.filter(([key]) => key === 'addIntoBom' || key === 'addIntoPcb');
  const metadata = [
    'ComponentType', 'Component', 'Symbol', 'Footprint', 'SubPartName', ...partStates, 'Net',
  ];
  if (assemblyFlags.length > 0 && assemblyFlags.length === operations.length) metadata.push(...poseStates);
  const read = async (obj: any): Promise<Data> => {
    const values: Data = {};
    for (const key of metadata) {
      const getter = obj[`getState_${key}`];
      if (typeof getter !== 'function') throw new Error(`Cannot verify component metadata: ${key}`);
      values[key] = await ctx.encode(getter.call(obj));
    }
    return values;
  };
  const before = await read(original);
  let portNameId: string | null = null;
  if (netPortGeometry) {
    const names = (await ctx.host.sch_PrimitiveAttribute.getAll(id) as any[]).filter(a => a.getState_Key() === 'Name');
    if (names.length !== 1 || names[0].getState_Value() !== before.Net) throw new Error('Cannot capture the port Name/Net binding');
    portNameId = names[0].getState_PrimitiveId();
  }
  const expectedId = original.getState_PrimitiveId();
  for (const [key, value] of operations) {
    if (['x', 'y', 'rotation'].includes(key) && (typeof value !== 'number' || !Number.isFinite(value))) throw new Error(`Invalid component ${key}`);
    if (['mirror', 'addIntoBom', 'addIntoPcb'].includes(key) && typeof value !== 'boolean') throw new Error(`Invalid component ${key}`);
    if (typeof original[`setState_${fieldMap[key]}`] !== 'function') throw new Error(`Public component setter is unavailable: ${key}`);
  }
  // Current 4.1.99 rebuilds Name/Designator attributes even for metadata-only
  // done(). Capture their actual layout independently before that single write.
  const preserveLabels = !netPortGeometry && operations.length > 0 &&
    operations.every(([key]) => !['x', 'y', 'rotation', 'mirror'].includes(key));
  const labelPose = ['X', 'Y', 'Rotation', 'AlignMode'];
  const labels = new Map<string, Data | null>();
  const labelState = async (attribute: any): Promise<Data> => {
    const value = await ctx.encode(attribute) as Data;
    const { $handle, ...state } = value;
    return state;
  };
  const requested = new Set(operations.map(([key]) => fieldMap[key]));
  const optionalIdentity = new Set(['Manufacturer', 'ManufacturerId', 'Supplier', 'SupplierId']);
  // Current host 4.1.71 materializes absent descriptive fields as empty text.
  // A marker has no manufacturing reference or Unique ID. Normalize absence
  // only; real populated identities and electrical bindings remain strict.
  if (netPortGeometry) { optionalIdentity.add('Designator'); optionalIdentity.add('UniqueId'); }
  const comparable = (key: string, value: unknown): string => {
    if (optionalIdentity.has(key) && (value === null || value === undefined || value === '')) return 'optional-text-absent';
    return stableValue(value);
  };
  const sample = async (): Promise<{ fresh: any; unexpected: string[] }> => {
    await assertScope();
    const fresh: any = await ctx.host.sch_PrimitiveComponent.get(id);
    if (!fresh) throw new Error('Component vanished after patch; inspect the backup');
    if (fresh.getState_PrimitiveId() !== expectedId) throw new Error('Component identity changed during verification; no write retry');
    const after = await read(fresh);
    await assertScope();
    for (const [key, value] of assemblyFlags) {
      if (after[fieldMap[key]] !== value)
        throw new Error(`Component ${key} readback differs from the requested flag; no write retry`);
    }
    return { fresh, unexpected: metadata.filter(key => !requested.has(key) && comparable(key, before[key]) !== comparable(key, after[key])) };
  };
  // A single existing flag can be edited as its own hidden source attribute.
  // This avoids rebuilding visible labels whose stored rotation/align are null.
  if (assemblyFlags.length === 1 && operations.length === 1 && document.type === 1 && typeof document.id === 'string') {
    const [key, value] = assemblyFlags[0], current = before[fieldMap[key]];
    const source = await eda.sys_FileManager?.getDocumentSource?.();
    if (typeof current === 'boolean' && typeof source === 'string' && source.length > 0 && source.length <= 4 * 1024 * 1024) {
      const old = schematicFlagRecords(source, document.id);
      const attrKey = key === 'addIntoBom' ? 'Add into BOM' : 'Convert to PCB';
      const flags = [...old].filter(([, row]) => row.header.type === 'ATTR' && row.properties.parentId === id && row.properties.key === attrKey);
      const flag = flags.length === 1 ? flags[0][1] : undefined;
      const props = flag?.properties;
      const attributeId = flag?.header.id;
      const stored = current ? 'yes' : 'no', wanted = value ? 'yes' : 'no';
      if (flag && typeof attributeId === 'string' && props?.value === stored && props.x === null && props.y === null &&
         [props.keyVisible, props.valueVisible].every(v => v === null || v === false)) {
        const native: any = await ctx.host.sch_PrimitiveAttribute.get(attributeId);
        if (native?.getState_PrimitiveId() !== attributeId || native.getState_ParentPrimitiveId() !== id ||
           native.getState_Key() !== attrKey || native.getState_Value() !== stored)
          throw new Error('Native assembly attribute and active source differ; no write attempted');
        const readLabels = async () => {
          const states = await Promise.all((await ctx.host.sch_PrimitiveAttribute.getAll(id) as any[])
            .filter(a => ['Name', 'Designator'].includes(a.getState_Key())).map(labelState));
          return states.sort((a, b) => String(a.PrimitiveId).localeCompare(String(b.PrimitiveId)));
        };
        const priorLabels = await readLabels();
        await assertScope();
        if (wanted !== stored) await eda.sch_PrimitiveAttribute.modify(attributeId, { value: wanted });
        const { fresh, unexpected } = await sample();
        const freshLabels = await readLabels();
        const updated = await eda.sys_FileManager.getDocumentSource();
        await assertScope();
        if (!updated || unexpected.length || stableValue(freshLabels) !== stableValue(priorLabels))
          throw new Error('Assembly attribute write changed protected component metadata or labels; no write retry');
        const after = schematicFlagRecords(updated, document.id);
        old.set(flags[0][0], { header: flag.header, properties: { ...props, value: wanted } });
        if (after.size !== old.size || [...old].some(([identity, rec]) => stableValue(rec) !== stableValue(after.get(identity))))
          throw new Error('Schematic source changed beyond the requested assembly attribute value; no write retry');
        return fresh;
      }
    }
  }
  if (preserveLabels) {
    for (const attribute of await ctx.host.sch_PrimitiveAttribute.getAll(id) as any[]) {
      if (!['Name', 'Designator'].includes(attribute.getState_Key())) continue;
      const state = await labelState(attribute);
      const attributeId = state.PrimitiveId;
      if (state.ParentPrimitiveId !== id || typeof attributeId !== 'string' || !attributeId || labels.has(attributeId))
        throw new Error('Cannot confirm component label identity; no write attempted');
      const visibility = [state.KeyVisible, state.ValueVisible];
      let hidden = visibility.every(value => value === false);
      if (!hidden && !visibility.includes(true)) {
        if (visibility.some(value => value != null && value !== false))
          throw new Error('Cannot determine component label visibility; no write attempted');
        await assertScope();
        const bounds = await eda.sch_Primitive?.getPrimitivesBBox?.([attributeId]);
        if (!bounds || ![bounds.minX, bounds.minY, bounds.maxX, bounds.maxY].every(Number.isFinite))
          throw new Error('Cannot measure component label visibility; no write attempted');
        // 4.1.126 reports an all-zero box for U10's legacy hidden Name.
        hidden = bounds.minX === 0 && bounds.minY === 0 && bounds.maxX === 0 && bounds.maxY === 0;
        if (!hidden && !(bounds.minX < bounds.maxX && bounds.minY < bounds.maxY))
          throw new Error('Cannot determine component label visibility from its bounds; no write attempted');
      }
      if (!hidden && (!['X', 'Y', 'Rotation'].every(key => typeof state[key] === 'number' && Number.isFinite(state[key])) || !('AlignMode' in state)))
        throw new Error('Cannot capture visible component label layout; no write attempted');
      labels.set(attributeId, hidden ? null : state);
    }
  }
  const finish = async (fresh: any): Promise<unknown> => {
    for (const [attributeId, beforeLabel] of labels) {
      if (!beforeLabel) continue;
      await assertScope();
      const attribute = await ctx.host.sch_PrimitiveAttribute.get(attributeId);
      if (!attribute) throw new Error('Visible component label vanished; no write retry');
      const afterLabel = await labelState(attribute);
      const expected = { ...beforeLabel };
      const valueKey = beforeLabel.Key === 'Name' ? 'name' : 'designator';
      if (Object.hasOwn(patch, valueKey)) expected.Value = patch[valueKey];
      const drift = Object.keys({ ...expected, ...afterLabel }).filter(key =>
        !labelPose.includes(key) && stableValue(expected[key]) !== stableValue(afterLabel[key]));
      if (drift.length) throw new Error(`Component label changed beyond its layout: ${drift.join(', ')}; no repair attempted`);
      if (!labelPose.some(key => stableValue(beforeLabel[key]) !== stableValue(afterLabel[key]))) continue;
      await assertScope();
      await ctx.host.sch_PrimitiveAttribute.modify(attributeId, {
        x: beforeLabel.X, y: beforeLabel.Y, rotation: beforeLabel.Rotation, alignMode: beforeLabel.AlignMode,
      } as any);
      await assertScope();
      const verified = await ctx.host.sch_PrimitiveAttribute.get(attributeId);
      if (!verified || stableValue(await labelState(verified)) !== stableValue(expected))
        throw new Error('Component label layout did not verify after one repair; no write retry');
    }
    return fresh;
  };
  // Native modify() on V3 can clear inherited values for omitted fields. Public
  // setters operate on the populated object and change only requested fields.
  await assertScope();
  const pending = original.toAsync();
  // V3's component wrapper does not populate the pending net field. A geometry
  // commit otherwise clears a marker's Name/Net even when Net was not edited.
  if (netPortGeometry) {
    if (typeof pending.setState_Net !== 'function') throw new Error('Port net-preserving setter unavailable');
    pending.setState_Net(before.Net);
  }
  for (const [key, value] of operations) pending[`setState_${fieldMap[key]}`](value);
  await pending.done();
  if (netPortGeometry) {
    await assertScope();
    const committed: any = await ctx.host.sch_PrimitiveComponent.get(id);
    // Observed V3 ignores setState_Net during done(). Its real net binding is
    // the Name attribute. Repair only the proven empty-name side effect, once;
    // never overwrite an unexpected nonempty net or retry the geometry commit.
    if (committed.getState_Net() === '' && typeof before.Net === 'string' && before.Net !== '') {
      const name: any = await ctx.host.sch_PrimitiveAttribute.get(portNameId!);
      if (name.getState_Key() !== 'Name' || name.getState_ParentPrimitiveId() !== id || ![null, undefined, ''].includes(name.getState_Value()))
        throw new Error('Port Name binding changed after geometry; no repair attempted');
      await assertScope();
      await ctx.host.sch_PrimitiveAttribute.modify(portNameId!, { value: before.Net });
    }
  }
  let result = await sample();
  if (!result.unexpected.length) return await finish(result.fresh);
  const initialUnexpected = result.unexpected;
  let consecutiveMatches = 0;
  // The first wrapper can precede inherited-attribute materialization. Re-read
  // at most three times, requiring two consecutive exact preserved snapshots.
  // No timer: background Chromium throttles even short timers to ~60 seconds.
  // Each awaited native read yields to the host; no setter/done is repeated.
  for (let attempt = 0; attempt < 3; attempt++) {
    await Promise.resolve();
    result = await sample();
    consecutiveMatches = result.unexpected.length ? 0 : consecutiveMatches + 1;
    if (consecutiveMatches === 2) return await finish(result.fresh);
  }
  throw new Error(`Component patch changed unrequested metadata or did not stabilize: ${(result.unexpected.length ? result.unexpected : initialUnexpected).join(', ')}; no write retry`);
}

export async function preservingNetPortGeometry(ctx: RuntimeContext, p: Data, markerType = 'netport'): Promise<unknown> {
  const id = String(p.primitive_id); const patch = p.pose as Data;
  const component: any = await ctx.host.sch_PrimitiveComponent.get(id);
  if (!['netport', 'netflag'].includes(markerType) || !component || component.getState_ComponentType() !== markerType)
    throw new Error('Select an existing matching network marker');
  if (!patch || Object.keys(patch).some(k => !['x', 'y', 'rotation'].includes(k))
      || Object.values(patch).some(v => typeof v !== 'number' || !Number.isFinite(v)))
    throw new Error('Port pose requires finite x/y/rotation only');
  const pins = await ctx.host.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id) as any[];
  if (pins.length !== 1) throw new Error('Net port must have exactly one measured electrical pin');
  const sample = (pin: any) => Object.fromEntries(
    ['X', 'Y', 'PinNumber', 'PinName', 'PinLength', 'PinShape', 'NoConnected'].map(k => [k, pin[`getState_${k}`]()]),
  );
  const before = sample(pins[0]);
  const x = component.getState_X(), y = component.getState_Y();
  const angle = (Number(patch.rotation ?? component.getState_Rotation()) - component.getState_Rotation()) * Math.PI / 180;
  const px = Number(before.X) - x, py = Number(before.Y) - y;
  const nx = Number(patch.x ?? x) + px * Math.cos(angle) - py * Math.sin(angle);
  const ny = Number(patch.y ?? y) + px * Math.sin(angle) + py * Math.cos(angle);
  if (Math.hypot(nx - Number(before.X), ny - Number(before.Y)) > 1e-6) throw new Error('Port geometry would move the electrical anchor');
  const result = await preservingComponentPatch(ctx, [id, patch], markerType === 'netflag' ? 'netflag' : true);
  const positioned: any = await ctx.host.sch_PrimitiveComponent.get(id);
  for (const [key, wanted] of Object.entries(patch)) {
    const field = key === 'rotation' ? 'Rotation' : key.toUpperCase();
    const actual = positioned[`getState_${field}`]();
    const delta = key === 'rotation' ? ((actual - Number(wanted)) % 360 + 540) % 360 - 180 : actual - Number(wanted);
    if (!Number.isFinite(actual) || Math.abs(delta) > 1e-6) throw new Error('Network marker pose did not verify; no write retry');
  }
  const fresh = await ctx.host.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id) as any[];
  if (fresh.length !== 1) throw new Error('Port pin count changed; no write retry');
  const after = sample(fresh[0]);
  if (Math.hypot(Number(after.X) - Number(before.X), Number(after.Y) - Number(before.Y)) > 1e-6 ||
     Object.keys(before).some(k => !['X', 'Y'].includes(k) && stableValue(before[k]) !== stableValue(after[k])))
    throw new Error('Port pin geometry or identity changed; no write retry');
  return result;
}

export async function setPinNoConnect(ctx: RuntimeContext, p: Data): Promise<unknown> {
  const epoch = ctx.getGeneration();
  const guarded = p.source_body_sha256 !== undefined;
  const target = guarded ? await ctx.assertDocument(p.document_id) : null;
  if (guarded) {
    const component = await eda.sch_PrimitiveComponent.get(String(p.component_id));
    if (!component || component.getState_PrimitiveId() !== p.component_id ||
        component.getState_ComponentType() !== 'part' || component.getState_UniqueId() !== p.unique_id ||
        component.getState_Designator() !== p.designator || p.value !== true || p.previous !== false ||
        typeof p.expected_pin_id !== 'string')
      throw new Error('NC restoration requires the exact replacement instance and an originally marked pin');
  }
  const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(String(p.component_id)) ?? [];
  const selected = pins.filter(value => value.getState_PinNumber() === String(p.pin_number));
  const [pin] = selected;
  const near = (a: number, b: unknown) => typeof b === 'number' && Number.isFinite(a) && Number.isFinite(b) && Math.abs(a - b) <= 1e-6;
  if (selected.length !== 1 || !near(pin.getState_X(), p.x) || !near(pin.getState_Y(), p.y) ||
      guarded && (pin.getState_PrimitiveId() !== p.expected_pin_id || pin.getState_NoConnected() !== p.previous))
    throw new Error('Pin identity, geometry or NC state changed');
  if (guarded) await replacementSource(ctx, p, target, epoch);
  pin.toAsync().setState_NoConnected(Boolean(p.value));
  await pin.done();
  const fresh = (await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(String(p.component_id)) ?? [])
    .find(value => value.getState_PinNumber() === String(p.pin_number));
  if (!fresh || fresh.getState_PrimitiveId() !== pin.getState_PrimitiveId() ||
      fresh.getState_NoConnected() !== Boolean(p.value) || !near(fresh.getState_X(), p.x) || !near(fresh.getState_Y(), p.y)) {
    throw new Error('Host did not preserve pin geometry and NC state');
  }
  if (guarded && stableValue(await ctx.currentDocument()) !== stableValue(target))
    throw new Error('Replacement document changed during the NC write');
  return await ctx.encode(fresh);
}
