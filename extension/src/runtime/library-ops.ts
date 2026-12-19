/* Guarded personal/system library operations: symbols, footprints, devices, 3D models, merges, and editors. */
import { Data, RuntimeContext, objectData } from './context';

// Older saved plans keep their original ownership metadata.
const owners = ['exiaor-eda-mcp', 'OTool'];
function hasPlanMarker(description: unknown, plan: unknown): boolean {
  return typeof description === 'string' && owners.some(owner => description.includes(`${owner} plan ${plan}; source:`));
}

export async function libraryOperation(ctx: RuntimeContext, p: Data): Promise<unknown> {
  const mode = String(p.mode), kind = String(p.kind ?? '');
  if (mode === 'libraries') {
    return {
      personal_library: await eda.lib_LibrariesList.getPersonalLibraryUuid(),
      libraries: await eda.lib_LibrariesList.getAllLibrariesList(),
    };
  }
  if (mode === 'current') return await ctx.encode(await eda.dmt_SelectControl.getCurrentDocumentInfo());
  if (mode === 'restore') {
    if (typeof p.tab_id !== 'string' || !p.tab_id) throw new Error('A previous tab ID is required');
    const accepted = await eda.dmt_EditorControl.activateDocument(p.tab_id);
    return { accepted, current: await ctx.currentDocument() };
  }
  const modelId = (value: unknown): value is string => typeof value === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(value);
  const modelCanonical = (value: any): string => JSON.stringify(value, (_key, item) =>
    item && typeof item === 'object' && !Array.isArray(item)
      ? Object.fromEntries(Object.keys(item).sort().filter(k => k !== 'ordinal').map(k => [k, item[k]])) : item);
  if (kind === 'model3d') {
    if (!modelId(p.libraryUuid)) throw new Error('Explicit model library required');
    if (mode === 'get') {
      if (!modelId(p.uuid)) throw new Error('Explicit model UUID required');
      const value = objectData(await ctx.invoke('lib_3DModel.get', [p.uuid, p.libraryUuid]));
      if (value.uuid !== p.uuid || value.libraryUuid !== p.libraryUuid) throw new Error('Model identity mismatch');
      return await ctx.encode(value);
    }
    if (mode === 'search') {
      if (typeof p.query !== 'string' || p.query.length > 128 || !Number.isInteger(p.page) || Number(p.page) < 1 || Number(p.page) > 100)
        throw new Error('Bounded model search required');
      return await ctx.encode(await ctx.invoke('lib_3DModel.search', [p.query, p.libraryUuid, [], 100, p.page]));
    }
    if (mode === 'model_import') {
      if (typeof p.plan_id !== 'string' || !/^[a-f0-9]{32}$/.test(p.plan_id)
          || await eda.lib_LibrariesList.getPersonalLibraryUuid() !== p.libraryUuid
          || typeof p.filename !== 'string' || !/^[A-Za-z0-9_.-]+\.(zip|step|stp)$/i.test(p.filename)
          || typeof p.name !== 'string' || !p.name.trim() || p.name.length > 80
          || typeof p.base64 !== 'string' || p.base64.length < 100 || p.base64.length > 28 * 1024 * 1024
          || !/^[A-Za-z0-9+/]*={0,2}$/.test(p.base64)) throw new Error('Invalid guarded 3D import');
      const existing = await ctx.invoke('lib_3DModel.search', [p.name, p.libraryUuid, [], 100, 1]);
      if (!Array.isArray(existing) || existing.some((row: any) => String(row?.name ?? '').toLowerCase() === String(p.name).toLowerCase()))
        throw new Error('Model name already exists; inspect before importing');
      const binary = atob(p.base64);
      const bytes = Uint8Array.from(binary, char => char.charCodeAt(0));
      const zipped = p.filename.toLowerCase().endsWith('.zip');
      if (bytes.length < 4 || (zipped ? bytes[0] !== 0x50 || bytes[1] !== 0x4b : !binary.slice(0, 64).trimStart().startsWith('ISO-10303-21;')))
        throw new Error('Model file signature does not match its extension');
      // Native import selects its decoder from the browser File name.
      const file = new File([bytes], p.filename, { type: zipped ? 'application/zip' : 'model/step' });
      // invoke() decodes RPC JSON arguments. A locally constructed File has no
      // enumerable fields, so that path would turn it into {} before the host
      // sees the model bytes. Pass this host-native object directly.
      const created = await eda.lib_3DModel.create(p.libraryUuid, file, [], 'mm' as Parameters<typeof eda.lib_3DModel.create>[3]);
      if (!Array.isArray(created) || created.length !== 1 || !modelId(created[0]))
        throw new Error(`Model import returned no unique identity (${Array.isArray(created) ? `array:${created.length}` : typeof created}); inspect library before any retry`);
      return { uuid: created[0], libraryUuid: p.libraryUuid, kind: 'model3d' };
    }
    if (mode !== 'model_copy' || typeof p.plan_id !== 'string' || !/^[a-f0-9]{32}$/.test(p.plan_id)
        || await eda.lib_LibrariesList.getPersonalLibraryUuid() !== p.libraryUuid)
      throw new Error('Model copy requires a saved personal-library plan');
    const source = objectData(p.copy_from);
    if (Object.keys(source).sort().join(',') !== 'libraryUuid,uuid' || !modelId(source.uuid) || !modelId(source.libraryUuid)
        || typeof p.name !== 'string' || !p.name.trim() || p.name.length > 80
        || !Array.isArray(p.classification) || p.classification.length > 2
        || p.classification.some(v => typeof v !== 'string' || !v.trim() || v.length > 80))
      throw new Error('Invalid model copy specification');
    let complete = false;
    const seen = new Set<string>();
    for (let page = 1; page <= 10; page++) {
      const rows = await ctx.invoke('lib_3DModel.search', ['', p.libraryUuid, [], 100, page]);
      if (!Array.isArray(rows) || rows.length > 100) throw new Error('Cannot enumerate model destination');
      for (const row of rows) {
        const item = objectData(row);
        if (!modelId(item.uuid) || item.libraryUuid !== p.libraryUuid || seen.has(item.uuid) || typeof item.name !== 'string')
          throw new Error('Ambiguous model inventory');
        if (item.name.trim().toLowerCase() === p.name.trim().toLowerCase()) throw new Error('Model name already exists; inspect and replan using its reference');
        seen.add(item.uuid);
      }
      if (rows.length < 100) { complete = true; break; }
    }
    if (!complete) throw new Error('Model inventory limit reached');
    const before = await ctx.encode(await ctx.invoke('lib_3DModel.get', [source.uuid, source.libraryUuid]));
    if (modelCanonical(before) !== modelCanonical(p.expected)) throw new Error('Model changed since plan');
    const uuid = await ctx.invoke('lib_3DModel.copy', [source.uuid, source.libraryUuid, p.libraryUuid, p.classification, p.name]);
    if (!modelId(uuid) || seen.has(uuid) || uuid === source.uuid) throw new Error('Model copy returned no new identity; do not replay');
    return { uuid, libraryUuid: p.libraryUuid, kind: 'model3d' };
  }
  if (!['symbol', 'footprint', 'device'].includes(kind) || typeof p.libraryUuid !== 'string' || !p.libraryUuid)
    throw new Error('Explicit library UUID and symbol/footprint/device kind are required');
  const owner = { symbol: 'lib_Symbol', footprint: 'lib_Footprint', device: 'lib_Device' }[kind]!;
  const key = `${kind}:${p.libraryUuid}:${p.uuid}`;
  const tabs = async (): Promise<Data[]> => {
    const root = await eda.dmt_EditorControl.getSplitScreenTree();
    if (!root || typeof root !== 'object') throw new Error('Cannot inspect editor tabs');
    const result: Data[] = [];
    const visit = (value: unknown): void => {
      if (!value || typeof value !== 'object') return;
      if (Array.isArray(value)) { value.forEach(visit); return; }
      const row = value as Data;
      if (Array.isArray(row.tabs)) {
        for (const tab of row.tabs) {
          if (!tab || typeof tab.tabId !== 'string') throw new Error('Unknown editor tab shape');
          result.push(tab);
        }
      }
      for (const [name, child] of Object.entries(row)) if (!['tabs', 'data', 'icon', 'titleStyle', 'tabStyle'].includes(name)) visit(child);
    };
    visit(root);
    return result;
  };
  const get = async (): Promise<Data> => {
    if (typeof p.uuid !== 'string' || !p.uuid) throw new Error('An explicit library asset UUID is required');
    const value = objectData(await ctx.invoke(`${owner}.get`, [p.uuid, p.libraryUuid]));
    if (value.uuid !== p.uuid || value.libraryUuid !== p.libraryUuid) throw new Error('Library asset identity does not match');
    return value;
  };
  const assertEditor = async (): Promise<Data> => {
    const tab = ctx.libraryEditors.get(key);
    const current = objectData(await eda.dmt_SelectControl.getCurrentDocumentInfo());
    if (!tab || current.uuid !== p.uuid || current.tabId !== tab || Number(current.documentType) !== (kind === 'symbol' ? 2 : 4))
      throw new Error('The selected library editor is no longer active; no further write was made');
    return current;
  };
  if (mode === 'get') return await ctx.encode(await get());
  if (mode === 'source') {
    if (!['symbol', 'footprint'].includes(kind)) throw new Error('Source reads require symbol or footprint');
    await get();
    return await ctx.invoke(`${owner}.getDocumentSource`, [p.uuid, p.libraryUuid]);
  }
  if (mode === 'device_footprint_update' || mode === 'footprint_description_update') {
    const deviceMode = mode === 'device_footprint_update';
    const allowed = ['mode', 'kind', 'uuid', 'libraryUuid', 'plan_id', 'expected', 'description',
      ...(deviceMode ? ['footprint_ref', 'expected_footprint'] : [])];
    if (Object.keys(p).some(k => !allowed.includes(k))) throw new Error('Unsupported footprint update field');
    if (kind !== (deviceMode ? 'device' : 'footprint') || typeof p.plan_id !== 'string' || !/^[a-f0-9]{32}$/.test(p.plan_id)
        || await eda.lib_LibrariesList.getPersonalLibraryUuid() !== p.libraryUuid)
      throw new Error('Footprint update requires an exact saved personal-library plan');
    const validDescription = (v: unknown): v is string => typeof v === 'string' && v.length <= 255 && !/[\x00-\x1f\x7f]/.test(v);
    if ((!deviceMode || Object.hasOwn(p, 'description')) && !validDescription(p.description))
      throw new Error('Description must be a printable string up to 255 UTF-16 units');
    const current = await get();
    if (modelCanonical(await ctx.encode(current)) !== modelCanonical(p.expected)) throw new Error('Library asset changed since backup');
    if (!deviceMode) {
      if (modelCanonical(await ctx.encode(await get())) !== modelCanonical(p.expected)) throw new Error('Footprint changed before update');
      const accepted = await ctx.invoke('lib_Footprint.modify', [p.uuid, p.libraryUuid, current.name, current.classification, p.description, undefined, undefined]);
      if (accepted !== true) throw new Error('Footprint description update was not acknowledged; inspect without replay');
      return { accepted: true };
    }
    const ref = objectData(p.footprint_ref);
    if (Object.keys(ref).sort().join(',') !== 'libraryUuid,uuid' || !modelId(ref.uuid) || ref.libraryUuid !== p.libraryUuid)
      throw new Error('Footprint reference must be exact and in the same personal library');
    const checkFootprint = async (): Promise<Data> => {
      const target = objectData(await ctx.invoke('lib_Footprint.get', [ref.uuid, ref.libraryUuid]));
      if (target.uuid !== ref.uuid || target.libraryUuid !== ref.libraryUuid
          || modelCanonical(await ctx.encode(target)) !== modelCanonical(p.expected_footprint))
        throw new Error('Target footprint changed since backup');
      return target;
    };
    const target = await checkFootprint();
    const old = objectData(current.association), association: Data = {};
    for (const asset of ['symbol', 'model3D']) {
      const nested = objectData(old[asset]), flat = old[`${asset}Uuid`];
      if (nested.uuid && flat && nested.uuid !== flat) throw new Error('Ambiguous existing association');
      const uuid = nested.uuid ?? flat;
      if (uuid) {
        const libraryUuid = nested.libraryUuid ?? p.libraryUuid;
        if (!modelId(uuid) || !modelId(libraryUuid)) throw new Error('Invalid existing association');
        association[asset] = { uuid, libraryUuid };
      }
    }
    if (!association.symbol) throw new Error('Existing device symbol reference is required');
    association.footprint = ref;
    if (old.images !== undefined) association.images = old.images;
    // Getter typed fields may resolve expressions (Name/Designator) differently
    // from the stored raw attributes. Do not feed those resolved values back.
    const original = objectData(current.property), property: Data = { otherProperty: { ...objectData(original.otherProperty) } };
    const attrs = property.otherProperty as Data;
    attrs.Footprint = ref.uuid;
    attrs.FootprintName = JSON.stringify({ name: target.name, uuid: ref.uuid, source: '' });
    const description = Object.hasOwn(p, 'description') ? p.description : current.description;
    if (Object.hasOwn(p, 'description')) attrs.Description = description;
    await checkFootprint();
    if (modelCanonical(await ctx.encode(await get())) !== modelCanonical(p.expected)) throw new Error('Device changed before update');
    const accepted = await ctx.invoke('lib_Device.modify', [p.uuid, p.libraryUuid, current.name, current.classification, association, description, property]);
    if (accepted !== true) throw new Error('Device footprint update was not acknowledged; inspect without replay');
    return { accepted: true };
  }
  if (mode === 'device_delete') {
    if (kind !== 'device' || typeof p.plan_id !== 'string' || !/^[a-f0-9]{32}$/.test(p.plan_id)
        || typeof p.creation_plan_id !== 'string' || !/^[a-f0-9]{32}$/.test(p.creation_plan_id)
        || await eda.lib_LibrariesList.getPersonalLibraryUuid() !== p.libraryUuid)
      throw new Error('Exact deletion requires a recorded personal-library device plan');
    const current = await get();
    if (typeof p.name !== 'string' || !p.name.trim() || current.name !== p.name)
      throw new Error('Exact device name does not match');
    if (modelCanonical(await ctx.encode(current)) !== modelCanonical(p.expected)) throw new Error('Device changed since deletion backup');
    const props = objectData(objectData(current.property).otherProperty);
    const owner = 'exiaor-eda-mcp Plan' in props ? owners[0] : owners[1];
    if (props[`${owner} Origin`] !== 'custom-library' || props[`${owner} Plan`] !== p.creation_plan_id
        || typeof current.description !== 'string' || !current.description.includes(`${owner} plan ${p.creation_plan_id}; source:`))
      throw new Error('Device does not match its original creation marker');
    if (await ctx.invoke('lib_Device.delete', [p.uuid, p.libraryUuid]) !== true)
      throw new Error('Host did not acknowledge device deletion; inspect without replay');
    return { accepted: true };
  }
  if (mode === 'device_update') {
    if (kind !== 'device' || typeof p.plan_id !== 'string' || !/^[a-f0-9]{32}$/.test(p.plan_id)
        || await eda.lib_LibrariesList.getPersonalLibraryUuid() !== p.libraryUuid)
      throw new Error('Device update requires a saved personal-library plan');
    const current = await get();
    if (modelCanonical(await ctx.encode(current)) !== modelCanonical(p.expected)) throw new Error('Device changed since backup');
    const patch = objectData(p.properties);
    const allowed = ['Manufacturer', 'Manufacturer Part', 'Supplier', 'Supplier Part', 'Datasheet', '3D Model', '3D Model Title', '3D Model Transform'];
    if (!Object.keys(patch).length || Object.keys(patch).some(k => !allowed.includes(k))
        || Object.values(patch).some(v => typeof v !== 'string' || v.length > 255 || /[\x00-\x1f]/.test(v)))
      throw new Error('Unsupported device property patch');
    const oldAssociation = objectData(current.association), association: Data = {};
    for (const asset of ['symbol', 'footprint']) {
      const ref = objectData(oldAssociation[asset]);
      if (ref.uuid) association[asset] = { uuid: ref.uuid, libraryUuid: ref.libraryUuid };
    }
    if (p.model_ref) {
      const ref = objectData(p.model_ref);
      if (!modelId(ref.uuid) || !modelId(ref.libraryUuid) || patch['3D Model'] !== (ref.libraryUuid === p.libraryUuid ? ref.uuid : `${ref.uuid}|${ref.libraryUuid}`)
          || typeof patch['3D Model Title'] !== 'string' || typeof patch['3D Model Transform'] !== 'string')
        throw new Error('3D model must have an exact existing library reference');
      const transform = patch['3D Model Transform'].split(',').map(Number);
      if (transform.length !== 9 || transform.some(v => !Number.isFinite(v) || Math.abs(v) > 1e6)
          || transform[0] <= 0 || transform[1] <= 0 || transform[2] < 0) throw new Error('Invalid model transform');
      const model = objectData(await ctx.invoke('lib_3DModel.get', [ref.uuid, ref.libraryUuid]));
      if (model.uuid !== ref.uuid || model.libraryUuid !== ref.libraryUuid || model.name !== patch['3D Model Title'])
        throw new Error('Target model identity/name does not match');
      association.model3D = ref;
    } else if (Object.keys(patch).some(k => k.startsWith('3D Model'))) throw new Error('3D attributes require explicit model_ref');
    const original = objectData(current.property), property: Data = { otherProperty: { ...objectData(original.otherProperty), ...patch } };
    for (const [native, field] of [['Manufacturer', 'manufacturer'], ['Manufacturer Part', 'manufacturerId'], ['Supplier', 'supplier'], ['Supplier Part', 'supplierId']])
      if (Object.hasOwn(patch, native)) property[field] = patch[native];
    if (modelCanonical(await ctx.encode(await get())) !== modelCanonical(p.expected)) throw new Error('Device changed before update');
    const accepted = await ctx.invoke('lib_Device.modify', [p.uuid, p.libraryUuid, current.name, current.classification, association, current.description, property]);
    if (accepted !== true) throw new Error('Device update was not acknowledged; inspect before any new plan');
    return { accepted: true };
  }
  if (mode.startsWith('merge_')) {
    if (await eda.lib_LibrariesList.getPersonalLibraryUuid() !== p.libraryUuid)
      throw new Error('Category merge is restricted to the current personal library');
    const type = kind === 'symbol' ? '2' : kind === 'footprint' ? '4' : '3';
    const tree = await ctx.invoke('lib_Classification.getAllClassificationTree', [p.libraryUuid, type]);
    if (!Array.isArray(tree)) throw new Error('Invalid category tree');
    const enumerate = async (): Promise<Data[]> => {
      const assets: Data[] = [], seen = new Set<string>();
      for (let page = 1; page <= 100; page++) {
        const rows = await ctx.invoke(`${owner}.search`, ['', p.libraryUuid, [], ...(kind === 'footprint' ? [] : [undefined]), 100, page]);
        if (!Array.isArray(rows) || rows.length > 100) throw new Error('Invalid category inventory page');
        for (const row of rows) {
          const meta = objectData(row);
          if (typeof meta.uuid !== 'string' || !meta.uuid || meta.libraryUuid !== p.libraryUuid || seen.has(meta.uuid))
            throw new Error('Invalid or repeated asset in category inventory');
          seen.add(meta.uuid); assets.push(meta);
        }
        if (rows.length < 100) return assets;
      }
      throw new Error('Category inventory exceeds 100 pages');
    };
    if (mode === 'merge_snapshot') return await ctx.encode({ tree, assets: await enumerate() });
    if (typeof p.plan_id !== 'string' || !/^[a-f0-9]{32}$/.test(p.plan_id)) throw new Error('A recorded merge plan is required');
    const canonical = (value: any): string => JSON.stringify(value, (_key, item) =>
      item && typeof item === 'object' && !Array.isArray(item)
        ? Object.fromEntries(Object.keys(item).sort().filter(k => k !== 'ordinal').map(k => [k, item[k]])) : item);
    if (mode === 'merge_classify' || mode === 'merge_restore_name') {
      const current = await get();
      // Compare the same wire representation used for the persisted backup:
      // native optional fields can be undefined, while encode sends null.
      if (canonical(await ctx.encode(current)) !== canonical(p.expected)) throw new Error('Asset changed since merge backup');
      const index = objectData(p.classification);
      const root = tree.find(r => r.uuid === index.primaryClassificationUuid);
      if (index.libraryUuid !== p.libraryUuid || index.libraryType !== type || !root
          || index.secondaryClassificationUuid && !(root.children ?? []).some((r: Data) => r.uuid === index.secondaryClassificationUuid))
        throw new Error('Merge destination category does not exist in this library/type');
      if (typeof current.name !== 'string' || !current.name) throw new Error('Original asset name is required');
      let preservedName: string = current.name;
      if (p.preserved_name !== undefined) {
        if (typeof p.preserved_name !== 'string' || p.preserved_name.toLowerCase() !== preservedName.toLowerCase())
          throw new Error('Backed-up native display name must match the original name except casing');
        preservedName = String(p.preserved_name);
      }
      if (mode === 'merge_restore_name') {
        if (typeof p.restored_name !== 'string' || !p.restored_name
            || p.restored_name.toLowerCase() !== preservedName.toLowerCase()
            || canonical(await ctx.encode(current.classification)) !== canonical(index))
          throw new Error('Only recorded name casing can be restored, without changing category');
        preservedName = p.restored_name;
      }
      // V3 footprint.modify can fall back to a lowercased search title when
      // footprintName is omitted. Always provide the exact backed-up name.
      if (await ctx.invoke(`${owner}.modify`, [p.uuid, p.libraryUuid, preservedName, index]) !== true)
        throw new Error('Host did not acknowledge category migration; do not replay');
      return await ctx.encode(await get());
    }
    if (mode === 'merge_create') {
      if (typeof p.name !== 'string' || !p.name.trim() || p.name.length > 128) throw new Error('Invalid category name');
      const parent = p.parent ? tree.find(r => r.uuid === p.parent) : undefined;
      if (p.parent && !parent) throw new Error('Category parent no longer exists');
      const siblings = parent ? parent.children ?? [] : tree;
      if (siblings.some((r: Data) => r.name === p.name)) throw new Error('Destination category already exists; replan');
      const index = objectData(await ctx.invoke(p.parent ? 'lib_Classification.createSecondary' : 'lib_Classification.createPrimary',
        p.parent ? [p.libraryUuid, type, p.parent, p.name] : [p.libraryUuid, type, p.name]));
      const uuid = index[p.parent ? 'secondaryClassificationUuid' : 'primaryClassificationUuid'];
      if (typeof uuid !== 'string' || !uuid) throw new Error('No category UUID returned; do not replay');
      return { uuid, name: p.name, children: [] };
    }
    if (mode === 'merge_delete_empty') {
      const parent = p.parent ? tree.find(r => r.uuid === p.parent) : undefined;
      if (p.parent && !parent) throw new Error('Source category parent is missing');
      const node = (parent ? parent.children ?? [] : tree).find((r: Data) => r.uuid === p.uuid && r.name === p.name);
      if (!node || (node.children ?? []).length) throw new Error('Source category changed or still has children');
      const assets = await enumerate();
      if (assets.some(r => p.parent ? objectData(r.classification).secondaryClassificationUuid === p.uuid
        : objectData(r.classification).primaryClassificationUuid === p.uuid)) throw new Error('Source category is not empty');
      if (await ctx.invoke('lib_Classification.deleteByUuid', [p.libraryUuid, p.uuid]) !== true)
        throw new Error('Host did not acknowledge empty category removal; do not replay');
      const after = await ctx.invoke('lib_Classification.getAllClassificationTree', [p.libraryUuid, type]);
      if (!Array.isArray(after) || after.some(r => r.uuid === p.uuid || (r.children ?? []).some((c: Data) => c.uuid === p.uuid)))
        throw new Error('Category removal was not verified');
      return { deleted: true };
    }
    throw new Error('Unsupported category merge operation');
  }
  if (mode === 'exists') {
    if (typeof p.uuid !== 'string' || !p.uuid) throw new Error('An explicit library asset UUID is required');
    let value: unknown;
    try {
      value = await ctx.invoke(`${owner}.get`, [p.uuid, p.libraryUuid]);
    } catch {
      // V3 throws for some deleted symbols. The exception proves no absence:
      // independently establish access and exhaust a bounded exact-kind list.
      const personal = await eda.lib_LibrariesList.getPersonalLibraryUuid();
      if (personal !== p.libraryUuid) {
        const libraries = await eda.lib_LibrariesList.getAllLibrariesList();
        if (!Array.isArray(libraries) || libraries.length > 1000
            || libraries.some(row => typeof objectData(row).uuid !== 'string' || !objectData(row).uuid)
            || !libraries.some(row => objectData(row).uuid === p.libraryUuid))
          throw new Error('Library access is unverified after the existence getter failed');
      }
      const seen = new Set<string>();
      for (let page = 1; page <= 10; page++) {
        const args = ['', p.libraryUuid, [], ...(kind === 'footprint' ? [] : [undefined]), 100, page];
        const rows = await ctx.invoke(`${owner}.search`, args);
        if (!Array.isArray(rows) || rows.length > 100) throw new Error('Library existence enumeration returned an invalid page');
        for (const row of rows) {
          const meta = objectData(row), uuid = meta.uuid;
          if (typeof uuid !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(uuid)
              || meta.libraryUuid !== p.libraryUuid || seen.has(uuid))
            throw new Error('Library existence enumeration has an invalid identity or repeated UUID/page');
          seen.add(uuid);
        }
        if (seen.has(String(p.uuid))) return { exists: true, verification: 'library-enumeration', count: seen.size, pages: page };
        if (rows.length < 100) return { exists: false, verification: 'library-enumeration', count: seen.size, pages: page };
      }
      throw new Error('Library existence enumeration exceeded ten pages; absence is unverified');
    }
    if (value === null || value === undefined) return { exists: false };
    const meta = objectData(value);
    if (meta.uuid !== p.uuid || meta.libraryUuid !== p.libraryUuid) throw new Error('Library asset identity does not match');
    return { exists: true };
  }
  if (mode === 'delete_project') {
    if (typeof p.uuid !== 'string' || !/^[a-f0-9]{16}$/.test(p.uuid)
        || typeof p.plan_id !== 'string' || !/^[a-f0-9]{32}$/.test(p.plan_id))
      throw new Error('Project cleanup requires an exact recorded short UUID and plan');
    const project = objectData(await ctx.invoke('dmt_Project.getCurrentProjectInfo'));
    if (project.uuid !== p.libraryUuid) throw new Error('Project cleanup target is not the active project');
    // The Python cleanup adapter checks the complete project export and marker.
    // The public library getter misreports project copies on this host version.
    const accepted = await ctx.invoke(`${owner}.delete`, [p.uuid, p.libraryUuid]);
    if (accepted !== true) throw new Error('Host did not accept project asset deletion; inspect before retry');
    return { accepted: true };
  }
  if (mode === 'delete') {
    if (!ctx.createdLibraryAssets.has(key)) throw new Error("Only this workflow's adopted test assets may be removed");
    await get();
    const accepted = await ctx.invoke(`${owner}.delete`, [p.uuid, p.libraryUuid]);
    if (accepted !== true) throw new Error('Host did not accept asset deletion; inspect before retry');
    ctx.createdLibraryAssets.delete(key);
    return { accepted: true };
  }
  if (mode === 'adopt') {
    const meta = await get();
    if (typeof p.plan_id !== 'string' || !/^[a-f0-9]{32}$/.test(p.plan_id)
        || typeof meta.description !== 'string' || !hasPlanMarker(meta.description, p.plan_id))
      throw new Error('Asset is not the object recorded by this creation plan');
    ctx.createdLibraryAssets.add(key);
    return { uuid: p.uuid, libraryUuid: p.libraryUuid, kind };
  }
  if (mode === 'classify') {
    if (!ctx.createdLibraryAssets.has(key)) throw new Error("Only this workflow's assets may be classified");
    await get();
    if (await ctx.invoke(`${owner}.modify`, [p.uuid, p.libraryUuid, undefined, p.classification]) !== true)
      throw new Error('Host did not save the classification');
    return await ctx.encode(await get());
  }
  if (mode === 'classification') {
    if (!Array.isArray(p.names) || p.names.length > 2 || p.names.some(v => typeof v !== 'string' || !v.trim()))
      throw new Error('At most primary and secondary classification names are supported');
    if (!p.names.length) return [];
    const type = kind === 'symbol' ? '2' : kind === 'footprint' ? '4' : '3';
    const scopedIndex = (value: unknown): Data => {
      const index = objectData(value);
      if ((index.libraryUuid !== undefined && index.libraryUuid !== p.libraryUuid)
          || (index.libraryType !== undefined && index.libraryType !== type))
        throw new Error('Classification index belongs to another library or asset type');
      for (const name of ['primaryClassificationUuid', 'secondaryClassificationUuid'])
        if (index[name] != null && (typeof index[name] !== 'string' || !index[name].trim()))
          throw new Error('Host returned an invalid classification UUID');
      return index;
    };
    let index = scopedIndex(await ctx.invoke('lib_Classification.getIndexByName', [p.libraryUuid, type, p.names[0], p.names[1]]));
    if (!index.primaryClassificationUuid) {
      let primary = scopedIndex(await ctx.invoke('lib_Classification.getIndexByName', [p.libraryUuid, type, p.names[0]]));
      if (!primary.primaryClassificationUuid)
        primary = scopedIndex(await ctx.invoke('lib_Classification.createPrimary', [p.libraryUuid, type, p.names[0]]));
      if (!primary.primaryClassificationUuid) throw new Error('Host did not create the primary classification');
      index = primary;
    }
    // A missing secondary is returned as a truthy primary-only index by V3.
    // Reuse that confirmed parent and create only the requested missing child.
    if (p.names.length === 2 && !index.secondaryClassificationUuid) {
      const primaryUuid = index.primaryClassificationUuid;
      index = scopedIndex(await ctx.invoke('lib_Classification.createSecondary', [p.libraryUuid, type, primaryUuid, p.names[1]]));
      if (index.primaryClassificationUuid !== primaryUuid)
        throw new Error('Host did not preserve the requested primary classification');
    }
    const result = index;
    if (!result.primaryClassificationUuid || (p.names.length === 2 && !result.secondaryClassificationUuid))
      throw new Error('Host did not confirm the classification');
    return result;
  }
  if (mode === 'search') {
    const args = [String(p.query ?? ''), p.libraryUuid, p.classification ?? [], ...(kind === 'footprint' ? [] : [undefined]), 100, p.page ?? 1];
    return await ctx.encode(await ctx.invoke(`${owner}.search`, args));
  }
  if (mode === 'copy') {
    const source = objectData(p.copy_from);
    const identifier = (value: unknown): value is string => typeof value === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(value);
    const classification = p.classification;
    const index = objectData(classification);
    const validClassification = Array.isArray(classification)
      ? classification.length <= 2 && classification.every(value => typeof value === 'string' && value.trim() && value.length <= 128)
      : identifier(index.primaryClassificationUuid) && (index.secondaryClassificationUuid == null || identifier(index.secondaryClassificationUuid))
        && (index.libraryUuid === undefined || index.libraryUuid === p.libraryUuid)
        && (index.libraryType === undefined || index.libraryType === (kind === 'symbol' ? '2' : '4'))
        && JSON.stringify(index).length <= 4000;
    if (!['symbol', 'footprint'].includes(kind) || Object.keys(source).sort().join(',') !== 'libraryUuid,uuid'
        || !identifier(source.uuid) || !identifier(source.libraryUuid)
        || typeof p.plan_id !== 'string' || !/^[a-f0-9]{32}$/.test(p.plan_id)
        || typeof p.name !== 'string' || !p.name.trim() || p.name.length > 120
        || !validClassification)
      throw new Error('Copy requires a saved symbol/footprint, bounded new name, classification and exact plan');
    if (await eda.lib_LibrariesList.getPersonalLibraryUuid() !== p.libraryUuid)
      throw new Error('Copy target must be the current personal library');
    const original = objectData(await ctx.invoke(`${owner}.get`, [source.uuid, source.libraryUuid]));
    if (original.uuid !== source.uuid || original.libraryUuid !== source.libraryUuid)
      throw new Error('Copy source identity does not resolve in the specified library');
    const uuid = await ctx.invoke(`${owner}.copy`, [source.uuid, source.libraryUuid, p.libraryUuid, p.classification, p.name]);
    if (!identifier(uuid) || (uuid === source.uuid && p.libraryUuid === source.libraryUuid))
      throw new Error('Copy returned no distinct target identity; inspect native results without replaying copy');
    ctx.createdLibraryAssets.add(`${kind}:${p.libraryUuid}:${uuid}`);
    return { kind, uuid, libraryUuid: p.libraryUuid };
  }
  if (mode === 'copy_mark') {
    if (!['symbol', 'footprint'].includes(kind) || !ctx.createdLibraryAssets.has(key)
        || typeof p.plan_id !== 'string' || !/^[a-f0-9]{32}$/.test(p.plan_id)
        || typeof p.description !== 'string' || p.description.length > 255
        || !hasPlanMarker(p.description, p.plan_id))
      throw new Error("Only this runtime's new copied asset can receive its exact bounded plan/source marker");
    if (await eda.lib_LibrariesList.getPersonalLibraryUuid() !== p.libraryUuid)
      throw new Error('Copy marker target must remain in the personal library');
    await get();
    const accepted = await ctx.invoke(`${owner}.modify`, [p.uuid, p.libraryUuid, undefined, {}, p.description]);
    if (accepted !== true) throw new Error('Host did not confirm copied asset metadata; no write retry');
    return { accepted: true };
  }
  if (mode === 'create') {
    if (typeof p.name !== 'string' || !p.name.trim() || p.name.length > 120 || (!Array.isArray(p.classification) && !p.classification))
      throw new Error('A bounded asset name and explicit classification are required');
    const args: unknown[] = [p.libraryUuid, p.name, p.classification];
    const beforeAssociations = new Map<string, Set<string>>();
    const associationSources = new Map<string, Data>();
    if (kind === 'device') {
      const association = objectData(p.association);
      for (const asset of ['symbol', 'footprint']) {
        const identity = objectData(association[asset]);
        if (!identity.uuid) { if (asset === 'symbol') throw new Error('A device requires a saved symbol'); continue; }
        const value = objectData(await ctx.invoke(`lib_${asset === 'symbol' ? 'Symbol' : 'Footprint'}.get`, [identity.uuid, identity.libraryUuid]));
        if (value.uuid !== identity.uuid || value.libraryUuid !== identity.libraryUuid) throw new Error('Invalid device association');
        if (identity.libraryUuid !== p.libraryUuid) {
          if (await eda.lib_LibrariesList.getPersonalLibraryUuid() !== p.libraryUuid)
            throw new Error('Cross-library device localization requires the personal target library');
          if (typeof value.name !== 'string' || !value.name.trim())
            throw new Error('Source association name is unavailable; native name-conflict dialog cannot be excluded');
          const seen = new Set<string>();
          let complete = false;
          for (let page = 1; page <= 10; page++) {
            const rows = await ctx.invoke(`lib_${asset === 'symbol' ? 'Symbol' : 'Footprint'}.search`,
              ['', p.libraryUuid, [], ...(asset === 'footprint' ? [] : [undefined]), 100, page]);
            if (!Array.isArray(rows) || rows.length > 100) throw new Error('Cannot enumerate existing association assets before device creation');
            for (const row of rows) {
              const meta = objectData(row);
              if (typeof meta.uuid !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(meta.uuid)
                  || meta.libraryUuid !== p.libraryUuid || seen.has(meta.uuid))
                throw new Error('Invalid or repeated association inventory before device creation');
              if (typeof meta.name !== 'string')
                throw new Error('Association names are unavailable; native name-conflict dialog cannot be excluded');
              if (meta.name.trim().toLowerCase() === value.name.trim().toLowerCase())
                throw new Error(`Cross-library ${asset} name already exists (${meta.uuid}); verify and reuse that personal reference before creating the device`);
              seen.add(meta.uuid);
            }
            if (rows.length < 100) { complete = true; break; }
          }
          if (!complete) throw new Error('Association inventory exceeded ten pages; no device was created');
          beforeAssociations.set(asset, seen);
          associationSources.set(asset, { uuid: identity.uuid, libraryUuid: identity.libraryUuid });
        }
      }
      args.push(association, p.description, p.property);
    } else args.push(...(kind === 'symbol' ? [2, p.description] : [p.description]));
    const uuid = await ctx.invoke(`${owner}.create`, args);
    if (typeof uuid !== 'string' || !uuid) throw new Error('Host returned no new asset identity; inspect the library before retry');
    ctx.createdLibraryAssets.add(`${kind}:${p.libraryUuid}:${uuid}`);
    const localizationCandidates: Data = {};
    if (beforeAssociations.size) {
      const device = objectData(await ctx.invoke('lib_Device.get', [uuid, p.libraryUuid]));
      if (device.uuid !== uuid || device.libraryUuid !== p.libraryUuid)
        throw new Error('Created device identity is unverified; do not repeat creation');
      const associations = objectData(device.association);
      for (const [asset, before] of beforeAssociations) {
        const nested = objectData(associations[asset]);
        const local: Data = nested.uuid ? nested : { uuid: associations[`${asset}Uuid`], libraryUuid: p.libraryUuid };
        if (typeof local.uuid !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(local.uuid) || local.libraryUuid !== p.libraryUuid)
          throw new Error('Native device association was not localized to the target library; inspect the returned device');
        const actual = objectData(await ctx.invoke(`lib_${asset === 'symbol' ? 'Symbol' : 'Footprint'}.get`, [local.uuid, p.libraryUuid]));
        if (actual.uuid !== local.uuid || actual.libraryUuid !== p.libraryUuid)
          throw new Error('Native localized association does not resolve in the target library');
        const newlyCreated = !before.has(local.uuid);
        if (newlyCreated) ctx.createdLibraryAssets.add(`${asset}:${p.libraryUuid}:${local.uuid}`);
        localizationCandidates[asset] = {
          uuid: local.uuid,
          libraryUuid: p.libraryUuid,
          kind: asset,
          source_ref: associationSources.get(asset),
          newly_created: newlyCreated,
        };
      }
    }
    return {
      uuid,
      libraryUuid: p.libraryUuid,
      kind,
      ...(beforeAssociations.size ? { localization_candidates: localizationCandidates } : {}),
    };
  }
  if (mode === 'render') {
    await get();
    if (kind === 'device') throw new Error('Render the associated symbol or footprint');
    return await ctx.encode(await ctx.invoke(`${owner}.getRenderImage`, [{ [kind + 'Uuid']: p.uuid, libraryUuid: p.libraryUuid }]));
  }
  if (mode === 'export') {
    await get();
    return await ctx.encode(await ctx.invoke(`sys_FileManager.get${kind[0].toUpperCase() + kind.slice(1)}FileBy${kind[0].toUpperCase() + kind.slice(1)}Uuid`, [p.uuid, p.libraryUuid, 'elibz']));
  }
  if (kind === 'device') throw new Error('Devices have no geometry editor');
  if (mode === 'open') {
    await get();
    const existing = (await tabs()).find(item => item.tabId === `${p.uuid}@${p.libraryUuid}`
      || item.tabId === ctx.libraryEditors.get(key));
    let tab: unknown;
    if (existing) {
      if (await eda.dmt_EditorControl.activateDocument(String(existing.tabId)) !== true)
        throw new Error('Host did not activate the existing library editor');
      tab = existing.tabId;
    } else {
      // openInEditor(footprint) also opens an association prompt on V3 hosts.
      tab = kind === 'footprint'
        ? await ctx.invoke('dmt_EditorControl.openLibraryDocument', [p.libraryUuid, '4', p.uuid])
        : await ctx.invoke(`${owner}.openInEditor`, [p.uuid, p.libraryUuid]);
    }
    if (typeof tab !== 'string' || !tab) throw new Error('Host returned no library tab');
    ctx.libraryEditors.set(key, tab);
    for (let attempt = 0; attempt < 40; attempt++) {
      const current = objectData(await eda.dmt_SelectControl.getCurrentDocumentInfo());
      if (current.uuid === p.uuid && current.tabId === tab && Number(current.documentType) === (kind === 'symbol' ? 2 : 4)
          && (!current.parentLibraryUuid || current.parentLibraryUuid === p.libraryUuid))
        return { tab_id: tab, current };
      await new Promise<void>((resolve, reject) => ctx.runtimeTimeout(`exiaor-eda-mcp-library-focus-${Date.now()}-${attempt}`, 100, resolve,
        () => reject(new Error('EXIAOR stopped while opening the library editor'))));
    }
    throw new Error('Library editor did not become ready; no geometry was written');
  }
  await assertEditor();
  if (mode === 'inspect') {
    const items = await ctx.invoke(kind === 'symbol' ? 'sch_PrimitivePin.getAll' : 'pcb_PrimitivePad.getAll');
    const graphics = await ctx.invoke(kind === 'symbol' ? 'sch_PrimitiveRectangle.getAll' : 'pcb_PrimitiveLine.getAll');
    const source = await eda.sys_FileManager.getDocumentSource();
    await assertEditor();
    return { items: await ctx.encode(items), graphics: await ctx.encode(graphics), source, current: await assertEditor() };
  }
  if (mode === 'copy_source' || mode === 'derive_source') {
    const systemLibrary = '0819f05c4eef4c71ace90d822a990e87';
    if (!['symbol', 'footprint'].includes(kind) || typeof p.plan_id !== 'string' || !/^[a-f0-9]{32}$/.test(p.plan_id))
      throw new Error('Source derivation requires a symbol/footprint and exact plan');
    if (!/^3\.2\.149(?:\.|$)/.test(String(eda.sys_Environment.getEditorCurrentVersion())))
      throw new Error('Native source derivation has not been verified for this host version');
    const parse = (value: unknown, uuid: unknown): Array<{ raw: string; header: Data; props: Data }> => {
      if (typeof value !== 'string' || !value || value.length > 4 * 1024 * 1024)
        throw new Error('Bounded complete native editor source is required');
      const seen = new Set<string>();
      const rows = value.replace(/\r\n/g, '\n').split('|\n').filter(row => row.trim()).map(raw => {
        const cut = raw.indexOf('||');
        if (cut < 1) throw new Error('Only native object records are accepted, not exported legacy array rows');
        const header = JSON.parse(raw.slice(0, cut)), props = JSON.parse(raw.slice(cut + 2));
        if (!header || Array.isArray(header) || typeof header !== 'object' || typeof header.type !== 'string'
            || !props || Array.isArray(props) || typeof props !== 'object') throw new Error('Invalid native source record');
        const identity = `${header.type}:${header.id ?? ''}`;
        if (seen.has(identity) || ['META', 'DOCDETAIL', 'EDIT_HEAD'].includes(header.type))
          throw new Error('Ambiguous identities or unreviewed document metadata in source');
        seen.add(identity); return { raw, header, props };
      });
      const heads = rows.filter(row => row.header.type === 'DOCHEAD');
      const nativeTypes = kind === 'symbol' ? ['SYMBOL'] : ['FOOTPRINT', 'PCB'];
      if (heads.length !== 1 || heads[0].props.uuid !== uuid || !nativeTypes.includes(String(heads[0].props.docType)))
        throw new Error('Source document identity/type does not match its explicit editor');
      return rows;
    };
    const cacheKey = `${p.plan_id}:${kind}`;
    if (mode === 'copy_source') {
      if (p.libraryUuid !== systemLibrary) throw new Error('The source-derived fallback is restricted to the system library');
      await get(); await assertEditor();
      const tab = (await tabs()).find(row => row.tabId === ctx.libraryEditors.get(key));
      if (!tab || !(tab.isUnSaved === undefined || tab.isUnSaved === false || tab.isUnSaved === 0))
        throw new Error('Source library editor has unsaved or unknown changes; no source was copied');
      const source = await eda.sys_FileManager.getDocumentSource();
      if (typeof source !== 'string') throw new Error('Source editor returned no native text');
      const sourceRows = parse(source, p.uuid); await assertEditor();
      if (!sourceRows.some(row => row.header.type === (kind === 'symbol' ? 'PIN' : 'PAD')))
        throw new Error('Captured source has no complete pin/pad geometry');
      const prior = ctx.libraryCopySources.get(cacheKey);
      if (prior && (prior.uuid !== p.uuid || prior.libraryUuid !== p.libraryUuid || prior.source !== source))
        throw new Error('A plan cannot replace its captured source identity/content');
      if (!prior && ctx.libraryCopySources.size >= 16) throw new Error('Too many outstanding source captures; finish the current copies first');
      ctx.libraryCopySources.set(cacheKey, { kind, uuid: String(p.uuid), libraryUuid: String(p.libraryUuid), source });
      return { source, current: await assertEditor(), read_only: true };
    }
    const original = objectData(p.copy_from), captured = ctx.libraryCopySources.get(cacheKey);
    if (Object.keys(original).sort().join(',') !== 'libraryUuid,uuid' || !ctx.createdLibraryAssets.has(key) || !captured
        || captured.uuid !== original.uuid || captured.libraryUuid !== original.libraryUuid
        || original.libraryUuid !== systemLibrary || await eda.lib_LibrariesList.getPersonalLibraryUuid() !== p.libraryUuid)
      throw new Error("Derivation requires this plan's captured system source and a newly owned personal target");
    const meta = await get();
    if (typeof meta.description !== 'string' || !hasPlanMarker(meta.description, p.plan_id))
      throw new Error('Target does not carry this exact derivation plan marker');
    const before = await eda.sys_FileManager.getDocumentSource(); await assertEditor();
    if (before !== p.target_before_source) throw new Error('Target source changed after its empty-object backup');
    const targetRows = parse(before, p.uuid), sourceRows = parse(captured.source, captured.uuid);
    // Real empty-symbol sources contain only DOCHEAD/CANVAS/PART. V3 footprint
    // editors use a PCB head plus layer/rule/display settings and one hidden
    // Footprint attribute. Reject all unknown records, including dimensions,
    // vias and future graphics; a blacklist cannot establish emptiness.
    const allowed = new Set(kind === 'symbol' ? ['DOCHEAD', 'CANVAS', 'PART']
      : ['DOCHEAD', 'CANVAS', 'LAYER', 'LAYER_PHYS', 'ACTIVE_LAYER', 'RULE_TEMPLATE', 'RULE', 'PRIMITIVE', 'SILK_OPTS', 'PREFERENCE', 'ATTR']);
    if (targetRows.some(row => !allowed.has(String(row.header.type)))) throw new Error('Derivation refuses to overwrite nonempty target geometry');
    if (kind === 'symbol') {
      const parts = targetRows.filter(row => row.header.type === 'PART');
      if (parts.length !== 1 || Object.keys(parts[0].props).join(',') !== 'title' || typeof parts[0].props.title !== 'string' || !parts[0].props.title)
        throw new Error('Derivation requires the observed single empty PART template');
      if (targetRows.filter(row => row.header.type === 'CANVAS').some(row => Object.keys(row.props).some(name => !['originX', 'originY'].includes(name))
          || Object.values(row.props).some(value => typeof value !== 'number' || value !== 0)))
        throw new Error('Empty symbol canvas template changed');
    } else {
      const attrs = targetRows.filter(row => row.header.type === 'ATTR').map(row => row.props);
      if (attrs.length > 1 || attrs.some(row => row.key !== 'Footprint' || row.parentId !== '' || row.keyVisible !== false || row.valueVisible !== false || row.x != null || row.y != null))
        throw new Error('Empty footprint target contains non-template attributes');
      if (targetRows.filter(row => row.header.type === 'PRIMITIVE').some(row => Object.keys(row.props).some(name => !['display', 'pick'].includes(name))
          || Object.values(row.props).some(value => typeof value !== 'boolean')))
        throw new Error('Empty footprint primitive-visibility template changed');
    }
    if (!sourceRows.some(row => row.header.type === (kind === 'symbol' ? 'PIN' : 'PAD'))) throw new Error('Captured source has no complete pin/pad geometry');
    const expected = [targetRows.find(row => row.header.type === 'DOCHEAD')!.raw, ...sourceRows.filter(row => row.header.type !== 'DOCHEAD').map(row => row.raw)].join('|\n');
    if (p.source !== expected || expected.length > 4 * 1024 * 1024)
      throw new Error('Derived source must retain the target head and every original geometry record exactly');
    if (ctx.libraryDeriveAttempts.has(key)) throw new Error('Source derivation was already dispatched; no write retry was made');
    ctx.libraryDeriveAttempts.add(key);
    const accepted = await ctx.invoke(`${owner}.updateDocumentSource`, [p.uuid, p.libraryUuid, expected]);
    if (accepted !== true) throw new Error('Host did not confirm complete source derivation; inspect before any recovery');
    await assertEditor();
    const source = await eda.sys_FileManager.getDocumentSource(); parse(source, p.uuid); await assertEditor();
    ctx.libraryCopySources.delete(cacheKey);
    return { accepted: true, source };
  }
  if (mode === 'symbol_body') {
    if (kind !== 'symbol' || !ctx.createdLibraryAssets.has(key)) throw new Error("Only this workflow's new symbol can receive a body");
    if (!/^3\.2\.149(?:\.|$)/.test(String(eda.sys_Environment.getEditorCurrentVersion())))
      throw new Error('Symbol body source adaptation is not verified for this host version');
    const width = Number(p.width), height = Number(p.height);
    if (!Number.isFinite(width) || !Number.isFinite(height) || width < 20 || height < 20 || width > 5000 || height > 5000 || width % 10 || height % 10)
      throw new Error('Invalid body dimensions');
    const pins = await eda.sch_PrimitivePin.getAll();
    const actual = pins.map(pin => pin.getState_PinNumber()).sort();
    if (!Array.isArray(p.pin_numbers) || JSON.stringify(actual) !== JSON.stringify([...p.pin_numbers].sort()))
      throw new Error('Symbol pins changed before body adaptation');
    const source = await eda.sys_FileManager.getDocumentSource();
    if (typeof source !== 'string' || source.length > 4 * 1024 * 1024) throw new Error('Invalid symbol source');
    const lines = source.split('\n');
    const records = lines.map((line, index) => {
      if (!line.trim()) return null;
      const cut = line.indexOf('||');
      if (cut < 0) throw new Error('Unsupported native symbol source record');
      return { index, header: JSON.parse(line.slice(0, cut)), props: JSON.parse(line.slice(cut + 2).trim().replace(/\|$/, '')) };
    }).filter((row): row is { index: number; header: Data; props: Data } => row !== null);
    const heads = records.filter(row => row.header.type === 'DOCHEAD');
    const parts = records.filter(row => row.header.type === 'PART');
    const rectangles = records.filter(row => row.header.type === 'RECT');
    if (heads.length !== 1 || heads[0].props.uuid !== p.uuid || heads[0].props.docType !== 'SYMBOL' || parts.length !== 1 || typeof parts[0].header.id !== 'string' || rectangles.length > 1)
      throw new Error('Body adaptation requires the exact single-part symbol source');
    const geometry = { dotX1: -width / 2, dotX2: width / 2, dotY1: -height / 2, dotY2: height / 2 };
    if (rectangles.length) {
      const rect = rectangles[0];
      if (Object.entries(geometry).some(([field, value]) => rect.props[field] !== value) || Number(rect.props.rotation ?? 0) !== 0
          || rect.props.partId && rect.props.partId !== parts[0].header.id)
        throw new Error('Existing rectangle differs; no source was changed');
      rect.props.partId = parts[0].header.id;
      lines[rect.index] = JSON.stringify(rect.header) + '||' + JSON.stringify(rect.props) + '|';
    } else {
      const id = `exiaorbody${Date.now().toString(16)}${Math.random().toString(16).slice(2, 12)}`;
      const header = { type: 'RECT', id, ticket: Math.max(...records.map(row => Number(row.header.ticket ?? 0))) + 1 };
      const props = {
        ...geometry, partId: parts[0].header.id, radiusX: 0, radiusY: 0, strokeColor: null, strokeStyle: 0,
        fillColor: '#FFFFCC', strokeWidth: 1, fillStyle: null, rotation: 0, zIndex: 1,
      };
      lines.push(JSON.stringify(header) + '||' + JSON.stringify(props) + '|');
    }
    // Native Eae/parseFull separates records with "|\n" and parses the final
    // record through EOF. getDocumentSource omits the last record's separator;
    // appending by bare newline merges two JSON payloads, while a final lone
    // pipe is itself invalid JSON. Change delimiters only, retaining every
    // untouched record's header and payload text.
    const updatedSource = lines.filter(line => line.trim()).map(line => line.trimEnd().replace(/\|$/, '')).join('|\n');
    await assertEditor();
    if (await eda.lib_Symbol.updateDocumentSource(String(p.uuid), String(p.libraryUuid), updatedSource) !== true)
      throw new Error('Host did not accept the correctly parented symbol body');
    await assertEditor();
    return { adapted: true, scope: 'Single rectangle parent/body only; existing pin records preserved' };
  }
  if (mode === 'symbol_orient') {
    if (kind !== 'symbol' || !ctx.createdLibraryAssets.has(key) || !Array.isArray(p.pins) || p.pins.length > 256)
      throw new Error('An owned symbol and bounded pin plan are required');
    const pins = await eda.sch_PrimitivePin.getAll();
    if (pins.length !== p.pins.length) throw new Error('Symbol pin count changed');
    if (p.pins.some(row => !row || typeof row !== 'object' || typeof row.number !== 'string' || !row.number.trim())
        || new Set(p.pins.map(row => row.number)).size !== p.pins.length
        || JSON.stringify(pins.map(pin => pin.getState_PinNumber()).sort()) !== JSON.stringify(p.pins.map(row => row.number).sort()))
      throw new Error('Symbol pin numbers are ambiguous');
    const preserved = ['PrimitiveId', 'PinName', 'PinLength', 'pinType', 'PinShape', 'PinColor', 'OtherProperty'];
    const changes: Array<{ pin: typeof pins[number]; expected: number; x: number; y: number; number: string; metadata: string }> = [];
    for (const row of p.pins as Data[]) {
      const matches = pins.filter(pin => pin.getState_PinNumber() === row.number);
      if (matches.length !== 1) throw new Error('Pin identity changed');
      const pin = matches[0], value = objectData(await ctx.encode(pin));
      if (value.PinName !== row.name || value.pinType !== row.type || value.X !== row.x || value.Y !== row.y || value.PinLength !== row.length
          || ![0, 90, 180, 270].includes(Number(row.rotation))) throw new Error('Pin changed beyond the known orientation correction');
      const expected = (Number(row.rotation) + 180) % 360, current = Number(value.Rotation) % 360;
      if (current !== expected && current !== Number(row.rotation)) throw new Error('Unexpected pin rotation; not changed');
      if (current !== expected) {
        changes.push({
          pin,
          expected,
          x: Number(row.x),
          y: Number(row.y),
          number: String(row.number),
          metadata: JSON.stringify(preserved.map(field => value[field])),
        });
      }
    }
    for (const change of changes) {
      await assertEditor();
      change.pin.toAsync().setState_Rotation(change.expected);
      await change.pin.done();
      const fresh = (await eda.sch_PrimitivePin.getAll()).find(pin => pin.getState_PinNumber() === change.number);
      if (!fresh || fresh.getState_X() !== change.x || fresh.getState_Y() !== change.y || fresh.getState_Rotation() !== change.expected)
        throw new Error('Host did not preserve pin anchor during orientation correction');
      const encoded = objectData(await ctx.encode(fresh));
      if (JSON.stringify(preserved.map(field => encoded[field])) !== change.metadata)
        throw new Error('Host changed unrequested pin metadata during orientation correction');
    }
    return { changed: changes.length };
  }
  if (mode === 'draw') {
    if (!ctx.createdLibraryAssets.has(key)) throw new Error('Geometry writes are limited to assets created by this runtime');
    if (!Array.isArray(p.commands) || !p.commands.length || p.commands.length > 64) throw new Error('A geometry batch requires 1..64 commands');
    const allowed = kind === 'symbol' ? ['sch_PrimitivePin.create', 'sch_PrimitiveRectangle.create'] : ['pcb_PrimitivePad.create', 'pcb_PrimitiveLine.create'];
    for (const command of p.commands as Data[]) {
      if (!command || !allowed.includes(String(command.path)) || !Array.isArray(command.args) || JSON.stringify(command).length > 4000)
        throw new Error('Unsupported library geometry command');
    }
    const created: unknown[] = [];
    for (const command of p.commands as Data[]) {
      await assertEditor();
      if (p.defer_symbol_body && command.path === 'sch_PrimitiveRectangle.create'
          && /^3\.2\.149(?:\.|$)/.test(String(eda.sys_Environment.getEditorCurrentVersion()))) {
        created.push({ deferred: true, reason: 'Known V3 symbol rectangle parenting defect' });
        continue;
      }
      const value = await ctx.invoke(String(command.path), command.args as unknown[]);
      if (!value) throw new Error(`Host did not create ${command.path}; inspect partial geometry before retry`);
      const encoded = objectData(await ctx.encode(value));
      if (typeof encoded.PrimitiveId !== 'string' || !encoded.PrimitiveId)
        throw new Error('Host returned a primitive wrapper without an actual ID');
      created.push(encoded);
      await assertEditor();
    }
    return { created };
  }
  if (mode === 'save') {
    if (!ctx.createdLibraryAssets.has(key)) throw new Error('Only newly created library assets can be saved by this workflow');
    const source = await eda.sys_FileManager.getDocumentSource();
    if (typeof source !== 'string' || !source) throw new Error('No library source was read');
    await assertEditor();
    let accepted: unknown;
    if (kind === 'symbol') {
      // V3 updateDocumentSource only replaces the editor model. sch_Document.save
      // maps to Save All, so it is safe only when every dirty tab is our own.
      const entries = await tabs();
      const target = ctx.libraryEditors.get(key);
      const hostVersion = String(eda.sys_Environment.getEditorCurrentVersion());
      const knownV3 = /^3\.2\.149(?:\.|$)/.test(hostVersion);
      if (!entries.some(tab => tab.tabId === target)) throw new Error('Target tab is missing from the editor tree');
      for (const tab of entries) {
        if (Number(objectData(tab.data).doctype) < 0) continue;
        // In the inspected V3 implementation, omitted isUnSaved is precisely false.
        if (typeof tab.isUnSaved !== 'boolean' && !(knownV3 && [undefined, 0, 1].includes(tab.isUnSaved as undefined | number)))
          throw new Error('Cannot determine whether another editor has unsaved changes');
        if (tab.isUnSaved && tab.tabId !== target)
          throw new Error('Another document has unsaved changes; symbol saving would also save it. Save that document first, then resume this library plan.');
      }
      await assertEditor();
      accepted = await eda.sch_Document.save();
    } else accepted = await ctx.invoke(`${owner}.updateDocumentSource`, [p.uuid, p.libraryUuid, source]);
    await assertEditor();
    if (accepted !== true) throw new Error('Host did not confirm library persistence');
    return { accepted, source };
  }
  if (mode === 'close') {
    const accepted = await eda.dmt_EditorControl.closeDocument(ctx.libraryEditors.get(key)!);
    if (accepted !== true) throw new Error('Host did not close the saved library tab');
    for (let attempt = 0; attempt < 40; attempt++) {
      if (!(await tabs()).some(tab => tab.tabId === ctx.libraryEditors.get(key))) {
        ctx.libraryEditors.delete(key);
        return { accepted, tab_absent: true };
      }
      await new Promise<void>((resolve, reject) => ctx.runtimeTimeout(`exiaor-eda-mcp-library-close-${Date.now()}-${attempt}`, 100, resolve,
        () => reject(new Error('EXIAOR stopped while closing the library editor'))));
    }
    throw new Error('Library tab close remains unconfirmed; no close retry was made');
  }
  throw new Error('Unsupported library operation');
}
