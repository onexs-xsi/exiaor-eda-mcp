export async function readDocumentIdentity(host, readOnly, onProof) {
  // Also used verbatim by the fixed CLI probes. Never cache an identity or select a tab.
  const key = '__exiaor_pending_current_v1';
  const expired = Symbol();
  async function bounded(request, ms) {
    let timer;
    try {
      return await Promise.race([request, new Promise(resolve => {
        timer = setTimeout(() => resolve(expired), ms);
      })]);
    } finally { clearTimeout(timer); }
  }

  // An abandoned CLI invocation does not cancel the native getter. Avoid piling
  // up more of them during window polling. A late answer can only clear the gate.
  const prior = globalThis[key];
  let native, settled = false, pendingNative = prior, rejected = false;
  if (!prior || Date.now() - prior.start >= 60000) {
    const marker = {start: Date.now()};
    pendingNative = marker;
    globalThis[key] = marker;
    const clear = () => { if (globalThis[key] === marker) delete globalThis[key]; };
    let reply;
    try { reply = host.dmt_SelectControl.getCurrentDocumentInfo(); }
    catch (error) { clear(); throw error; }
    if (!reply?.then) { clear(); return reply; }
    const request = reply.then(value => {
      clear(); settled = true; native = value; return value;
    }, error => { clear(); rejected = true; throw error; });
    // Do not arm a Chromium timer for a value already available this turn.
    await Promise.resolve();
    if (settled) return native;
    const answer = await bounded(request, readOnly ? 450 : 1800);
    if (answer !== expired) return answer;
  }
  const requireFocus = () => { throw Error('CURRENT_DOCUMENT_TIMEOUT: native focus required; action stopped'); };

  const failed = () => { throw Error('CURRENT_DOCUMENT_UNCONFIRMED'); };
  const valid = value => typeof value === 'string' && value.length > 0 && value.length <= 128 && !value.includes('@');
  // Some renderers leave several focus-dependent getters pending together.
  // Share only an in-flight marker, never results, between invocations.
  async function focusRead(name, read) {
    const slot = '__exiaor_pending_focus_' + name;
    const pending = globalThis[slot];
    if (pending && Date.now() - pending.start < 60000) return expired;
    const marker = {start: Date.now()};
    globalThis[slot] = marker;
    const request = Promise.resolve().then(read).finally(() => {
      if (globalThis[slot] === marker) delete globalThis[slot];
    });
    const result = await bounded(request, 600);
    if (result === expired) request.then(() => { changed = true; }, () => { changed = true; });
    return result;
  }
  let changed = false;
  function matchPage(pages, id, groupId, projectId) {
    if (!Array.isArray(pages)) failed();
    const matches = pages.filter(p => p?.uuid === id);
    const page = matches[0];
    if (matches.length !== 1 || page.itemType !== 'Schematic Page' ||
        page.parentSchematicUuid !== groupId || (page.parentProjectUuid && page.parentProjectUuid !== projectId)) failed();
    return page;
  }
  function checkProject(project, page) {
    if (!Array.isArray(project.data)) failed();
    const groups = project.data.map(item => item?.itemType === 'Board' ? item.schematic : item)
      .filter(group => group?.uuid === page.parentSchematicUuid);
    if (groups.length !== 1 || groups[0].itemType !== 'Schematic' || !Array.isArray(groups[0].page)) failed();
    if (groups[0].parentProjectUuid && groups[0].parentProjectUuid !== project.uuid) failed();
    matchPage(groups[0].page, page.uuid, page.parentSchematicUuid, project.uuid);
  }
  function matchTab(tree, tabId, page, project, split) {
    const tabs = [];
    function visit(node, depth) {
      if (!node || depth > 16) failed();
      for (const t of node.tabs ?? []) if (t.tabId === tabId) {
        if (split !== undefined && node.id !== split) failed();
        tabs.push(t);
      }
      for (const child of node.children ?? []) visit(child, depth + 1);
    }
    visit(tree, 0);
    const tab = tabs[0];
    if (tabs.length !== 1 || tab.documentType !== 1 || tab.data?.pid !== project.uuid ||
        tab.data['data-model-sheet-uuid'] !== page.uuid ||
        tab.data['data-schematic-uuid'] !== page.parentSchematicUuid) failed();
    return tab;
  }
  async function sourceId() {
    const source = await host.sys_FileManager.getDocumentSource();
    if (typeof source !== 'string') failed();
    const line = source.slice(0, 16384).trimStart().split('\n', 1)[0].trimEnd();
    const cut = line.indexOf('||');
    if (cut < 1 || !line.endsWith('|') || JSON.parse(line.slice(0, cut)).type !== 'DOCHEAD') failed();
    const header = JSON.parse(line.slice(cut + 2, -1));
    if (header.docType !== 'SCH_PAGE' || !valid(header.uuid)) failed();
    return header.uuid;
  }
  // The public getCurrent*Info methods report the last input focus, not just
  // the opened documents. Require all four owners, the actual split and the
  // focused source to agree. Directory reconstruction alone is read-only.
  async function boardFocus(page, project, tree, tabId, group) {
    const editor = host.dmt_EditorControl, sch = host.dmt_Schematic;
    if (!host.dmt_Board?.getCurrentBoardInfo || !editor.getSplitScreenIdByTabId ||
        !editor.getTabsBySplitScreenId) return false;
    const [board, split] = await Promise.all([
      focusRead('board', () => host.dmt_Board.getCurrentBoardInfo()),
      focusRead('split', () => editor.getSplitScreenIdByTabId(tabId)),
    ]);
    if (!board || board === expired || split === expired) return false;
    const owners = project.data.filter(item => item?.itemType === 'Board' && item.schematic?.uuid === group.uuid);
    const owner = owners[0];
    if (owners.length !== 1 || !valid(board.uuid) || board.itemType !== 'Board' ||
        !board.name || owner.name !== board.name || (owner.uuid && owner.uuid !== board.uuid) ||
        (board.parentProjectUuid && board.parentProjectUuid !== project.uuid) ||
        board.schematic?.uuid !== group.uuid || board.schematic.parentProjectUuid !== project.uuid ||
        group.itemType !== 'Schematic' || !valid(split)) failed();
    matchPage(board.schematic.page, page.uuid, group.uuid, project.uuid);
    matchPage(group.page, page.uuid, group.uuid, project.uuid);
    const tab = matchTab(tree, tabId, page, project, split);
    const tabs = await focusRead('splitTabs', () => editor.getTabsBySplitScreenId(split));
    if (tabs === expired) return false;
    if (!Array.isArray(tabs)) failed();
    const peer = matchTab({tabs}, tabId, page, project);
    if ([board, owner, group, page, project, tab, tab.data, peer, peer.data].some(
      item => item.isReadOnly || item.readOnly || item.isEditable === false)) return false;
    if (await editor.getDocumentReadyState(tabId) !== 'ready' || await sourceId() !== page.uuid) failed();
    const [last, endSplit] = await Promise.all([
      sch.getCurrentSchematicPageInfo(), editor.getSplitScreenIdByTabId(tabId),
    ]);
    matchPage([last], page.uuid, group.uuid, project.uuid);
    if (endSplit !== split) failed();
    return true;
  }
  async function schematic() {
    const sch = host.dmt_Schematic, editor = host.dmt_EditorControl;
    const [page, project, tree] = await Promise.all([
      focusRead('page', () => sch.getCurrentSchematicPageInfo()),
      focusRead('project', () => host.dmt_Project.getCurrentProjectInfo()),
      focusRead('tree', () => editor.getSplitScreenTree()),
    ]);
    if (page !== expired && (!valid(page?.uuid) || !valid(page.parentSchematicUuid) ||
        page.itemType !== 'Schematic Page')) failed();
    if (project !== expired && !valid(project?.uuid)) failed();
    if (tree !== expired && !tree) failed();
    const partial = [page, project, tree].includes(expired);
    if (!partial) {
      checkProject(project, page);
      const tabId = page.uuid + '@' + project.uuid;
      matchTab(tree, tabId, page, project);
      if (await editor.getDocumentReadyState(tabId) !== 'ready' || await sourceId() !== page.uuid) failed();
      const [after, group] = await Promise.all([sch.getCurrentSchematicPageInfo(), sch.getCurrentSchematicInfo()]);
      if (after?.uuid !== page.uuid || after.parentSchematicUuid !== page.parentSchematicUuid ||
          group?.uuid !== page.parentSchematicUuid || group.parentProjectUuid !== project.uuid) failed();
      const focused = await boardFocus(page, project, tree, tabId, group);
      return {doc: {uuid: page.uuid, parentProjectUuid: project.uuid, tabId, documentType: 1},
              focused, inventory: {partial, project, tree}};
    }
    if (!readOnly) requireFocus();

    // A timed-out directory is not evidence of a closed window. Anchor lookup
    // to the focused source, then independently verify its group and split.
    const [id, group, pages] = await Promise.all([sourceId(), sch.getCurrentSchematicInfo(),
      sch.getCurrentSchematicAllSchematicPagesInfo()]);
    const pid = group?.parentProjectUuid, gid = group?.uuid;
    if (!valid(pid) || !valid(gid) || group.itemType !== 'Schematic') failed();
    const current = matchPage(group.page, id, gid, pid);
    matchPage(pages, id, gid, pid);
    if (page !== expired && (page.uuid !== id || page.parentSchematicUuid !== gid ||
        (page.parentProjectUuid && page.parentProjectUuid !== pid))) failed();
    if (project !== expired) {
      if (project.uuid !== pid) failed();
      checkProject(project, current);
    }
    const tabId = id + '@' + pid;
    const [brief, split] = await Promise.all([host.dmt_Project.getProjectInfo(pid),
      editor.getSplitScreenIdByTabId(tabId)]);
    if (brief?.uuid !== pid || !valid(split)) failed();
    if (tree !== expired) matchTab(tree, tabId, current, brief);
    const tabs = await editor.getTabsBySplitScreenId(split);
    if (!Array.isArray(tabs)) failed();
    const tab = matchTab({tabs}, tabId, current, brief);
    if (await editor.getDocumentReadyState(tabId) !== 'ready') failed();
    const [after, screen] = await Promise.all([sch.getCurrentSchematicInfo(), editor.getSplitScreenIdByTabId(tabId)]);
    if (after?.uuid !== gid || after.parentProjectUuid !== pid || screen !== split) failed();
    matchPage(after.page, id, gid, pid);
    if (await sourceId() !== id || changed) failed();
    // This is a projection of one verified page, never a complete project or
    // tab inventory. Do not forward native tab caches or unrelated documents.
    return {doc: {uuid: id, parentProjectUuid: pid, tabId, documentType: 1},
      inventory: {partial, project: {uuid: pid, name: brief.friendlyName || brief.name,
        data: [{uuid: gid, itemType: 'Schematic', name: group.name, parentProjectUuid: pid,
          page: [{uuid: id, itemType: 'Schematic Page', name: current.name, parentSchematicUuid: gid}]}]},
        tree: {id: split, tabs: [{tabId, documentType: 1, parentProjectUuid: pid, documentUuid: id,
          title: tab.title, isUnSaved: tab.isUnSaved}]}}};
  }
  const evidence = await bounded(schematic(), 3200);
  if (evidence === expired) failed();
  const verified = evidence.doc;
  if (rejected || (!settled && globalThis[key] !== pendingNative) ||
      (settled && (!native || Object.keys(verified).some(k => native[k] !== verified[k])))) failed();
  if (!evidence.focused) {
    if (!readOnly) requireFocus();
    onProof?.(evidence.inventory);
  }
  return verified;
}
