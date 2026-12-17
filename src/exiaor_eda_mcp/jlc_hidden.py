"""One private JLCEDA renderer for one temporary .eprj3 snapshot."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
from time import monotonic

from . import jlc_cli as cli
from .jlc_cli import JlcCliError

# The open acknowledgement precedes project assignment. waitForReady takes
# the project UUID first, and must also wait for the tree to finish loading.
_TREE = r"""
const started = Date.now();
let p;
while (!(p = await eda.dmt_Project.getCurrentProjectInfo()) && Date.now()-started < 10000)
  await new Promise(resolve => setTimeout(resolve, 150));
if (!p || !await eda.dmt_Project.waitForReady(p.uuid, 5000)) throw Error('NOT_READY');
""" + cli._INSPECT

_TARGET = r"""
const {project, page, group, formats} = __CLI__.args;
const p = await eda.dmt_Project.getCurrentProjectInfo();
if (!p || p.uuid !== project || !p.data.some(item => {
  const s = item.itemType === 'Board' ? item.schematic : item;
  return s?.uuid === group && s.page?.some(d => d.uuid === page);
})) throw Error('WRONG_PROJECT');
const tab = await eda.dmt_EditorControl.openDocument(page);
if (!tab || !await eda.dmt_EditorControl.waitForDocumentReady(tab, 6500))
  throw Error('PAGE_NOT_READY');
async function check() {
  const d = await eda.dmt_SelectControl.getCurrentDocumentInfo();
  if (d?.uuid !== page || d.documentType !== 1 || d.tabId !== tab || d.parentProjectUuid !== project)
    throw Error('WRONG_PAGE');
}
await check();
if (!(await eda.sch_Document.waitForAllDocsConsistent({timeoutMs:5000}))?.ok)
  throw Error('NOT_CONSISTENT');
await check();
const files = {};
let total = 0;
async function capture(kind, file) {
  await check();
  if (!file?.size || (total += file.size) > 6*1024*1024) throw Error('EXPORT_SIZE');
  const bytes = new Uint8Array(await file.arrayBuffer());
  let encoded = '';
  for (let i=0; i<bytes.length; i+=24576)
    encoded += btoa(String.fromCharCode(...bytes.subarray(i, i+24576)));
  files[kind] = {kind:'file', name:file.name, size:file.size, base64:encoded};
}
"""
_PAGE = _TARGET + r"""
const parts = await eda.sch_PrimitiveComponent.getAll('part',false);
const lines = await eda.sch_PrimitiveWire.getAll();
if (parts.length > 2000 || lines.length > 10000) throw Error('PAGE_LIMIT');
const components = [];
for (const c of parts) {
  const id = c.getState_PrimitiveId();
  const pins = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(id);
  components.push({id, ref:c.getState_Designator() ?? '', uid:c.getState_UniqueId() ?? '',
    bom:c.getState_AddIntoBom(), pcb:c.getState_AddIntoPcb(),
    pins:pins.map(pin => [pin.getState_PinNumber(), pin.getState_PinName() ?? ''])});
}
const wires = lines.map(w => [w.getState_PrimitiveId(), w.getState_Net() ?? '']);
for (const kind of formats) {
  await check();
  await capture(kind, await eda.sch_ManufactureData.getExportDocumentFile(
    'review', kind.toUpperCase(), {}, 'Current Schematic Page',
    {range:'All',outputMethod:kind === 'pdf' ? 'Merged sheet' : 'Separated sheet'}));
}
await check();
const source = await eda.sys_FileManager.getDocumentSource();
await check();
if (typeof source !== 'string' || source.length > 4194304) throw Error('SOURCE_LIMIT');
return {project, page, group, components, wires, source, files};
"""
_GROUP = _TARGET + r"""
if (formats.includes('bom'))
  await capture('bom',await eda.sch_ManufactureData.getBomFile('review','csv'));
if (formats.includes('netlist')) {
  await check();
  await capture('netlist',await eda.sch_ManufactureData.getNetlistFile('review','JLCEDA'));
}
await check();
return {project, page, group, files};
"""


def checkpoint(cancel, deadline):
    if cancel is not None and cancel.is_set():
        raise JlcCliError('已取消隔离复核。', 'cancelled')
    if monotonic() >= deadline:
        raise JlcCliError('隔离复核已达到时间上限。', 'time_limit')


def _matches(row, index):
    path = row.get('path')
    return (row.get('headless') is True and row.get('origin') == 'cli'
            and row.get('status') == 'alive' and type(row.get('renderId')) is int
            and isinstance(path, str) and Path(path) == index)


@dataclass(frozen=True)
class PrivateWindow:
    """Only the renderer receipt minted for the current, private project copy."""
    session_id: str
    render_id: int
    index: Path

    def select(self, rows):
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise JlcCliError('无法确认隔离窗口清单。', 'unowned')
        matches = [row for row in rows if str(row.get('sessionId')) == self.session_id
                   or row.get('status') == 'alive' and (row.get('renderId') == self.render_id
                       or isinstance(row.get('path'), str) and Path(row['path']) == self.index)]
        if (len(matches) != 1 or not _matches(matches[0], self.index)
                or str(matches[0]['sessionId']) != self.session_id or matches[0]['renderId'] != self.render_id):
            raise JlcCliError('隔离副本窗口身份或路径已变化。', 'unowned')
        return {self.session_id: self.render_id}


@contextmanager
def renderer(index, cancel, deadline, *, bind=False):
    """No global mode changes. Ownership is rechecked even after an invoke timeout."""
    checkpoint(cancel, deadline)
    install = cli._discover(cancel=cancel)

    def command(stage, *args):
        # Only include a fixed stage. The invocation may contain private paths, source or project IDs.
        try:
            return cli._command(list(args), installation=install)[1]
        except JlcCliError as exc:
            raise JlcCliError(f'{stage} · {exc}', exc.code) from None

    timeouts = {'request_timeout', 'timeout'}

    def sessions():
        try:
            rows = command('隔离窗口清单', 'session', 'list')
        except JlcCliError as exc:
            # A single read-only reconciliation is also needed during cancellation cleanup.
            if exc.code not in timeouts:
                raise
            rows = command('重新核对隔离窗口', 'session', 'list')
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise JlcCliError('无法确认宿主窗口清单。')
        mapping = {cli._id(row.get('sessionId')): row for row in rows}
        if len(rows) != len(mapping):
            raise JlcCliError('宿主返回重复的窗口编号。')
        return mapping

    before = sessions()
    checkpoint(cancel, deadline)
    # Never cancel the local client midway through an open or close acknowledgement.
    try:
        receipt = command('打开隔离工程', 'open', '--headless', 'true', '--path', str(index))
    except JlcCliError:
        # A lost receipt can leave a renderer behind. Recover only a single
        # newly created CLI renderer of our unique, private absolute path.
        fresh = [r for k, r in sessions().items() if k not in before and _matches(r, index)]
        if len(fresh) != 1:
            raise
        receipt = fresh[0]
        lost = True
    else:
        lost = False
    if not isinstance(receipt, dict):
        raise JlcCliError('无法确认隐藏窗口回执。')
    sid = cli._id(receipt.get('sessionId'))
    if (sid in before or receipt.get('headless') is not True or type(receipt.get('renderId')) is not int
            or any(r.get('renderId') == receipt['renderId'] and r.get('status') == 'alive' for r in before.values())
            or not isinstance(receipt.get('path'), str) or Path(receipt['path']) != index):
        raise JlcCliError('窗口回执与隔离副本不一致，未操作该窗口。', 'unowned')

    def owned():
        row = sessions().get(sid, {})
        if not _matches(row, index) or row['renderId'] != receipt['renderId']:
            raise JlcCliError('无法确认隐藏窗口归属，未继续操作或强关窗口。', 'unowned')

    def invoke(script, **params):
        checkpoint(cancel, deadline)
        owned()
        checkpoint(cancel, deadline)
        stage = {_TREE: '加载工程树', _GROUP: '复核原理图'}.get(script, '打开并检查图页')
        args = ('invoke', '--session', sid, '--code', script, '--args', json.dumps(params), '--timeout', '17000')
        try:
            reply = command(stage, *args)
        except JlcCliError as exc:
            # Only the fixed project readiness query is side-effect free. Never repeat opens,
            # page activations, exports, edits or close requests on ambiguous outcomes.
            if script != _TREE or exc.code not in timeouts or deadline - monotonic() < 20:
                raise
            checkpoint(cancel, deadline)
            owned()
            checkpoint(cancel, deadline)
            reply = command('重新读取工程树', *args)
        checkpoint(cancel, deadline)
        if not isinstance(reply, dict):
            raise JlcCliError('隐藏窗口读回异常。')
        return reply

    try:
        if lost:
            raise JlcCliError('打开回执丢失，已停止本次复核。', 'open_uncertain')
        if bind:
            owned()
            yield install[1], invoke, PrivateWindow(sid, receipt['renderId'], index)
        else:
            yield install[1], invoke
    finally:
        owned()
        try:
            closed = command('关闭隔离窗口', 'session', 'close', '--session', sid, '--destroy', 'true')
        except JlcCliError as exc:
            if exc.code not in timeouts:
                raise
            closed = None
        after = sessions()
        row = after.get(sid)
        acknowledged = isinstance(closed, dict) and closed.get('status') == 'closed'
        confirmed = (row is not None and row.get('status') == 'closed'
                     and row.get('renderId') == receipt['renderId'] and row.get('headless') is True
                     and row.get('origin') == 'cli' and row.get('path') == str(index))
        if ((not acknowledged and not confirmed) or (row and row.get('status') != 'closed')
                or any(_matches(r, index) for r in after.values())):
            raise JlcCliError('隐藏窗口关闭未能确认，请检查官方会话清单。', 'close_uncertain')
