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
  let native, settled = false;
  if (!readOnly || !prior || Date.now() - prior.start >= 60000) {
    const marker = {start: Date.now()};
    globalThis[key] = marker;
    const clear = () => { if (globalThis[key] === marker) delete globalThis[key]; };
    let reply;
    try { reply = host.dmt_SelectControl.getCurrentDocumentInfo(); }
    catch (error) { clear(); throw error; }
    if (!reply?.then) { clear(); return reply; }
    const request = reply.then(value => {
      clear(); settled = true; native = value; return value;
    }, error => { clear(); throw error; });
    // Do not arm a Chromium timer for a value already available this turn.
    await Promise.resolve();
    if (settled) return native;
    const answer = await bounded(request, readOnly ? 450 : 1800);
    if (answer !== expired) return answer;
  }
  if (!readOnly) throw Error('CURRENT_DOCUMENT_TIMEOUT: native focus required; action stopped');

  const failed = () => { throw Error('CURRENT_DOCUMENT_UNCONFIRMED'); };
  const valid = value => typeof value === 'string' && value.length > 0 && value.length <= 128 && !value.includes('@');
  async function schematic() {
    const [page, project, tree] = await Promise.all([
      host.dmt_Schematic.getCurrentSchematicPageInfo(),
      host.dmt_Project.getCurrentProjectInfo(),
      host.dmt_EditorControl.getSplitScreenTree(),
    ]);
    if (!valid(page?.uuid) || !valid(page.parentSchematicUuid) || !valid(project?.uuid)
        || page.itemType !== 'Schematic Page' || !Array.isArray(project.data)) failed();
    const groups = project.data.map(item => item?.itemType === 'Board' ? item.schematic : item)
      .filter(group => group?.uuid === page.parentSchematicUuid);
    if (groups.length !== 1 || groups[0].itemType !== 'Schematic' || !Array.isArray(groups[0].page)) failed();
    const matches = groups[0].page.filter(p => p?.uuid === page.uuid);
    if (matches.length !== 1 || matches[0].parentSchematicUuid !== page.parentSchematicUuid) failed();

    const tabId = page.uuid + '@' + project.uuid;
    const tabs = [];
    function visit(node, depth) {
      if (!node || depth > 16) failed();
      for (const t of node.tabs ?? []) if (t.tabId === tabId) tabs.push(t);
      for (const child of node.children ?? []) visit(child, depth + 1);
    }
    visit(tree, 0);
    const tab = tabs[0];
    if (tabs.length !== 1 || tab.documentType !== 1 || tab.data?.pid !== project.uuid ||
        tab.data['data-model-sheet-uuid'] !== page.uuid ||
        tab.data['data-schematic-uuid'] !== page.parentSchematicUuid) failed();
    if (await host.dmt_EditorControl.getDocumentReadyState(tabId) !== 'ready') failed();

    // Check the actual focused source, even when several pages are ready. Keep
    // the text in this renderer and only return the verified identity.
    const source = await host.sys_FileManager.getDocumentSource();
    if (typeof source !== 'string') failed();
    const line = source.slice(0, 16384).trimStart().split('\n', 1)[0].trimEnd();
    const cut = line.indexOf('||');
    if (cut < 1 || !line.endsWith('|') || JSON.parse(line.slice(0, cut)).type !== 'DOCHEAD') failed();
    const header = JSON.parse(line.slice(cut + 2, -1));
    if (header.docType !== 'SCH_PAGE' || header.uuid !== page.uuid) failed();
    const [after, group] = await Promise.all([
      host.dmt_Schematic.getCurrentSchematicPageInfo(), host.dmt_Schematic.getCurrentSchematicInfo(),
    ]);
    if (after?.uuid !== page.uuid || after.parentSchematicUuid !== page.parentSchematicUuid ||
        group?.uuid !== page.parentSchematicUuid || group.parentProjectUuid !== project.uuid) failed();
    return {uuid: page.uuid, parentProjectUuid: project.uuid, tabId, documentType: 1};
  }
  const verified = await bounded(schematic(), 2600);
  if (verified === expired) failed();
  if (settled && (!native || Object.keys(verified).some(k => native[k] !== verified[k]))) failed();
  onProof?.();
  return verified;
}
