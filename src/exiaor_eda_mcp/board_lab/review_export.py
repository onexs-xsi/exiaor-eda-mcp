"""Local, version-pinned review pages and atomic, previewable ZIP archives."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, ZIP_DEFLATED

from ..store import fingerprint

LABELS = dict(drc='本地 DRC', contact='未居中接点', fab='制板检查', diff='图元差异',
              drc_changes='DRC 变化', contact_changes='接点变化', fab_changes='制板变化',
              notes='批注', tasks='实验任务')
SCOPE = ('mirror_id','branch_id','base_mirror_id','base_branch_id')
PAGE = 100


async def review_page(lab, params):
    """Only read local mirror data. No native calls or arbitrary file paths."""
    from .history import routing_runs
    from .manufacturing import PROFILE
    from .review import issue_changes, notes
    from .workspace import page_bounds
    offset, limit = page_bounds(params)
    scope = {k:params.get(k) for k in SCOPE}
    mirror, branch = scope['mirror_id'],scope['branch_id']
    key,_ = lab._target(mirror,branch)
    lab._target(scope['base_mirror_id'],scope['base_branch_id'])
    kind = params['section']
    if kind not in LABELS:
        raise ValueError('未知的审阅内容')
    p = dict(scope,offset=offset,limit=limit)
    signature = None
    if kind in ('tasks','notes'):
        rows = (routing_runs(lab.store.db,mirror) if kind=='tasks' else
                notes(lab,dict(scope,action='list'))['items'])
        signature = fingerprint(rows)
        total, items = len(rows),rows[offset:offset+limit]
    else:
        if kind=='diff':
            result = await lab.workspace.compare(p)
        elif kind.endswith('_changes'):
            result = await issue_changes(lab,dict(p,kind=kind.removesuffix('_changes')))
        else:
            if kind=='contact':
                p['pad_contacts']=True
            if kind=='fab':
                p['manufacturing_profile']=PROFILE
            result = await lab.analyze('drc',p)
            if kind=='contact':
                result=result['pad_contacts']
            elif kind=='fab':
                result=result['manufacturing']
        items = result['items'] if 'items' in result else result['violations']
        total = result['weak_contacts'] if kind=='contact' else result['total']
        if result['next_offset'] != (offset+limit if offset+limit<total else None):
            raise ValueError('审阅数据的下一页偏移不一致')
    return dict(scope=scope,source=lab.store.read(key,'header')['source_fingerprint'],
                section=kind,offset=offset,total=total,items=items,revision=signature,
                next_offset=offset+limit if offset+limit<total else None)


class ReviewPages:
    """A complete archive is available only after all sections arrive in order."""
    def __init__(self,scope,source):
        self.scope = dict(scope)
        self.source = source
        self.rows = {k:[] for k in LABELS}
        self.totals = {}
        self.revisions = {}
        self.identities = set()
        self.section = next(iter(LABELS))
        self.cancelled = False

    def request(self):
        if self.cancelled or self.section is None:
            return None
        return dict(self.scope,section=self.section,offset=len(self.rows[self.section]),limit=PAGE)

    def accept(self,page):
        kind=self.section
        if self.cancelled or not kind or page.get('section')!=kind or page.get('scope')!=self.scope or (
                not self.source or page.get('source')!=self.source):
            raise ValueError('审阅范围已变化或导出已取消')
        offset=len(self.rows[kind])
        items,total=page.get('items'),page.get('total')
        if (type(total) is not int or total<offset or type(page.get('offset')) is not int or page['offset']!=offset
                or not isinstance(items,list) or len(items)!=min(PAGE,total-offset)
                or not all(isinstance(row,dict) for row in items)
                or self.totals.get(kind,total)!=total or 'next_offset' not in page):
            raise ValueError('审阅包分页缺失、重复或总数变化')
        end=offset+len(items)
        if page['next_offset'] != (end if end<total else None):
            raise ValueError('审阅包下一页不连续')
        if kind in ('notes','tasks'):
            if not page.get('revision') or self.revisions.setdefault(kind,page['revision'])!=page['revision']:
                raise ValueError('批注或任务在导出期间发生变化')
            if end==total and fingerprint(self.rows[kind]+items)!=page['revision']:
                raise ValueError('批注或任务内容未通过校验')
        identity='finding_id' if kind.endswith('_changes') else 'id' if kind in ('diff','notes','tasks') else None
        if identity:
            keys={row.get(identity) for row in items}
            if None in keys or len(keys)!=len(items) or keys.intersection(self.identities):
                raise ValueError('审阅条目标识缺失或重复')
            self.identities.update(keys)
        self.totals[kind]=total
        self.rows[kind].extend(items)
        if end==total:
            self.identities.clear()
            self.section=next((k for k in LABELS if k not in self.totals),None)

    def finish(self):
        if self.cancelled or self.section is not None or any(len(self.rows[k])!=self.totals.get(k) for k in LABELS):
            raise ValueError('审阅数据尚未取齐')
        return self.rows


def package(snapshot,pages=None):
    full=pages is not None
    rows=pages.finish() if full else snapshot['items']
    counts={k:dict(loaded=len(snapshot['items'].get(k,())),exported=len(rows.get(k,())),
                   total=pages.totals[k] if full else snapshot['totals'].get(k))
            for k in LABELS}
    header=snapshot['board']
    if full and (pages.scope!=snapshot['scope'] or pages.source!=header.get('source_fingerprint')):
        raise ValueError('画板与审阅内容不匹配')
    rules=header.get('rules') or {}
    return dict(schema_version=1,mode='full' if full else 'snapshot',complete=full,counts=counts,
                description=('已逐页核对本地问题、图元差异、问题变化、当前版本批注和本镜像未归档实验任务。'
                             if full else '仅当前画面和已加载条目。未知总数标为 null，未加载不代表没有问题。'),
                scope=snapshot['scope'],items=rows,board=header,local_view=snapshot['local_view'],
                rule_summary=dict(state=rules.get('state'),source=rules.get('source_api'),
                                  digest=header.get('rule_digest'),net_count=rules.get('net_count')),
                task_summary=dict(count=len(rows['tasks']),selected=snapshot['selected_task']),
                privacy=dict(redacted=False,screenshot=True,annotations='original'))


def redacted(data):
    """Build a separate allowlisted representation. Never serialize a raw header or screenshot."""
    aliases={}
    def alias(kind,value):
        if not value:
            return None
        table=aliases.setdefault(kind,{})
        return table.setdefault(str(value),kind+'-'+str(len(table)+1))

    def safe_row(section,row):
        if section=='notes':
            return dict(note=alias('note',row.get('id')),text='[已移除]')
        if section=='tasks':
            state=row.get('result_state') or row.get('state')
            return dict(task=alias('task',row.get('id')),state=state if state in (
                'paused','running','completed','finished','failed','cancelled','queued') else 'unknown')
        feature=row.get('after') or row.get('before') or row
        safe=dict(nets=[alias('net',n) for n in (feature.get('nets') or [feature.get('net')]) if n],
                  layer=alias('layer',feature.get('layer')),
                  objects=[alias('object',v) for v in (feature.get('feature_ids') or
                           [feature.get('id'),feature.get('track_id'),feature.get('pad_id')]) if v])
        for field,values in (('change',('new','resolved','worsened','existing')),
                             ('severity',('info','warning','error','fatal')),
                             ('state',('added','changed','removed'))):
            if row.get(field) in values:
                safe[field]=row[field]
        for field in ('measured','required','center_distance_mm'):
            if type(row.get(field)) in (float,int):
                safe[field]=row[field]
        if row.get('code'):
            safe['category']=alias('check',row['code'])
        return safe

    rules=data['rule_summary']
    return dict(schema_version=1,mode=data['mode'],complete=data['complete'],description=data['description'],
                counts=data['counts'],scope={k:alias('version',data['scope'].get(k)) for k in SCOPE},
                privacy=dict(redacted=True,screenshot=False,annotations='removed',identifiers='aliases'),
                rule_summary=dict(available=rules['state']=='available',source_recorded=bool(rules['source']),
                                  digest_recorded=bool(rules['digest']),
                                  net_count=rules['net_count'] if type(rules['net_count']) is int else None),
                task_summary=dict(count=data['task_summary']['count']),
                items={k:[safe_row(k,row) for row in data['items'][k]] for k in LABELS})


def write_archive(path,data,png,valid):
    """Validate the previewed payload, then publish a single file in the destination directory."""
    if (data['mode']=='full')!=data['complete'] or any(
            len(data['items'][k])!=data['counts'][k]['exported'] or
            data['complete'] and len(data['items'][k])!=data['counts'][k]['total'] for k in LABELS):
        raise ValueError('导出条目与范围不一致')
    if not valid():
        raise ValueError('导出已取消或画板已切换')
    with NamedTemporaryFile(dir=Path(path).parent,delete=False,suffix='.tmp') as temp:
        staging=Path(temp.name)
    try:
        with ZipFile(staging,'w',ZIP_DEFLATED) as z:
            z.writestr('review.json',json.dumps(data,ensure_ascii=False,allow_nan=False,indent=2))
            if not data['privacy']['redacted']:
                if not png:
                    raise ValueError('未取得当前画面')
                z.writestr('viewport.png',png)
        if not valid():
            raise ValueError('导出已取消或画板已切换')
        os.replace(staging,path)
    finally:
        staging.unlink(missing_ok=True)
