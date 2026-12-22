import { readDocumentIdentity, type DocumentInventory } from '../../../src/exiaor_eda_mcp/data/current-document.js';
import { createNativeInvoker } from './action-router';
import { Data, Host, LibraryCopySource, RuntimeContext, encodeValue, decodeValue } from './context';

export function newState() {
  return {
    busy: false,
    selectionRequest: null as string | null,
    handles: new Map<string, object>(),
    libraryEditors: new Map<string, string>(),
    createdLibraryAssets: new Set<string>(),
    libraryCopySources: new Map<string, LibraryCopySource>(),
    libraryDeriveAttempts: new Set<string>(),
    pcbLocalGraphicAttempts: new Set<string>(),
    handleNumber: 0,
    recent: new Set<string>(),
  };
}
export type State = ReturnType<typeof newState>;

export function createCommandContext(state: State, p: Data, project: string | null, version: string, readOnly: boolean) {
  let inventory: DocumentInventory | undefined;
  async function currentDocument(): Promise<Data | null> {
    inventory = undefined;
    const info = await readDocumentIdentity(eda, readOnly, value => { inventory = value; });
    if (p.expected_library_uuid !== undefined && (!info || info.uuid !== p.document_id
        || info.documentType !== p.expected_library_type || info.parentProjectUuid != null
        || info.tabId !== p.document_id + '@' + p.expected_library_uuid
        || (info.parentLibraryUuid != null && info.parentLibraryUuid !== p.expected_library_uuid)))
      throw Error('Owned library editor changed. Review the original target.');
    return info ? { id: info.uuid, tab_id: info.tabId, type: info.documentType, project_id: info.parentProjectUuid ?? null } : null;
  }
  let stage = 'checking_document';
  const timers = new Set<ReturnType<typeof setTimeout>>();
  const context: RuntimeContext = {
    ...state,
    host: eda as unknown as Host, version,
    nextHandle: () => String(++state.handleNumber),
    clearHandles: () => state.handles.clear(),
    isRunning: () => state.busy, getGeneration: () => 1,
    isQuiet: () => state.busy,
    setCachedDocument: () => {},
    sendProgress: (_id, event) => { if (typeof event.stage === 'string') stage = event.stage; },
    runtimeTimeout: (_id, ms, callback, cancel) => {
      const timer = setTimeout(() => {
        timers.delete(timer);
        if (state.busy) callback(); else cancel();
      }, ms);
      timers.add(timer);
    },
    currentDocument,
    currentInventory: () => inventory,
    assertDocument: async id => {
      const doc = await currentDocument();
      if (id && doc?.id !== id) throw Error('Target document is no longer active');
      if (id && id === p.document_id && project && doc?.project_id !== project)
        throw Error('Target project is no longer active');
      return doc;
    },
    encode: (value, seen, depth) => encodeValue(context, value, seen, depth),
    decode: value => decodeValue(context, value),
    invoke: async () => { throw Error('Unavailable native invoker'); },
  };
  const invoke = createNativeInvoker(context);
  context.invoke = async (path, args) => {
    if (path === 'dmt_SelectControl.getCurrentDocumentInfo' && !args?.length)
      return readDocumentIdentity(eda, readOnly);
    if (inventory?.partial && ['dmt_Project.getCurrentProjectInfo', 'dmt_Schematic.getCurrentSchematicPageInfo',
        'dmt_EditorControl.getSplitScreenTree'].includes(path))
      throw Error('CURRENT_PAGE_ONLY: full directory unavailable. Use documents.list for the verified page.');
    return invoke(path, args);
  };
  return {
    context,
    get stage() { return stage; },
    dispose() {
      for (const timer of timers) clearTimeout(timer);
      timers.clear();
      state.busy = false;
    },
  };
}
