/* Shared runtime types, host object codec, pure record helpers, and capability probe. */

export type Data = Record<string, unknown>;
export type Request = { type: string; id: string; action: string; parameters: Data };
export type Host = Record<string, Record<string, (...args: unknown[]) => unknown>>;
export type NativeObjectRecord = { raw: string; header: Data; props: Data | null };
export type WireSegment = [number, number, number, number];
export type LibraryCopySource = { kind: string; uuid: string; libraryUuid: string; source: string };

export interface RuntimeContext {
  readonly host: Host;
  readonly version: string;
  readonly handles: Map<string, object>;
  readonly libraryEditors: Map<string, string>;
  readonly createdLibraryAssets: Set<string>;
  readonly libraryCopySources: Map<string, LibraryCopySource>;
  readonly libraryDeriveAttempts: Set<string>;
  readonly pcbLocalGraphicAttempts: Set<string>;
  nextHandle(): string;
  clearHandles(): void;
  isRunning(): boolean;
  getGeneration(): number;
  isQuiet(epoch: number): boolean;
  setCachedDocument(doc: Data | null): void;
  sendProgress(id: string, payload: Data): void;
  runtimeTimeout(id: string, ms: number, callback: () => void, cancel: () => void): void;
  currentDocument(): Promise<Data | null>;
  currentInventory?(): {partial: boolean; project: unknown; tree: unknown} | undefined;
  assertDocument(id: unknown): Promise<Data | null>;
  encode(value: unknown, seen?: WeakSet<object>, depth?: number): unknown;
  decode(value: unknown): unknown;
  invoke(path: string, args?: unknown[]): Promise<unknown>;
}

/** Opt-in metadata projection for an independent native split-tab read.
 * The public getter also returns host UI caches. Never traverse those caches
 * or infer identity from tab IDs while proving a save/close scope.
 */
export const TAB_IDENTITY_PROJECTION = 'editor-tab-identity-v1';
export const TAB_PATH = 'dmt_EditorControl.getTabsBySplitScreenId';
export const MAX_TABS = 200;

export function validateTabIdentityProjection(value: unknown, path: unknown, args: unknown): boolean {
  if (value === undefined) return false;
  if (value !== TAB_IDENTITY_PROJECTION || path !== TAB_PATH)
    throw new Error('Unsupported result projection or API path');
  if (!Array.isArray(args) || args.length !== 1 || typeof args[0] !== 'string' || !args[0] || args[0].length > 1024)
    throw new Error('Native tab identity projection requires one bounded split identity');
  return true;
}

export function record(value: unknown, label: string): Data {
  if (!value || typeof value !== 'object' || Array.isArray(value))
    throw new Error(`Native tab identity has unreadable ${label} metadata`);
  return value as Data;
}

type Kind = 'string' | 'title' | 'integer' | 'boolean' | 'dirty';

export function fields(source: Data, schema: Record<string, Kind>): Data {
  const result: Data = {};
  for (const [key, kind] of Object.entries(schema)) {
    if (!Object.prototype.hasOwnProperty.call(source, key)) continue;
    const value = source[key];
    const valid = value == null || (kind === 'string' || kind === 'title'
      ? typeof value === 'string' && value.length <= (kind === 'title' ? 4096 : 1024)
      : kind === 'integer' ? typeof value === 'number' && Number.isSafeInteger(value)
      : kind === 'dirty' ? typeof value === 'boolean' || value === 0 || value === 1
      : typeof value === 'boolean');
    if (!valid) throw new Error(`Native tab identity metadata is invalid: ${key}`);
    result[key] = value;
  }
  return result;
}

export function projectNativeTabIdentities(value: unknown): Data {
  if (!Array.isArray(value) || value.length > MAX_TABS)
    throw new Error('Native split tabs are unreadable or exceed their bound');
  const tabs = value.map(item => {
    const tab = record(item, 'tab');
    const data = record(tab.data, 'tab data');
    const result = fields(tab, {
      tabId: 'string', title: 'title', documentType: 'integer', uuid: 'string', documentUuid: 'string',
      parentProjectUuid: 'string', isUnSaved: 'dirty', draggable: 'boolean', isAbleDelete: 'boolean', notUseI18n: 'boolean',
    });
    if (typeof result.tabId !== 'string' || !result.tabId) throw new Error('Native tab identity is missing its tab ID');
    result.data = fields(data, {
      doctype: 'integer', pid: 'string', containerId: 'string', 'data-model-sheet-uuid': 'string',
      'data-schematic-uuid': 'string', owner: 'string', creator: 'string', pcbid: 'string',
    });
    return result;
  });
  return { projection: TAB_IDENTITY_PROJECTION, tabs };
}

export function isThenable(value: unknown): value is PromiseLike<unknown> {
  return value !== null && typeof value === 'object' && typeof (value as { then?: unknown }).then === 'function';
}

export function objectData(value: unknown): Data {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Data : {};
}

export function textField(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null;
}

export function stableValue(value: unknown, includeNativeHandles = false): string {
  const ordered = (v: unknown): unknown => Array.isArray(v) ? v.map(ordered) : v && typeof v === 'object'
    ? Object.fromEntries(
      Object.entries(v as Data)
        .filter(([k]) => includeNativeHandles || k !== '$handle')
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([k, x]) => [k, ordered(x)]),
    ) : v;
  return JSON.stringify(ordered(value));
}

export function withoutNativeHandles(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(withoutNativeHandles);
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value as Data)
        .filter(([key]) => key !== '$handle')
        .map(([key, item]) => [key, withoutNativeHandles(item)]),
    );
  }
  return value;
}

export function validatePath(path: string): void {
  if (!/^[a-z]+_[A-Za-z0-9]+\.[A-Za-z][A-Za-z0-9_]*$/.test(path)) throw new Error('Invalid official API path');
  if ((path.startsWith('dmt_Project.') && !['dmt_Project.getCurrentProjectInfo',
      'dmt_Project.getReadyState', 'dmt_Project.waitForReady'].includes(path))
      || ['dmt_EditorControl.openDocument', 'lib_Cbb.openProjectInEditor'].includes(path))
    throw new Error('Only the current project and open tabs are accessible. Use scoped document actions.');
  if (['constructor', 'prototype', '__proto__'].includes(path.split('.')[1])) throw new Error('Invalid method');
}

export function nativeObjectRecords(source: unknown): NativeObjectRecord[] {
  if (typeof source !== 'string' || !source || source.length > 4 * 1024 * 1024)
    throw new Error('A bounded complete native document source is required');
  return source.replace(/\r\n/g, '\n').split('\n').filter(line => line.trim()).map(raw => {
    const cut = raw.indexOf('||');
    if (cut < 1) throw new Error('Only native V3 object records are supported');
    const header = objectData(JSON.parse(raw.slice(0, cut)));
    const payload = raw.slice(cut + 2).trim().replace(/\|$/, '');
    const props = payload === '' ? null : objectData(JSON.parse(payload));
    if (typeof header.type !== 'string' || !header.type) throw new Error('Invalid native record header');
    return { raw, header, props };
  });
}

// Keep host RPC pressure bounded. A worker always settles its current call,
// including failures, before the enclosing read operation can leave the queue.
export async function mapReads<T, R>(items: T[], read: (item: T, index: number) => Promise<R>): Promise<R[]> {
  const results = new Array<R>(items.length);
  let next = 0;
  const workers = Array.from({ length: Math.min(4, items.length) }, async () => {
    while (next < items.length) {
      const index = next++;
      results[index] = await read(items[index], index);
    }
  });
  const settled = await Promise.allSettled(workers);
  const failure = settled.find(value => value.status === 'rejected');
  if (failure?.status === 'rejected') throw failure.reason;
  return results;
}

// Official getState_* methods and ordinary JSON are synchronous. Preserve that
// fast path; only suspend encoding for actual asynchronous getters or file data.
function encodeFields(
  ctx: RuntimeContext,
  entries: Iterable<[string, unknown]>,
  result: Data | unknown[],
  seen: WeakSet<object>,
  depth: number,
): unknown {
  const iterator = entries[Symbol.iterator]();
  const target = result as Data;
  function advance(): unknown {
    for (let entry = iterator.next(); !entry.done; entry = iterator.next()) {
      const [key, value] = entry.value;
      const encoded = isThenable(value)
        ? Promise.resolve(value).then(item => encodeValue(ctx, item, seen, depth + 1))
        : encodeValue(ctx, value, seen, depth + 1);
      if (isThenable(encoded)) return Promise.resolve(encoded).then(item => { target[key] = item; return advance(); });
      target[key] = encoded;
    }
    return result;
  }
  return advance();
}

function encodeObject(ctx: RuntimeContext, value: object, seen: WeakSet<object>, depth: number): unknown {
  if (typeof Blob !== 'undefined' && value instanceof Blob) {
    if (value.size > 12 * 1024 * 1024) throw new Error('Export exceeds 12 MiB; export a smaller document range');
    return value.arrayBuffer().then(buffer => {
      const bytes = new Uint8Array(buffer);
      let binary = '';
      for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
      return { kind: 'file', mime: value.type, name: 'name' in value ? value.name : '', size: value.size, base64: btoa(binary) };
    });
  }
  if (Array.isArray(value)) {
    function* entries(): IterableIterator<[string, unknown]> {
      for (let i = 0; i < (value as unknown[]).length; i++) yield [String(i), (value as unknown[])[i]];
    }
    return encodeFields(ctx, entries(), [], seen, depth);
  }
  const obj = value as Data;
  // Public PCB polygon values expose getSource(), not getState_*(). Preserve
  // their host object identity so pour/region APIs receive the real instance.
  if (typeof obj.getSource === 'function' && Object.getPrototypeOf(value) !== Object.prototype) {
    if (ctx.handles.size > 10000) ctx.handles.clear();
    const handle = ctx.nextHandle();
    ctx.handles.set(handle, value);
    return encodeFields(ctx, [['source', obj.getSource.call(value)]], { $handle: handle, kind: 'pcb-polygon' }, seen, depth);
  }
  const getters = new Set<string>();
  for (let proto: object | null = value; proto && proto !== Object.prototype; proto = Object.getPrototypeOf(proto)) {
    for (const key of Object.getOwnPropertyNames(proto)) if (key.startsWith('getState_')) getters.add(key);
  }
  if (getters.size) {
    if (ctx.handles.size > 10000) ctx.handles.clear();
    const handle = ctx.nextHandle();
    ctx.handles.set(handle, value);
    function* entries(): IterableIterator<[string, unknown]> {
      for (const getter of getters) {
        const fn = obj[getter];
        if (typeof fn === 'function') yield [getter.slice(9), fn.call(value)];
      }
    }
    return encodeFields(ctx, entries(), { $handle: handle }, seen, depth);
  }
  return encodeFields(ctx, Object.entries(obj).filter(([, item]) => typeof item !== 'function'), {}, seen, depth);
}

export function encodeValue(ctx: RuntimeContext, value: unknown, seen = new WeakSet<object>(), depth = 0): unknown {
  if (value === undefined) return null;
  if (value === null || typeof value !== 'object') return typeof value === 'bigint' ? String(value) : value;
  if (depth > 12) throw new Error('Result nesting exceeds supported depth');
  if (seen.has(value)) return { kind: 'cycle' };
  seen.add(value);
  try {
    const result = encodeObject(ctx, value, seen, depth);
    if (isThenable(result)) return Promise.resolve(result).finally(() => { seen.delete(value); });
    seen.delete(value);
    return result;
  } catch (error) { seen.delete(value); throw error; }
}

export function decodeValue(ctx: RuntimeContext, value: unknown): unknown {
  if (Array.isArray(value)) return value.map(item => decodeValue(ctx, item));
  if (value && typeof value === 'object') {
    const obj = value as Data;
    // JSON null is a real host argument; this reserved marker omits an optional value.
    if (Object.keys(obj).length === 1 && obj.$undefined === true) return undefined;
    if (obj.$handle) {
      const object = ctx.handles.get(String(obj.$handle));
      if (!object) throw new Error('EDA object handle expired; query the object again');
      return object;
    }
    return Object.fromEntries(Object.entries(obj).map(([key, item]) => [key, decodeValue(ctx, item)]));
  }
  return value;
}

export function capabilities(ctx: RuntimeContext, p: Data): Data {
  if (!Array.isArray(p.paths) || p.paths.length > 100 || p.paths.some(path => typeof path !== 'string')) {
    throw new Error('Provide at most 100 official API paths');
  }
  let hostVersion: string | null = null;
  try { hostVersion = String(ctx.host.sys_Environment?.getEditorCurrentVersion?.(true) ?? '') || null; } catch { /* Read-only host metadata is optional. */ }
  const methods = p.paths.map((path: string) => {
    validatePath(path);
    const [owner, method] = path.split('.');
    const fn = ctx.host[owner]?.[method];
    const native = typeof fn === 'function';
    const adapter = path === 'pcb_PrimitivePour.rebuildCopperRegions'
      && typeof ctx.host.pcb_PrimitivePour?.get === 'function'
      && typeof ctx.host.pcb_PrimitivePour?.getAllPrimitiveId === 'function';
    // Older V3 exposes several placeholder methods. Presence alone is not proof
    // that a method has an implementation, let alone that it works on this page.
    // V4's extension sandbox hides the global Function constructor; inspecting
    // the method itself remains available and does not invoke the host API.
    const source = native ? fn.toString() : '';
    const placeholder = native && /^[^{]*\{\s*(?:return\s*(?:undefined|void\s+0|!1|false|\[\])?\s*;?)?\s*\}$/.test(source);
    const minimum = /^pcb_Document\.auto(?:Routing|Layout)$/.test(path) ? '3.2.162' : null;
    const actualVersion = hostVersion?.match(/\d+\.\d+\.\d+/)?.[0];
    const tooOld = Boolean(minimum && actualVersion && actualVersion.split('.').map(Number)
      .reduce((result, value, index) => result || Math.sign(value - Number(minimum.split('.')[index])), 0) < 0);
    const supported = (native && !placeholder && !tooOld) || adapter;
    return {
      path,
      available: supported,
      present: native,
      implementation: placeholder ? 'placeholder' : native ? 'native' : adapter ? 'public-adapter' : 'unavailable',
      support: tooOld ? 'host-too-old' : placeholder ? 'unsupported-stub' : supported ? 'callable-unverified' : 'missing',
      minimum_host_version: minimum,
      beta: /^(?:sch|pcb)_Document\.auto(?:Routing|Layout)$/.test(path),
      ...(placeholder ? { evidence: 'Function body is empty or returns a constant empty/failure value; not invoked.' } : {}),
      ...(/^sch_Document\.auto(?:Routing|Layout)$/.test(path) ? { scope: 'Explicit schematic page UUIDs are required; results require source and connectivity read-back.' } : {}),
    };
  });
  return {
    runtime_version: ctx.version,
    host_version: hostVersion,
    methods,
    scoped_component_replacement: typeof eda.sch_SourcePrimitiveComponent?.replace === 'function',
    scoped_component_replacement_tails: typeof eda.sch_PrimitiveWire?.modify === 'function',
    scoped_component_replacement_nc: typeof eda.sch_PrimitiveComponent?.getAllPinsByPrimitiveId === 'function',
    scoped_switch_half_turn: typeof eda.sch_SourcePrimitiveComponent?.add === 'function',
    scoped_component_replacement_stage: typeof eda.sch_SourcePrimitiveComponent?.add === 'function'
      && typeof eda.sch_SourcePrimitiveComponent?.remove === 'function'
      && typeof eda.sch_PrimitiveComponent?.modify === 'function',
    probe: 'Read-only metadata and function inspection; no probed method was invoked.',
  };
}
