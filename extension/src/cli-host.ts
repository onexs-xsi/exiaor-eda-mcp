/* Command-space entry. No extension bootstrap, pairing, menu, socket or timers
 * that outlive a command. Each request is data supplied by the local service. */
import { sha256 } from '@noble/hashes/sha2.js';
import { bytesToHex, utf8ToBytes } from '@noble/hashes/utils.js';
import { dispatchAction, isReadOnlyRequest, SUPPORTED_ACTIONS } from './runtime/action-router';
import { Data, Request } from './runtime/context';
import { createCommandContext, newState, State } from './runtime/command-context';

type Input = {
  request: Request;
  version: string;
  scope: string;
  project: string | null;
  tab: string | null;
  stalledRead?: string;
};

// The official bridge can replace multibyte characters in a large JSON
// message while leaving the JSON valid. Verify before dispatch and encode
// the whole response here, including nested source strings and errors.
export async function run(frame: { json: string; sha256: string }) {
  if (typeof frame?.json !== 'string' || /[^\x00-\x7f]/.test(frame.json)
      || bytesToHex(sha256(utf8ToBytes(frame.json))) !== frame.sha256)
    throw Error('Invalid CLI request frame');
  const outcome = await dispatch(JSON.parse(frame.json));
  const bytes = utf8ToBytes(JSON.stringify(outcome));
  let binary = '';
  for (let i = 0; i < bytes.length; i += 8192)
    binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return { base64: btoa(binary), sha256: bytesToHex(sha256(bytes)) };
}

async function dispatch(input: Input) {
  const { request, version, scope, tab } = input;
  if (!SUPPORTED_ACTIONS.includes(request.action) || !/^[a-f0-9]{32}$/.test(request.id)
      || !/^[a-f0-9]{64}$/.test(scope)) throw Error('Invalid native action');
  const root = globalThis as unknown as Data;
  // Never clear a previous command or reuse its handles. A pending selection
  // may only overlap independent reads in the separate discovery context.
  const main = root.__exiaor_cli_session_v1 as (State & { scope: string }) | undefined;
  const slot = main?.busy ? '__exiaor_cli_discovery_v1' : '__exiaor_cli_session_v1';
  if (main?.busy) {
    const allowed = ['documents.list', 'document.list', 'workspace.list', 'documents.ready'].includes(request.action)
      || (request.action === 'api.call' && [
        'dmt_SelectControl.getCurrentDocumentInfo', 'dmt_Project.getCurrentProjectInfo',
        'dmt_EditorControl.getSplitScreenTree', 'dmt_Schematic.getCurrentSchematicPageInfo',
        'dmt_Schematic.getCurrentSchematicInfo', 'sys_FileManager.getDocumentSource',
      ].includes(String(request.parameters.path)) && !(request.parameters.args as unknown[] | undefined)?.length);
    const latest = [...main.recent].at(-1);
    const selecting = !!main.selectionRequest && main.selectionRequest === latest;
    const searching = selecting && request.action === 'api.call' &&
      ['lib_Device.get', 'lib_Device.search', 'lib_Device.searchByProperties'].includes(String(request.parameters.path));
    if (!selecting && (!input.stalledRead || !/^[a-f0-9]{32}$/.test(input.stalledRead)
        || main.scope === scope || latest !== input.stalledRead))
      throw Error('Another CLI operation is still running');
    if (main.recent.has(request.id)) throw Error('Duplicate request refused');
    if (!allowed && !searching) return {id: request.id, action: request.action, scope, document: null, ok: false,
      stage: 'checking_document', error: selecting ? 'Selection pending. Only document reads and device lookup are available.'
        : 'Previous discovery is still pending. Only document reads are available.'};
  }
  const previous = root[slot] as (State & { scope: string }) | undefined;
  const reading = root.__exiaor_cli_discovery_v1 as State | undefined;
  if (previous?.busy || reading?.busy) throw Error('Another CLI operation is still running');
  const state = previous?.scope === scope ? previous : { ...newState(), scope };
  root[slot] = state;
  if (state.recent.has(request.id)) throw Error('Duplicate request refused');
  state.recent.add(request.id);
  if (state.recent.size > 256) state.recent.delete(state.recent.values().next().value!);
  state.busy = true;
  const p = request.parameters;
  // A library coordinator key is not a parentProjectUuid. Only internally
  // pinned library calls can replace it with an exact asset/tab/type check.
  const library = p.expected_library_uuid;
  const libraryCall = library !== undefined || p.expected_library_type !== undefined;
  const project = libraryCall ? null : input.project;
  const selectionOnly = request.action === 'selection.set' || (request.action === 'api.call' &&
    ['sch_SelectControl.doSelectPrimitives', 'sch_SelectControl.clearSelected',
     'pcb_SelectControl.doSelectPrimitives', 'pcb_SelectControl.clearSelected',
     'dmt_EditorControl.zoomToSelectedPrimitives'].includes(String(p.path)));
  state.selectionRequest = selectionOnly ? request.id : null;
  // No independent page evidence for writes, navigation or side-effecting exports.
  const readOnly = isReadOnlyRequest(request) && !['ui.recover_progress', 'schematic.native'].includes(request.action)
    && !String(p.path).includes('ManufactureData.');
  const command = createCommandContext(state, p, project, version, readOnly);
  const {context} = command;
  const envelope = { id: request.id, action: request.action, scope };
  // A closing library tab can leave the active-document getter unsettled.
  // Its command already polls the editor tree for actual tab disappearance.
  let checked = false;
  const responseDocument = () => !checked || request.action === 'library.operation' && p.mode === 'close'
    ? null : context.currentDocument().catch(() => null);
  try {
    if (libraryCall && (request.action !== 'api.call' || typeof library !== 'string' || !library
        || input.project !== 'library:' + library || p.project_id !== undefined || p.expected_tab_id !== undefined
        || typeof p.document_id !== 'string' || !p.document_id || tab !== p.document_id + '@' + library
        || (p.expected_library_type !== 2 && p.expected_library_type !== 4)))
      throw Error('Invalid owned library editor scope');
    const active = await context.currentDocument();
    checked = true;
    const navigation = ['documents.activate', 'workspace.activate', 'document.activate'].includes(request.action);
    if (!navigation && p.document_id && request.action !== 'library.operation') {
      if (active?.id !== p.document_id || (project && active.project_id !== project)
          || (tab && active.tab_id !== tab)) throw Error('Active tab changed. Refresh sessions.');
    }
    const verifyPinned = (doc: Data | null) => {
      if (p.expected_tab_id !== undefined && (!doc || !project || !p.document_id || doc.id !== p.document_id
          || doc.project_id !== project || doc.tab_id !== p.expected_tab_id || doc.type !== p.expected_document_type))
        throw Error('Pinned document changed. Review the original target.');
    };
    verifyPinned(active);
    const pageOnly = context.currentInventory?.()?.partial;
    const result = await dispatchAction(context, request);
    const document = await responseDocument();
    if (pageOnly && (!active || !document || document.id !== active.id || document.tab_id !== active.tab_id ||
        document.project_id !== active.project_id || document.type !== 1))
      throw Error('Active schematic changed during the read. Refresh sessions.');
    verifyPinned(document);
    return { ...envelope, ok: true, stage: command.stage, result: result ?? null, document };
  } catch (error) {
    return { ...envelope, ok: false, stage: command.stage, error: String(error).slice(0, 2048),
      document: await responseDocument() };
  } finally {
    state.selectionRequest = null;
    command.dispose();
  }
}
