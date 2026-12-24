/* Declarative action router and guarded native API invoker for EXIAOR's EDA runtime. */
import {
  Data,
  Request,
  RuntimeContext,
  capabilities,
  objectData,
  projectNativeTabIdentities,
  validatePath,
  validateTabIdentityProjection,
} from './context';
import {
  activateDocument,
  clearCompletedProgress,
  closeDocument,
  documentReady,
  listDocuments,
  readBatch,
  schematicNative,
  snapshot,
} from './documents';
import { selection } from './selection';
import { libraryOperation } from './library-ops';
import {
  addLocalNpth,
  boardViaTarget,
  inspectLocalNpth,
  preservingPcbLocalGraphicSource,
  rejectPcbChildArtworkWrite,
} from './pcb-artwork';
import {
  preservingComponentPatch,
  preservingNetPortGeometry,
  replacementSource,
  scopedComponentReplacement,
  scopedReplacementStage,
  scopedReplacementTails,
  setPinNoConnect,
  verifiedWirePatch,
} from './schematic-mutations';

export type ActionHandler = (ctx: RuntimeContext, request: Request) => Promise<unknown>;

export function createNativeInvoker(ctx: RuntimeContext): (path: string, args?: unknown[]) => Promise<unknown> {
  return async function invoke(path: string, args: unknown[] = []): Promise<unknown> {
    validatePath(path);
    if (path === 'sch_PrimitiveComponent.modify') return preservingComponentPatch(ctx, args);
    if (path === 'sch_PrimitiveWire.modify') return verifiedWirePatch(ctx, args);
    await rejectPcbChildArtworkWrite(ctx, path, args);
    const [owner, method] = path.split('.');
    const service = ctx.host[owner];
    const fn = service?.[method];
    if (path === 'pcb_PrimitivePour.rebuildCopperRegions' && typeof fn !== 'function') {
      const ids = (args[0] ?? await eda.pcb_PrimitivePour.getAllPrimitiveId()) as string[];
      if (!Array.isArray(ids) || ids.length > 100 || ids.some(id => typeof id !== 'string')) throw new Error('Invalid pour IDs');
      const regions = [];
      for (const id of ids) {
        const pour = await eda.pcb_PrimitivePour.get(id);
        if (!pour || typeof pour.rebuildCopperRegion !== 'function') throw new Error('Public pour rebuild is unavailable');
        const region = await pour.rebuildCopperRegion();
        if (region) regions.push(region);
      }
      return regions;
    }
    if (typeof fn !== 'function') throw new Error(`Official API is unavailable: ${path}`);
    return await fn.apply(service, args.map(item => ctx.decode(item)));
  };
}

async function handleApiCall(ctx: RuntimeContext, request: Request): Promise<unknown> {
  const p = request.parameters;
  if (/^(?:sch|pcb|dmt)_Source/.test(String(p.path)) && !/\.(?:get|is|search)[A-Z]/.test(String(p.path)))
    throw new Error('Source API mutations require a scoped workflow; raw source writes are not document-scoped');
  const tabIdentityProjection = validateTabIdentityProjection(p.result_projection, p.path, p.args);
  if (p.document_write_only) {
    const current = await ctx.assertDocument(p.document_id);
    if (!current || ![1, 3].includes(Number(current.type))
        || (String(p.path).startsWith('sch_') && Number(current.type) !== 1)
        || (String(p.path).startsWith('pcb_') && Number(current.type) !== 3))
      throw new Error('Raw schematic/PCB writes cannot modify library editor documents');
  }
  const projectWrite = /^dmt_/.test(String(p.path)) && !/\.(?:get|is|search)[A-Z]/.test(String(p.path));
  const assertProject = async (): Promise<void> => {
    if (!p.project_id) throw new Error('Document management writes require an explicit project_id');
    const project = objectData(await ctx.invoke('dmt_Project.getCurrentProjectInfo'));
    if (project.uuid !== p.project_id) throw new Error('Active project differs from the requested document management target');
  };
  if (projectWrite) await assertProject();
  if (['sch_Drc.check', 'sch_Netlist.getNetlist', 'sch_ManufactureData.getNetlistFile'].includes(String(p.path))) {
    const document = await ctx.assertDocument(p.document_id);
    const native = await schematicNative(ctx, { document_id: p.document_id, project_id: p.project_id ?? document?.project_id, mode: 'canvas' });
    if ((native.canvas as Data).state !== 'ready')
      throw new Error('原理图画布尚未确认与源数据一致，未派发设计检查或网表读取。');
  }
  const nativeSchematic = /^sch_Document\.auto(?:Routing|Layout)$/.test(String(p.path));
  if (nativeSchematic) {
    // The official V3 implementation treats uuids as PAGE identities. Omitting
    // this field can process every open schematic, across the caller's scope.
    const args = p.args as unknown[] | undefined;
    const props = objectData(args?.[0]);
    if (!p.document_id || !Array.isArray(props.uuids) || props.uuids.length !== 1 || props.uuids[0] !== p.document_id) {
      throw new Error('Native schematic automation requires uuids: [document_id]; unscoped or multi-page calls are refused');
    }
    const doc = await ctx.assertDocument(p.document_id);
    if (Number(doc?.type) !== 1) throw new Error('Native schematic automation requires a schematic page');
    await assertProject();
    const report = capabilities(ctx, { paths: [String(p.path)] });
    if (!(report.methods as Data[])[0].available)
      throw new Error(`Native schematic automation is unsupported: ${String((report.methods as Data[])[0].support)}`);
  }
  const apiArgs = [...((p.args ?? []) as unknown[])];
  if (p.path === 'pcb_PrimitiveVia.modify' || p.path === 'pcb_PrimitiveVia.delete')
    apiArgs[0] = await boardViaTarget(ctx, p.document_id, apiArgs[0], p.path === 'pcb_PrimitiveVia.delete');
  let exportScope: Data | undefined;
  if (p.path === 'sch_ManufactureData.getExportDocumentFile'
      && /^3\.2\.149(?:\.|$)/.test(String(eda.sys_Environment.getEditorCurrentVersion()))) {
    // This host's USe never rejects when RSe throws on an unknown scope.
    // The newer SDK label is otherwise treated as a nonexistent schematic UUID.
    const requested = apiArgs[3];
    if (requested === 'Current Schematic Page') {
      apiArgs[3] = 'Current Page';
      exportScope = { requested, effective: 'Current Page', host_compatibility: '3.2.149' };
    } else if (requested != null && !['Current Page', 'Current Page Selected Items', 'Current Schematic', 'All Schematic'].includes(String(requested))) {
      const currentSchematic = objectData(await ctx.invoke('dmt_Schematic.getCurrentSchematicInfo'));
      if (typeof requested !== 'string' || requested !== currentSchematic.uuid)
        throw new Error('Unsupported export scope on EDA 3.2.149; use Current Page or Current Schematic. No native export was started.');
    }
  }
  ctx.sendProgress(request.id, { stage: 'calling_api', path: p.path });
  if (p.marker_conversion !== undefined) {
    if (p.marker_conversion !== true || p.path !== 'sys_FileManager.setDocumentSource'
        || p.expected_document_type !== 1 || !p.expected_tab_id
        || apiArgs.length !== 1 || typeof apiArgs[0] !== 'string' || !apiArgs[0])
      throw Error('Invalid marker conversion source handoff');
    const epoch = ctx.getGeneration();
    const before = await ctx.assertDocument(p.document_id);
    if (before?.tab_id !== p.expected_tab_id) throw Error('Marker conversion tab changed');
    await replacementSource(ctx, p, before, epoch);
  }
  const value = p.document_write_only && p.path === 'lib_Footprint.updateDocumentSource'
    ? await preservingPcbLocalGraphicSource(ctx, apiArgs, p) : await ctx.invoke(String(p.path), apiArgs);
  if (projectWrite || nativeSchematic) await assertProject();
  ctx.sendProgress(request.id, { stage: 'encoding_result', path: p.path });
  const result = await ctx.encode(tabIdentityProjection ? projectNativeTabIdentities(value) : value);
  if (p.path === 'sch_ManufactureData.getExportDocumentFile' && objectData(result).kind === 'file') {
    if (exportScope) (result as Data).export_scope = exportScope;
    try {
      (result as Data).progress_cleanup = await clearCompletedProgress(ctx, p, true);
    } catch (error) {
      // Keep the completed File available. A cleanup failure is not a reason
      // to replay an export or abandon a still-running native operation.
      (result as Data).progress_cleanup = { state: 'failed', error: String(error), content_write: false };
    }
    ctx.sendProgress(request.id, { stage: 'export_progress_cleanup', cleanup: (result as Data).progress_cleanup });
  }
  const expected = p.path === 'dmt_EditorControl.openDocument' ? (p.args as unknown[])?.[0] : p.document_id;
  try {
    await ctx.assertDocument(expected);
  } catch (error) {
    const nativeId = objectData(result).PrimitiveId;
    const identifier = (candidate: unknown): candidate is string =>
      typeof candidate === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(candidate);
    if (/^(?:sch|pcb)_Primitive[A-Za-z]{1,48}\.create$/.test(String(p.path))
        && identifier(nativeId) && identifier(expected)) {
      let observed: string | null = null;
      try { const current = await ctx.currentDocument(); if (identifier(current?.id)) observed = current.id; } catch { /* Unknown focus stays null. */ }
      // The native writer returned this identity before the postcondition
      // failed. This is audit evidence, not proof of the actual creation page.
      const effect = { primitive_id: nativeId, api_path: String(p.path), expected_document_id: expected, observed_document_id: observed };
      throw new Error(`${String(error)}\nEXIAOR_EDA_MCP_NATIVE_EFFECT_V1=${JSON.stringify(effect)}`);
    }
    throw error;
  }
  return result;
}

const DIRECT_ACTIONS: Record<string, ActionHandler> = {
  'documents.ready': (ctx, req) => documentReady(ctx, req.parameters),
  'schematic.native': (ctx, req) => schematicNative(ctx, req.parameters),
  'schematic.component.replace': (ctx, req) => scopedComponentReplacement(ctx, req.parameters),
  'schematic.component.replace_stage': (ctx, req) => scopedReplacementStage(ctx, req.parameters),
  'schematic.component.replace_tails': (ctx, req) => scopedReplacementTails(ctx, req.parameters),
  'pcb.local_npth.inspect': (ctx, req) => inspectLocalNpth(ctx, req.parameters),
  'pcb.local_npth.apply': (ctx, req) => addLocalNpth(ctx, req.parameters),
  'api.capabilities': async (ctx, req) => capabilities(ctx, req.parameters),
  'library.operation': (ctx, req) => libraryOperation(ctx, req.parameters),
  'documents.list': (ctx, req) => listDocuments(ctx, req.parameters),
  'document.list': (ctx, req) => listDocuments(ctx, req.parameters),
  'workspace.list': (ctx, req) => listDocuments(ctx, req.parameters),
  'documents.activate': (ctx, req) => activateDocument(ctx, req.parameters),
  'document.activate': (ctx, req) => activateDocument(ctx, req.parameters),
  'workspace.activate': (ctx, req) => activateDocument(ctx, req.parameters),
  'documents.close': (ctx, req) => closeDocument(ctx, req.parameters),
};

const PROGRESS_PRECHECK_ACTIONS: Record<string, ActionHandler> = {
  'api.read_batch': (ctx, req) => readBatch(ctx, req.parameters),
  snapshot: (ctx, req) => snapshot(ctx, req.parameters),
};

const DOCUMENT_SCOPED_ACTIONS: Record<string, ActionHandler> = {
  'ui.recover_progress': async (ctx, req) => {
    const p = req.parameters;
    if (typeof p.project_id !== 'string' || !p.project_id) throw new Error('Progress recovery requires an explicit project');
    return clearCompletedProgress(ctx, p, false);
  },
  'api.call': handleApiCall,
  'selection.read': selection,
  'selection.set': selection,
  'netport.geometry': async (ctx, req) => {
    const p = req.parameters;
    const result = await preservingNetPortGeometry(ctx, p);
    await ctx.assertDocument(p.document_id);
    return ctx.encode(result);
  },
  'network_marker.rotation': async (ctx, req) => {
    const p = req.parameters;
    if (!['netport', 'netflag'].includes(String(p.component_type)) || typeof p.rotation !== 'number' || !Number.isFinite(p.rotation))
      throw new Error('A matching native network marker and finite rotation are required');
    const result = await preservingNetPortGeometry(ctx, { ...p, pose: { rotation: p.rotation } }, String(p.component_type));
    await ctx.assertDocument(p.document_id);
    return ctx.encode(result);
  },
  'pin.no_connect': (ctx, req) => setPinNoConnect(ctx, req.parameters),
  review: async (ctx, req) => {
    const p = req.parameters;
    const document = await ctx.assertDocument(p.document_id);
    const kind = p.kind === 'pcb' ? 'pcb' : 'sch';
    const drc = await ctx.encode(await ctx.invoke(`${kind}_Drc.check`, [false, false, true]));
    const netlist = await ctx.encode(await ctx.invoke(`${kind}_ManufactureData.getNetlistFile`));
    await ctx.assertDocument(document?.id);
    return { document, drc, netlist };
  },
};

export const SUPPORTED_ACTIONS: readonly string[] = Object.freeze([
  ...Object.keys(DIRECT_ACTIONS),
  ...Object.keys(PROGRESS_PRECHECK_ACTIONS),
  ...Object.keys(DOCUMENT_SCOPED_ACTIONS),
]);

const READ_ONLY_ACTIONS = new Set([
  'selection.read',
  'api.read_batch',
  'api.capabilities',
  'snapshot',
  'documents.list',
  'document.list',
  'workspace.list',
  'documents.ready',
  'schematic.native',
  'ui.recover_progress',
]);

export function isReadOnlyRequest(request: Request): boolean {
  // UI recovery must be able to report busy while a timed-out read is still
  // draining. Its own guard forbids clearing progress in that situation.
  const nativeNetlist = request.action === 'api.call' &&
    ['sch_Netlist.getNetlist', 'sch_ManufactureData.getNetlistFile'].includes(String(request.parameters?.path));
  return !nativeNetlist && (READ_ONLY_ACTIONS.has(request.action)
    || (request.action === 'api.call' && /\.(get|is|search)[A-Z]/.test(String(request.parameters?.path))));
}

export async function dispatchAction(ctx: RuntimeContext, request: Request): Promise<unknown> {
  const direct = DIRECT_ACTIONS[request.action];
  if (direct) return await direct(ctx, request);
  const p = request.parameters;
  ctx.sendProgress(request.id, { stage: 'checking_document', path: p.path });
  const precheck = PROGRESS_PRECHECK_ACTIONS[request.action];
  if (precheck) return await precheck(ctx, request);
  await ctx.assertDocument(p.document_id);
  const scoped = DOCUMENT_SCOPED_ACTIONS[request.action];
  if (scoped) return await scoped(ctx, request);
  throw new Error(`Unknown EXIAOR action: ${request.action}`);
}
