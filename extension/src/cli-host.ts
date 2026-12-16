/* Command-space entry. No extension bootstrap, pairing, menu, socket or timers
 * that outlive a command. Each request is data supplied by the local service. */
import { dispatchAction, SUPPORTED_ACTIONS } from './runtime/action-router';
import { Data, Request } from './runtime/context';
import { createCommandContext, newState, State } from './runtime/command-context';

type Input = {
  request: Request;
  version: string;
  scope: string;
  project: string | null;
  tab: string | null;
};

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
  const p = request.parameters;
  const command = createCommandContext(state, p, project, version);
  const {context} = command;
  const envelope = { id: request.id, action: request.action, scope };
  // A closing library tab can leave the active-document getter unsettled.
  // Its command already polls the editor tree for actual tab disappearance.
  const responseDocument = () => request.action === 'library.operation' && p.mode === 'close'
    ? null : context.currentDocument().catch(() => null);
  try {
    const active = await context.currentDocument();
    const navigation = ['documents.activate', 'workspace.activate', 'document.activate'].includes(request.action);
    if (!navigation && p.document_id && request.action !== 'library.operation') {
      if (active?.id !== p.document_id || (project && active.project_id !== project)
          || (tab && active.tab_id !== tab)) throw Error('Active tab changed. Refresh sessions.');
    }
    const result = await dispatchAction(context, request);
    return { ...envelope, ok: true, stage: command.stage, result: result ?? null, document: await responseDocument() };
  } catch (error) {
    return { ...envelope, ok: false, stage: command.stage, error: String(error).slice(0, 2048),
      document: await responseDocument() };
  } finally {
    command.dispose();
  }
}
