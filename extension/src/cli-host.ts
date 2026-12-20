/* Command-space entry. No extension bootstrap, pairing, menu, socket or timers
 * that outlive a command. Each request is data supplied by the local service. */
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

export async function run(input: Input) {
  const { request, version, scope, project, tab } = input;
  if (!SUPPORTED_ACTIONS.includes(request.action) || !/^[a-f0-9]{32}$/.test(request.id)
      || !/^[a-f0-9]{64}$/.test(scope)) throw Error('Invalid native action');
  const root = globalThis as unknown as Data;
  // Never clear a previous command or reuse its handles. Only an exact local
  // receipt for a stalled directory read permits a separate, read-only probe.
  const main = root.__exiaor_cli_session_v1 as (State & { scope: string }) | undefined;
  const slot = main?.busy ? '__exiaor_cli_discovery_v1' : '__exiaor_cli_session_v1';
  if (main?.busy) {
    const allowed = ['documents.list', 'document.list', 'workspace.list', 'documents.ready'].includes(request.action)
      || (request.action === 'api.call' && [
        'dmt_SelectControl.getCurrentDocumentInfo', 'dmt_Project.getCurrentProjectInfo',
        'dmt_EditorControl.getSplitScreenTree', 'dmt_Schematic.getCurrentSchematicPageInfo',
        'dmt_Schematic.getCurrentSchematicInfo', 'sys_FileManager.getDocumentSource',
      ].includes(String(request.parameters.path)) && !(request.parameters.args as unknown[] | undefined)?.length);
    if (!input.stalledRead || !/^[a-f0-9]{32}$/.test(input.stalledRead)
        || main.scope === scope || [...main.recent].at(-1) !== input.stalledRead)
      throw Error('Another CLI operation is still running');
    if (!allowed) return {id: request.id, action: request.action, scope, document: null, ok: false,
      stage: 'checking_document', error: 'Previous discovery is still pending. Only document reads are available.'};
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
    command.dispose();
  }
}
