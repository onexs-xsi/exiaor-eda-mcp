/* Document readiness, tab navigation, batched reads, snapshot, and progress cleanup adapters. */
import { Data, RuntimeContext, mapReads, objectData, stableValue, textField } from './context';

export async function nativeReady(ctx: RuntimeContext, projectId: string, documentId?: string, tabId?: string): Promise<Data> {
  const started = Date.now();
  // getReadyState describes the data model only. The current host's native
  // waiter also joins asynchronous project-tree rebuilds after management calls.
  const treeReady = await ctx.invoke('dmt_Project.waitForReady', [projectId, 12000]);
  if (treeReady !== true) throw new Error('EDA project/tree readiness was not confirmed; no open or write was retried.');
  async function verifyTarget(): Promise<void> {
    const current = await ctx.currentDocument();
    if (!current || current.id !== documentId || current.project_id !== projectId || tabId && current.tab_id !== tabId)
      throw new Error('Native readiness target changed; no engineering action was started.');
  }
  let documentWaited = true;
  if (documentId) {
    await verifyTarget();
    documentWaited = await ctx.invoke('dmt_EditorControl.waitForDocumentReady',
      [tabId || documentId, Math.max(1, 12000 - (Date.now() - started))]) === true;
  }
  const projectState = await ctx.invoke('dmt_Project.getReadyState', [projectId]);
  const documentState = documentId ? await ctx.invoke('dmt_EditorControl.getDocumentReadyState', [tabId || documentId]) : null;
  if (documentId) await verifyTarget();
  const states = documentId ? [projectState, documentState] : [projectState];
  if (states.some(state => !['notLoaded', 'loading', 'ready', 'failed'].includes(String(state))))
    throw new Error('EDA returned an unknown native readiness state; no engineering action was started.');
  if (states.includes('failed'))
    throw new Error('EDA reports that the requested project/document failed to load; no open or write was retried.');
  if (!documentWaited || states.some(state => state !== 'ready'))
    throw new Error(`EDA native readiness timed out (${String(projectState)}/${String(documentState)}); no open or write was retried.`);
  return {
    method: 'native_project_and_document_ready',
    project_tree_ready: true,
    project_state: projectState,
    document_state: documentState,
    polls: 1,
    persistence_verified: false,
  };
}

export async function documentReady(ctx: RuntimeContext, p: Data): Promise<Data> {
  const id = textField(p.document_id), projectId = textField(p.project_id), tabId = textField(p.tab_id);
  if (!id || !projectId) throw new Error('Native readiness requires an explicit project and document.');
  const before = await ctx.currentDocument();
  if (!before || before.id !== id || before.project_id !== projectId || tabId && before.tab_id !== tabId)
    throw new Error('Native readiness requires the exact already-active project/document.');
  const readiness = await nativeReady(ctx, projectId, id, String(before.tab_id));
  const current = await ctx.currentDocument();
  if (!current || current.id !== id || current.project_id !== projectId || current.tab_id !== before.tab_id)
    throw new Error('Document identity changed while checking native readiness.');
  ctx.setCachedDocument(current);
  return { current, readiness };
}

/** Read-only current-host operations absent from the published type package. */
export async function schematicNative(ctx: RuntimeContext, p: Data): Promise<Data> {
  const id = textField(p.document_id), projectId = textField(p.project_id);
  const mode = p.mode;
  if (!id || !projectId || !['canvas', 'persist', 'review'].includes(String(mode)))
    throw new Error('Native schematic checks require an explicit project, document and mode.');
  const before = await ctx.assertDocument(id);
  const epoch = ctx.getGeneration();
  if (!before || before.type !== 1 || before.project_id !== projectId || !before.tab_id)
    throw new Error('Native schematic checks require the exact active schematic tab.');
  async function verifyTarget(): Promise<void> {
    const current = await ctx.assertDocument(id);
    if (epoch !== ctx.getGeneration() || !current || current.type !== 1 || current.project_id !== projectId || current.tab_id !== before?.tab_id)
      throw new Error('Active schematic changed during the native check.');
  }
  const result: Data = { document: before };
  if (mode === 'persist') {
    const docs = p.doc_ids;
    if (!Array.isArray(docs) || docs.length > 100 || !docs.includes(id)
        || new Set(docs).size !== docs.length || docs.some(doc => typeof doc !== 'string' || !doc || doc.length > 128))
      throw new Error('Persistence wait requires the explicit verified save scope.');
    const reply = await ctx.invoke('sch_SourceDocument.waitForPersistReady',
      [{ projectId, docIds: docs, timeoutMs: 12000 }]) as { ok?: boolean; value?: Data; error?: Data } | undefined;
    await verifyTarget();
    result.persistence = reply?.ok === true && typeof reply.value?.waitedMs === 'number'
      && Number.isFinite(reply.value.waitedMs) && reply.value.waitedMs >= 0
      && (reply.value.notApplicable === undefined || typeof reply.value.notApplicable === 'boolean')
      ? { state: reply.value.notApplicable === true ? 'not_applicable' : 'persisted', waited_ms: reply.value.waitedMs }
      : { state: 'unconfirmed', error_code: reply?.error?.code ?? null };
    return result;
  }
  const canvas = await ctx.invoke('sch_Document.waitForAllDocsConsistent',
    [{ timeoutMs: 8000 }]) as { ok?: boolean; timeout?: boolean; startTime?: number; endTime?: number } | undefined;
  await verifyTarget();
  result.canvas = {
    state: canvas?.ok === true ? 'ready' : canvas?.timeout === true ? 'timeout' : 'unavailable',
    elapsed_ms: typeof canvas?.startTime === 'number' && typeof canvas.endTime === 'number'
      ? Math.max(0, canvas.endTime - canvas.startTime) : null,
  };
  if (mode === 'canvas') return result;

  const persistence = await ctx.invoke('sch_SourceDocument.getPersistState', [{ projectId }]) as { ok?: boolean; value?: Data } | undefined;
  await verifyTarget();
  const state = persistence?.value;
  result.persistence = persistence?.ok === true && state?.isFolder === false ? { state: 'non_folder' }
    : persistence?.ok === true && state?.isFolder === true && Array.isArray(state.pendingDocs)
      && typeof state.pendingManifest === 'boolean'
      ? {
          state: state.pendingDocs.length || state.pendingManifest ? 'pending' : 'idle',
          pending_documents: state.pendingDocs.length,
          pending_manifest: state.pendingManifest,
        }
      : { state: 'unconfirmed' };
  if (canvas?.ok !== true) {
    result.overlaps = { state: 'not_checked' };
    return result;
  }
  const overlap = await ctx.invoke('sch_Document.checkComponentOverlaps') as Data | undefined;
  await verifyTarget();
  if (overlap?.pageUuid !== id || !Number.isSafeInteger(overlap.checkedCount) || Number(overlap.checkedCount) < 0
      || !Array.isArray(overlap.overlaps) || !Array.isArray(overlap.uncheckedComponents))
    throw new Error('Native overlap result did not prove coverage for the active schematic.');
  result.overlaps = {
    state: overlap.uncheckedComponents.length ? 'incomplete' : overlap.overlaps.length ? 'findings' : 'clear',
    checked: overlap.checkedCount,
    count: overlap.overlaps.length,
    unchecked: overlap.uncheckedComponents.length,
    pairs: await ctx.encode(overlap.overlaps.slice(0, 25)),
    unchecked_components: await ctx.encode(overlap.uncheckedComponents.slice(0, 25)),
  };
  await verifyTarget();
  return result;
}

export async function listDocuments(ctx: RuntimeContext, p: Data): Promise<Data> {
  const warnings: string[] = [];
  const current = await ctx.currentDocument();
  const optionalRead = async (path: string, args: unknown[] = []): Promise<unknown> => {
    try { return await ctx.invoke(path, args); }
    catch (error) { warnings.push(`${path}: ${String(error)}`); return undefined; }
  };
  const [projectValue, treeValue] = await Promise.all([
    optionalRead('dmt_Project.getCurrentProjectInfo'), optionalRead('dmt_EditorControl.getSplitScreenTree'),
  ]);
  const projectInfo = objectData(projectValue);
  const currentProjectId = textField(projectInfo.uuid);
  const projects = new Map<string, Data>();
  const documents = new Map<string, Data>();
  const tabs: Data[] = [];
  const addProject = (value: Data, complete = false): Data | undefined => {
    const id = textField(value.uuid) ?? textField(value.id);
    if (!id) return;
    const existing = projects.get(id);
    if (existing) return existing;
    const entry: Data = {
      id,
      name: textField(value.friendlyName) ?? textField(value.name) ?? id,
      team_id: textField(value.teamUuid),
      current: id === currentProjectId,
      documents: [],
      documents_complete: complete,
    };
    projects.set(id, entry);
    return entry;
  };
  const addDocument = (value: Data): void => {
    const id = textField(value.id), projectId = textField(value.project_id);
    if (!id || !projectId) return;
    const key = `${projectId}\u0000${id}`;
    const existing = documents.get(key);
    if (existing) { Object.assign(existing, value); return; }
    const entry = { ...value, uuid: id };
    documents.set(key, entry);
    const project = projects.get(projectId) ?? addProject({ id: projectId });
    (project!.documents as Data[]).push(entry);
  };
  addProject(projectInfo, Array.isArray(projectInfo.data));
  const visitItem = (raw: unknown, inherited: Data = {}): void => {
    const item = objectData(raw);
    const projectId = textField(item.parentProjectUuid) ?? textField(inherited.project_id) ?? currentProjectId;
    if (item.itemType === 'Board') {
      visitItem(item.schematic, { project_id: projectId, board_id: item.uuid, board_name: item.name });
      visitItem(item.pcb, { project_id: projectId, board_id: item.uuid, board_name: item.name });
    } else if (item.itemType === 'Schematic' || item.itemType === 'CBB Schematic') {
      for (const [index, page] of (Array.isArray(item.page) ? item.page : []).entries()) {
        visitItem(page, { ...inherited, project_id: projectId, schematic_id: item.uuid, schematic_name: item.name, page_index: index + 1 });
      }
    } else {
      const type = item.itemType === 'Schematic Page' ? 1 : ['PCB', 'CBB PCB'].includes(String(item.itemType)) ? 3 : item.itemType === 'Panel' ? 26 : null;
      if (type !== null && projectId) {
        addDocument({
          ...inherited,
          id: item.uuid,
          name: item.name,
          project_id: projectId,
          schematic_id: textField(item.parentSchematicUuid) ?? inherited.schematic_id ?? null,
          type,
          opened: false,
          tab_id: null,
          active: current?.id === item.uuid && current?.project_id === projectId,
        });
      }
    }
  };
  for (const item of Array.isArray(projectInfo.data) ? projectInfo.data : []) visitItem(item);
  const visitTabs = (raw: unknown): void => {
    const node = objectData(raw);
    for (const child of Array.isArray(node.children) ? node.children : []) visitTabs(child);
    for (const rawTab of Array.isArray(node.tabs) ? node.tabs : []) {
      const tab = objectData(rawTab), data = objectData(tab.data);
      const tabId = textField(tab.tabId);
      if (!tabId) continue;
      // V3's public getSplitScreenTree returns extra data.pid/doctype fields.
      // The official getCurrentDocumentInfo implementation uses the same
      // tabId.split('@')[0] convention. No internal RPC is called here.
      const type = typeof tab.documentType === 'number' ? tab.documentType : data.doctype;
      const documentId = textField(tab.uuid) ?? textField(tab.documentUuid)
        ?? ([1, 3, 26, 8, 9].includes(Number(type)) ? tabId.split('@')[0] : null);
      const known = [...documents.values()].filter(doc => doc.id === documentId);
      const projectId = textField(tab.parentProjectUuid) ?? textField(data.pid)
        ?? (current?.tab_id === tabId ? textField(current.project_id) : null)
        ?? (known.length === 1 ? textField(known[0].project_id) : null);
      const entry = {
        tab_id: tabId,
        title: tab.title ?? tabId,
        type: type ?? null,
        document_id: documentId,
        project_id: projectId,
        active: current?.tab_id === tabId,
        split_screen_id: node.id ?? null,
        unsaved: tab.isUnSaved === true || tab.isUnSaved === 1 ? true
          : tab.isUnSaved === false || tab.isUnSaved === 0 ? false : null,
      };
      tabs.push(entry);
      if (documentId && projectId && [1, 3, 26, 8, 9].includes(Number(type))) {
        const existing = documents.get(`${projectId}\u0000${documentId}`);
        addDocument({
          id: documentId,
          name: existing?.name ?? tab.title ?? documentId,
          project_id: projectId,
          type,
          opened: true,
          tab_id: tabId,
          active: entry.active,
          schematic_id: existing?.schematic_id ?? textField(data['data-schematic-uuid']),
          schematic_name: existing?.schematic_name ?? textField(data.schematicName),
        });
      }
    }
  };
  visitTabs(treeValue);
  if (current?.id && current?.project_id && !documents.has(`${current.project_id}\u0000${current.id}`)) {
    addDocument({ ...current, name: current.id, opened: true, active: true });
  }
  let project_page: Data | undefined;
  if (p.include_projects !== false) {
    const limit = Math.max(1, Math.min(100, Number(p.project_limit) || 50));
    const values = await optionalRead('dmt_Project.getAllProjectsUuid', [
      textField(p.team_id) ?? textField(projectInfo.teamUuid) ?? undefined,
      textField(p.folder_id) ?? undefined, textField(p.workspace_id) ?? undefined,
    ]);
    const ids = Array.isArray(values) ? [...new Set(values.filter((id): id is string => typeof id === 'string' && !!id))] : [];
    const offset = Number(p.project_offset ?? 0);
    if (!Number.isSafeInteger(offset) || offset < 0 || offset > ids.length ||
        (offset && (!p.project_anchor || ids[offset - 1] !== p.project_anchor)))
      throw new Error('工程列表已变化，请重新发现工程。');
    const end = Math.min(offset + Math.floor(limit), ids.length);
    if (Array.isArray(values)) {
      project_page = { offset, end, total: ids.length, anchor: ids[end - 1] };
      if (ids.length > end) warnings.push(`仅列出前 ${end} 个项目，共 ${ids.length} 个项目。`);
    }
    const needed = [...new Set([...projects.keys(), ...ids.slice(offset, end)])]
      .filter(id => id !== currentProjectId);
    await mapReads(needed, async id => {
      const info = objectData(await optionalRead('dmt_Project.getProjectInfo', [id]));
      const existing = projects.get(id);
      if (existing) {
        existing.name = textField(info.friendlyName) ?? existing.name;
        existing.team_id = textField(info.teamUuid) ?? existing.team_id;
      } else addProject({ ...info, uuid: id });
    });
  }
  const after = await ctx.currentDocument();
  if (after?.id !== current?.id || after?.project_id !== current?.project_id) {
    throw new Error('EDA 焦点在读取文档列表期间发生变化，请刷新列表。');
  }
  return { current, projects: [...projects.values()], tabs, warnings, ...(project_page ? { project_page } : {}) };
}

export async function activateDocument(ctx: RuntimeContext, p: Data): Promise<Data> {
  const id = textField(p.document_id), projectId = textField(p.project_id), tabId = textField(p.tab_id);
  if (!id) throw new Error('document_id 必须是明确的图页或 PCB UUID。');
  let listing = await listDocuments(ctx, { include_projects: false });
  let projects = listing.projects as Data[];
  let matches = projects.flatMap(project => project.documents as Data[])
    .filter(doc => doc.id === id && (!projectId || doc.project_id === projectId) && (!tabId || doc.tab_id === tabId));
  const coldStart = (value: Data): boolean => objectData(value.current).type === -1
    && !objectData(value.current).project_id && Array.isArray(value.projects) && value.projects.length === 0
    && Array.isArray(value.tabs) && value.tabs.length > 0 && value.tabs.every((tab: Data) => tab.type === -1);
  if (!matches.length && projectId && coldStart(listing)) {
    const requested = objectData(await ctx.invoke('dmt_Project.getProjectInfo', [projectId]));
    if (requested.uuid !== projectId) throw new Error('Requested project identity could not be verified; no project was opened.');
    // Only an empty start page may open a project. Never switch away from any
    // engineering/library tab or an already active project as a routing shortcut.
    if (!coldStart(await listDocuments(ctx, { include_projects: false })))
      throw new Error('EDA left the empty start page; no project was opened.');
    if (await eda.dmt_Project.openProject(projectId) !== true)
      throw new Error('EDA did not confirm opening the requested project; do not replay the open call.');
    await nativeReady(ctx, projectId);
    for (let attempt = 0; attempt < 12; attempt++) {
      listing = await listDocuments(ctx, { include_projects: false });
      projects = listing.projects as Data[];
      matches = projects.flatMap(project => project.documents as Data[])
        .filter(doc => doc.id === id && doc.project_id === projectId && (!tabId || doc.tab_id === tabId));
      if (matches.length) break;
      await new Promise<void>((resolve, reject) => ctx.runtimeTimeout(`otool-project-ready-${Date.now()}-${attempt}`, 100, resolve,
        () => reject(new Error('EXIAOR stopped while waiting for the opened project; do not replay openProject.'))));
    }
  }
  if (matches.length !== 1) {
    throw new Error(matches.length ? '文档目标不唯一，请同时指定 project_id 和 document_id。'
      : '目标不在当前项目或已打开的标签页中。请先在 EDA 打开对应项目，再刷新列表。');
  }
  const target = matches[0];
  if (!target.active) {
    if (target.tab_id) {
      if (!await eda.dmt_EditorControl.activateDocument(String(target.tab_id))) throw new Error('EDA 未激活目标标签页。');
    } else {
      const project = projects.find(item => item.id === target.project_id);
      if (!project?.current) throw new Error('请先在 EDA 打开目标项目，再刷新列表。');
      // openProject can discard unsaved documents; never use it for routing.
      const openedTab = await eda.dmt_EditorControl.openDocument(id);
      if (!openedTab) throw new Error('EDA 未打开目标文档。');
      if (!await eda.dmt_EditorControl.activateDocument(openedTab)) throw new Error('EDA 未激活刚打开的文档。');
    }
  }
  let current = await ctx.currentDocument();
  for (let attempt = 0; attempt < 12 && (current?.id !== id || current?.project_id !== target.project_id); attempt++) {
    await new Promise<void>((resolve, reject) => ctx.runtimeTimeout(
      `otool-document-focus-${Date.now()}-${attempt}`, 100, resolve,
      () => reject(new Error('EXIAOR 已停止。'))));
    current = await ctx.currentDocument();
  }
  if (!current || current.id !== id || current.project_id !== target.project_id) {
    throw new Error('EDA 当前文档与目标不一致，已停止后续操作。请刷新列表。');
  }
  ctx.clearHandles();
  ctx.setCachedDocument(current);
  const ready = await documentReady(ctx, { project_id: target.project_id, document_id: id, tab_id: current.tab_id });
  return { ...current, readiness: ready.readiness };
}

export async function closeDocument(ctx: RuntimeContext, p: Data): Promise<Data> {
  const documentId = textField(p.document_id), projectId = textField(p.project_id);
  if (!documentId || !projectId) throw new Error('关闭图页必须明确指定 project_id 和 document_id。');
  const listing = await listDocuments(ctx, { include_projects: false });
  const matches = (listing.tabs as Data[]).filter(tab => tab.document_id === documentId && tab.project_id === projectId);
  if (matches.length !== 1) throw new Error('目标不是唯一的已打开图页；请刷新图页列表，关闭操作未执行。');
  const target = matches[0], tabId = String(target.tab_id);
  if (![1, 3].includes(Number(target.type))) throw new Error('只支持关闭原理图页和 PCB 标签页。');
  // closeDocument silently discards edits. Require a readable dirty state and
  // save the exact target before closing it.
  const rawTree = await eda.dmt_EditorControl.getSplitScreenTree();
  const rawTabs: Data[] = [];
  const visit = (raw: unknown): void => {
    const node = objectData(raw);
    for (const child of Array.isArray(node.children) ? node.children : []) visit(child);
    for (const item of Array.isArray(node.tabs) ? node.tabs : []) rawTabs.push(objectData(item));
  };
  visit(rawTree);
  const exact = rawTabs.filter(tab => tab.tabId === tabId);
  if (exact.length !== 1) throw new Error('原生标签页身份已变化；关闭操作未执行。');
  const knownV3 = /^3\.2\.149(?:\.|$)/.test(String(eda.sys_Environment?.getEditorCurrentVersion?.() ?? ''));
  const dirty = (tab: Data): boolean => {
    if (tab.isUnSaved === true || tab.isUnSaved === 1) return true;
    if (tab.isUnSaved === false || tab.isUnSaved === 0 || (knownV3 && tab.isUnSaved === undefined)) return false;
    throw new Error('无法确认标签页是否有未保存内容；关闭操作未执行。');
  };
  const needsSave = dirty(exact[0]);
  if (needsSave && p.save_before_close === false) throw new Error('目标图页有未保存内容；请允许保存后再关闭。');
  if (needsSave && Number(target.type) === 1) {
    for (const tab of rawTabs) {
      if (tab.tabId === tabId || Number(objectData(tab.data).doctype) < 0) continue;
      if (dirty(tab)) throw new Error('另一个标签页有未保存内容；原理图“保存”会影响它，关闭操作未执行。');
    }
  }
  let saved = false;
  if (needsSave) {
    if (!target.active && !await eda.dmt_EditorControl.activateDocument(tabId))
      throw new Error('EDA 未激活待保存图页；关闭操作未执行。');
    const current = await ctx.currentDocument();
    if (current?.id !== documentId || current?.project_id !== projectId || current?.tab_id !== tabId)
      throw new Error('当前图页与保存目标不一致；关闭操作未执行。');
    const accepted = Number(target.type) === 1 ? await eda.sch_Document.save() : await eda.pcb_Document.save();
    if (accepted !== true) throw new Error('EDA 未确认保存目标图页；关闭操作未执行。');
    saved = true;
    const afterSave = await eda.dmt_EditorControl.getSplitScreenTree();
    const next: Data[] = [];
    const collect = (raw: unknown): void => {
      const node = objectData(raw);
      for (const child of Array.isArray(node.children) ? node.children : []) collect(child);
      for (const item of Array.isArray(node.tabs) ? node.tabs : []) next.push(objectData(item));
    };
    collect(afterSave);
    const fresh = next.filter(tab => tab.tabId === tabId);
    if (fresh.length !== 1 || dirty(fresh[0])) throw new Error('保存后未能确认图页已保存；关闭操作未执行。');
  }
  const beforeClose = await listDocuments(ctx, { include_projects: false });
  if (!(beforeClose.tabs as Data[]).some(tab => tab.tab_id === tabId && tab.document_id === documentId && tab.project_id === projectId))
    throw new Error('关闭前图页身份已变化；关闭操作未执行。');
  rawTabs.splice(0);
  visit(await eda.dmt_EditorControl.getSplitScreenTree());
  const finalTarget = rawTabs.filter(tab => tab.tabId === tabId);
  if (finalTarget.length !== 1 || dirty(finalTarget[0]))
    throw new Error('关闭前图页的保存状态已变化；关闭操作未执行。');
  const accepted = await eda.dmt_EditorControl.closeDocument(tabId);
  if (accepted !== true) throw new Error('EDA 未确认关闭图页；请刷新图页列表，不要直接重试。');
  for (let attempt = 0; attempt < 40; attempt++) {
    // Closing the active tab can change focus during this read. Retry only the
    // read-side observation; never replay the already accepted native close.
    let after: Data | undefined;
    try { after = await listDocuments(ctx, { include_projects: false }); }
    catch (error) {
      if (!(error instanceof Error) || error.message !== 'EDA 焦点在读取文档列表期间发生变化，请刷新列表。') throw error;
    }
    if (after && !(after.tabs as Data[]).some(tab => tab.tab_id === tabId)) {
      ctx.clearHandles();
      ctx.setCachedDocument(await ctx.currentDocument());
      return { state: 'closed', project_id: projectId, document_id: documentId, tab_id: tabId, saved };
    }
    await new Promise<void>((resolve, reject) => ctx.runtimeTimeout(`otool-document-close-${Date.now()}-${attempt}`, 100, resolve,
      () => reject(new Error('EXIAOR 已停止，关闭结果待人工核对。'))));
  }
  throw new Error('EDA 已确认关闭请求，但标签页仍在；请刷新图页列表，切勿直接重试。');
}

// This internal mode has no caller-supplied method or arguments. It preserves
// the two enumerations around one bounded get, including on an empty sheet.
async function componentPage(ctx: RuntimeContext, p: Data): Promise<Data> {
  if (typeof p.document_id !== 'string' || !p.document_id || typeof p.project_id !== 'string'
      || !p.project_id || Object.keys(p).some(k => !['mode', 'project_id', 'document_id'].includes(k))) throw new Error('Invalid schematic batch target');
  const check = async () => {
    const doc = await ctx.assertDocument(p.document_id);
    if (doc?.type !== 1 || doc.project_id !== p.project_id || doc.tab_id !== `${p.document_id}@${p.project_id}`)
      throw new Error('Schematic batch target changed');
  };
  const enumerate = async () => {
    const ids = await ctx.invoke('sch_PrimitiveComponent.getAllPrimitiveId', [null, false]);
    if (!Array.isArray(ids) || ids.some(id => typeof id !== 'string' || !id || id.length > 128)
        || new Set(ids).size !== ids.length) throw new Error('Invalid schematic component identities');
    return [...ids];
  };
  await check();
  const ids = await enumerate();
  await check();
  if (ids.length > 20) return { ids };
  const objects = ids.length ? await ctx.encode(await ctx.invoke('sch_PrimitiveComponent.get', [[...ids]])) : [];
  await check();
  const after = await enumerate();
  await check();
  return { ids, objects, after };
}

export async function readBatch(ctx: RuntimeContext, p: Data): Promise<Data> {
  if (p.mode === 'schematic.components') return componentPage(ctx, p);
  if (!Array.isArray(p.calls) || p.calls.length > 64) throw new Error('Provide at most 64 read calls');
  const calls = p.calls as Array<{ path: string; args?: unknown[] }>;
  // Use an explicit allowlist, rather than accepting every method named get*.
  // These public methods only read pins/bounds from the active document.
  if (calls.some(call => !call || typeof call.path !== 'string'
    || !/^(sch|pcb)_(PrimitiveComponent\.getAllPinsByPrimitiveId|Primitive\.getPrimitivesBBox)$/.test(call.path)
    || (call.args !== undefined && !Array.isArray(call.args)))) throw new Error('Unsupported batch read call');
  const document = await ctx.assertDocument(p.document_id);
  if (!document) throw new Error('Open an EDA document first');
  const results = await mapReads(calls, async call => {
    try { return { ok: true, result: await ctx.encode(await ctx.invoke(call.path, call.args ?? [])) }; }
    catch (error) { return { ok: false, error: String(error) }; }
  });
  await ctx.assertDocument(document.id);
  return { results };
}

export async function snapshot(ctx: RuntimeContext, p: Data): Promise<Data> {
  const document = await ctx.assertDocument(p.document_id);
  if (!document) throw new Error('Open an EDA document first');
  const kind = p.kind === 'pcb' ? 'pcb' : 'sch';
  const groups = kind === 'sch' ? ['Component', 'Wire', 'Text'] : ['Component', 'Pad', 'Line', 'Arc', 'Via', 'Region', 'Fill', 'Pour'];
  const result: Data = { document, kind, units: 'eda-native', warnings: [] };
  const warnings = result.warnings as string[];
  for (const group of groups) {
    try {
      const objects = await ctx.invoke(`${kind}_Primitive${group}.getAll`) as unknown[];
      const encoded: unknown[] = [];
      const details: Array<{ item: Data; key: string; path: string; args: unknown[] }> = [];
      for (const object of objects ?? []) {
        const item = await ctx.encode(object) as Data;
        if (group === 'Component' && item.PrimitiveId) {
          details.push({ item, key: 'pins', path: `${kind}_PrimitiveComponent.getAllPinsByPrimitiveId`, args: [item.PrimitiveId] });
          details.push({ item, key: 'bbox', path: `${kind}_Primitive.getPrimitivesBBox`, args: [[item.PrimitiveId]] });
        }
        encoded.push(item);
      }
      const failures = await mapReads(details, async ({ item, key, path, args }) => {
        try { item[key] = await ctx.encode(await ctx.invoke(path, args)); return null; }
        catch (error) { return `${group} ${String(item.PrimitiveId)} ${key}: ${String(error)}`; }
      });
      for (const failure of failures) if (failure) warnings.push(failure);
      result[group.toLowerCase()] = encoded;
    } catch (error) { warnings.push(`${group}: ${String(error)}`); }
  }
  try { result.netlist = await ctx.invoke(`${kind}_Netlist.getNetlist`); }
  catch (error) { warnings.push(`netlist: ${String(error)}`); }
  if (kind === 'pcb') {
    try { result.rules = await ctx.encode(await ctx.invoke('pcb_Drc.getCurrentRuleConfiguration')); }
    catch (error) { warnings.push(`rules: ${String(error)}`); }
    try { result.layers = await ctx.encode(await ctx.invoke('pcb_Layer.getAllLayers')); }
    catch (error) { warnings.push(`layers: ${String(error)}`); }
  }
  await ctx.assertDocument(document.id);
  return result;
}

export async function clearCompletedProgress(ctx: RuntimeContext, p: Data, drainExportTail: boolean): Promise<Data> {
  const epoch = ctx.getGeneration();
  // This operation is itself tracked. Never clear the shared host progress bar
  // while another EXIAOR operation is running, queued, timed out, or draining.
  const quiet = () => ctx.isQuiet(epoch);
  if (!quiet()) return { state: 'busy', reason: 'Other native operations have not settled' };
  if (typeof p.document_id !== 'string' || !p.document_id) throw new Error('Progress recovery requires an explicit active document');
  const before = await ctx.assertDocument(p.document_id);
  if (!before || ![1, 3].includes(Number(before.type))
      || (p.project_id && before.project_id !== p.project_id)) throw new Error('Progress recovery target differs from the active schematic/PCB');
  if (drainExportTail) {
    // V3 resolves the exported File in onFileData before its renderer's trailing
    // kg(1, false). That trailing update is clamped to 99% and reopens BLANK.
    // Give the completed export two bounded event-loop turns; this is a host
    // compatibility buffer, not an assertion of an undocumented completion event.
    for (const [index, ms] of [0, 32].entries()) {
      await new Promise<void>((resolve, reject) => ctx.runtimeTimeout(`otool-export-progress-${Date.now()}-${index}`, ms, resolve,
        () => reject(new Error('EXIAOR stopped before export progress cleanup'))));
      if (!quiet()) return { state: 'busy', reason: 'Export ownership changed before progress cleanup' };
    }
  }
  const after = await ctx.assertDocument(p.document_id);
  if (stableValue(before) !== stableValue(after) || !quiet()) throw new Error('Progress recovery context changed');
  const api = ctx.host.sys_LoadingAndProgressBar;
  if (typeof api?.destroyProgressBar !== 'function') return { state: 'unsupported', reason: 'Native progress-bar cleanup is unavailable' };
  await api.destroyProgressBar();
  return {
    state: 'cleared',
    method: 'sys_LoadingAndProgressBar.destroyProgressBar',
    document_id: before.id,
    project_id: before.project_id,
    content_write: false,
    ui_visibility_verified: false,
    export_tail_buffer_ms: drainExportTail ? 32 : 0,
  };
}
