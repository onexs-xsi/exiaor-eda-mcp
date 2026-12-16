/* Active tab only. No navigation, document mutation or persistent event listener. */
import type { Data, Request, RuntimeContext } from './context';

function ids(value: unknown): string[] {
  if (!Array.isArray(value) || value.length > 20000 || value.some(id =>
    typeof id !== 'string' || !id.trim() || id.length > 512) || new Set(value).size !== value.length) {
    throw Error('Invalid or ambiguous primitive selection');
  }
  return [...value].sort();
}

const same = (a: string[], b: string[]) => a.length === b.length && a.every((id, i) => id === b[i]);

function describe(item: unknown) {
  const data: Data = {};
  if (typeof item !== 'object' || !item) return data;
  for (const key of ['PrimitiveId', 'PrimitiveType', 'ComponentType', 'Designator', 'Net', 'X', 'Y', 'Rotation']) {
    const getter = (item as Data)['getState_' + key];
    if (typeof getter !== 'function') continue;
    try {
      const value = getter.call(item);
      if (typeof value === 'number' && Number.isFinite(value)) data[key] = value;
      if (typeof value === 'string' && value.length <= 512) data[key] = value;
    } catch { /* A host primitive need not expose every optional property. */ }
  }
  return data;
}

export async function selection(ctx: RuntimeContext, request: Request) {
  const p = request.parameters;
  const doc = await ctx.assertDocument(p.document_id);
  if (!doc || !doc.tab_id || doc.project_id !== p.project_id || (doc.type !== 1 && doc.type !== 3))
    throw Error('Expected an active schematic or PCB in the specified project');
  const check = async () => {
    const active = await ctx.assertDocument(p.document_id);
    if (!active || active.tab_id !== doc.tab_id || active.project_id !== doc.project_id || active.type !== doc.type)
      throw Error('Active tab changed during selection');
  };
  const prefix = (doc.type === 1 ? 'sch' : 'pcb') + '_SelectControl.';
  const read = async () => ids(await ctx.invoke(prefix + 'getAllSelectedPrimitives_PrimitiveId'));
  const before = await read();
  await check();
  if (request.action === 'selection.read') {
    const result: Data = { document: doc, count: before.length, primitive_ids: before,
      coordinate_unit: doc.type === 1 ? '10mil' : 'mil' };
    if (p.details && before.length > 0 && before.length <= 200) {
      const raw = await ctx.invoke(prefix + 'getAllSelectedPrimitives');
      const items = Array.isArray(raw) ? raw.map(describe) : [];
      const keys = items.map(item => item.PrimitiveId);
      if (keys.every(key => typeof key === 'string') && same(keys.sort() as string[], before)) result.items = items;
      else result.details_unavailable = true;
    } else if (p.details && before.length > 200) result.details_unavailable = true;
    if (p.mouse) {
      await check();
      const point = await ctx.invoke(prefix + 'getCurrentMousePosition') as Data | undefined;
      result.mouse = point && Number.isFinite(point.x) && Number.isFinite(point.y) ? { x: point.x, y: point.y } : null;
    }
    if (!same(before, await read())) throw Error('Selection changed during read. Read the active tab again.');
    await check();
    return result;
  }
  const target = ids(p.primitive_ids);
  if (!same(before, ids(p.expected_primitive_ids)))
    return { document: doc, state: 'blocked', reason: 'selection_changed', primitive_ids: before, dispatched: false };
  if (target.length > 1000 || (!target.length && p.zoom)) throw Error('Invalid replacement selection or zoom');
  let selected = before;
  const changed = !same(before, target);
  if (changed) {
    // Prove the entire replacement exists before disturbing the current selection.
    if (target.length) {
      const primitive = doc.type === 1 ? 'sch_Primitive.' : 'pcb_Primitive.';
      const found = await ctx.invoke(primitive + 'getPrimitivesByPrimitiveId', [target]);
      const existing = Array.isArray(found) ? found.map(item => describe(item).PrimitiveId) : [];
      await check();
      if (existing.some(id => typeof id !== 'string') || !same(existing.sort() as string[], target))
        return { document: doc, state: 'blocked', reason: 'unknown_primitive', dispatched: false };
    }
    const latest = await read();
    await check();
    if (!same(before, latest))
      return { document: doc, state: 'blocked', reason: 'selection_changed', primitive_ids: latest, dispatched: false };
    // JLCEDA 4.1 adds to the previous selection. Clear and verify before selecting.
    if (before.length) {
      await ctx.invoke(prefix + 'clearSelected');
      await check();
      selected = await read();
      await check();
      if (selected.length)
        return { document: doc, state: 'partial', reason: 'selection_not_empty', primitive_ids: selected,
          selected_verified: false, dispatched: true };
    }
    if (target.length) {
      await ctx.invoke(prefix + 'doSelectPrimitives', [target]);
      await check();
      selected = await read();
      await check();
    }
  }
  let zoomed: boolean | null = null;
  if (p.zoom && same(selected, target)) {
    zoomed = !!await ctx.invoke('dmt_EditorControl.zoomToSelectedPrimitives', [doc.tab_id]);
    await check();
    selected = await read();
    await check();
  }
  const verified = same(selected, target);
  return { document: doc, state: !verified ? 'verification_failed' : zoomed === false ? 'partial' : 'verified',
    selected_verified: verified, dispatched: changed || zoomed !== null, count: selected.length, primitive_ids: selected, zoomed };
}
