/* Command-space entry. No extension bootstrap, pairing, menu, socket or timers
 * that outlive a command. Each request is data supplied by the local service. */
import { createNativeInvoker, dispatchAction, SUPPORTED_ACTIONS } from './runtime/action-router';
import { Data, Host, LibraryCopySource, Request, RuntimeContext, encodeValue, decodeValue } from './runtime/context';

type Input = {
  request: Request;
  version: string;
  scope: string;
  project: string | null;
  tab: string | null;
};

function newState() {
  return {
    busy: false,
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
type State = ReturnType<typeof newState>;

async function currentDocument(): Promise<Data | null> {
  const info = await eda.dmt_SelectControl.getCurrentDocumentInfo();
  return info ? { id: info.uuid, tab_id: info.tabId, type: info.documentType, project_id: info.parentProjectUuid ?? null } : null;
}

export async function run(input: Input) {
  const { request, version, scope, project, tab } = input;
  if (!SUPPORTED_ACTIONS.includes(request.action) || !/^[a-f0-9]{32}$/.test(request.id)
      || !/^[a-f0-9]{64}$/.test(scope)) throw Error('Invalid native action');
  const root = globalThis as unknown as Data;
  const slot = '__exiaor_cli_session_v1';
  const previous = root[slot] as (State & { scope: string }) | undefined;
  if (previous?.busy) throw Error('Another CLI operation is still running');
  const state = previous?.scope === scope ? previous : { ...newState(), scope };
  root[slot] = state;
  if (state.recent.has(request.id)) throw Error('Duplicate request refused');
  state.recent.add(request.id);
  if (state.recent.size > 256) state.recent.delete(state.recent.values().next().value!);
  state.busy = true;
  let stage = 'checking_document';
  const p = request.parameters;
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
  context.invoke = createNativeInvoker(context);
  const envelope = { id: request.id, action: request.action, scope };
  try {
    const active = await currentDocument();
    const navigation = ['documents.activate', 'workspace.activate', 'document.activate'].includes(request.action);
    if (!navigation && p.document_id && request.action !== 'library.operation') {
      if (active?.id !== p.document_id || (project && active.project_id !== project)
          || (tab && active.tab_id !== tab)) throw Error('Active tab changed. Refresh sessions.');
    }
    const result = await dispatchAction(context, request);
    return { ...envelope, ok: true, stage, result: result ?? null, document: await currentDocument().catch(() => null) };
  } catch (error) {
    return { ...envelope, ok: false, stage, error: String(error).slice(0, 2048),
      document: await currentDocument().catch(() => null) };
  } finally {
    for (const timer of timers) clearTimeout(timer);
    state.busy = false;
  }
}
