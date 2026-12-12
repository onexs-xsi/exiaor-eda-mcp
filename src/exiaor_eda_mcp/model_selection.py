"""Bounded model candidates with local native pages and session-bound cursors."""
from collections import Counter
from datetime import datetime, timezone
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field
from .library_export import _identity
from .mcp_models import Identifier, SmallLimit
from .store import fingerprint

SCHEMA = 'library-model-search-cursor-v1'
NATIVE_PAGE_SIZE = 100
MAX_NATIVE_PAGES = 100

class Query(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True)
    library_uuid: Identifier
    keyword: str = Field(default='', max_length=128)
    page: Annotated[int, Field(strict=True, ge=1, le=1)] = 1
    limit: SmallLimit = 10

async def search(w, p):
    if p.get('page',1) != 1:
        raise ValueError('page must be 1; continue using library_model_search_more(next_cursor, reason)')
    query=Query.model_validate({k:p[k] for k in Query.model_fields if k in p}).model_dump()
    state={'schema':SCHEMA,'session':p['session'],'query':query,'source_page':1,'page':1,
           'buffer_id':None,'buffer_offset':0,'seen':[],'source_hashes':[], 'exhausted':False}
    return await _page(w,p,state)

def load_cursor(store, p):
    reason=p.get('reason')
    if not isinstance(reason,str) or not 8<=len(reason.strip())<=800:
        raise ValueError('Provide a reason (8..800 characters) why all previous model candidates are unsuitable')
    state=store.get(p['cursor'])
    if state.get('schema')!=SCHEMA:
        raise ValueError('Not a model search cursor')
    if state['session']!=p['session']:
        raise ValueError('Model search cursor belongs to another EDA session; start a fresh search')
    state['reason']=reason.strip()
    return state

async def search_more(w, p):
    state=load_cursor(w.store,p)
    return await _page(w,p,state)

async def _page(w,p,state):
    query=state['query']; selected=[]; excluded=Counter(); scanned=0; fetched=False
    seen=set(state['seen'])
    rows=w.store.get(state['buffer_id'])['items'] if state['buffer_id'] else []
    while len(selected)<query['limit'] and scanned<NATIVE_PAGE_SIZE:
        if state['buffer_offset']>=len(rows):
            if state['exhausted'] or fetched or state['source_page']>MAX_NATIVE_PAGES:
                break
            rows=await w.library_api(p,'search',kind='model3d',libraryUuid=query['library_uuid'],
                                     query=query['keyword'],page=state['source_page'])
            if not isinstance(rows,list) or len(rows)>NATIVE_PAGE_SIZE:
                raise ValueError('Host returned invalid or oversized model search page')
            identities=[(r.get('libraryUuid'),r.get('uuid')) for r in rows if isinstance(r,dict)]
            digest=fingerprint(identities)
            if rows and digest in state['source_hashes']:
                raise ValueError('Host repeated a model search page; refine the query or verify pagination')
            if rows: state['source_hashes'].append(digest)
            state['exhausted']=len(rows)<NATIVE_PAGE_SIZE
            state['source_page']+=1; state['buffer_offset']=0; fetched=True
            state['buffer_id']=w.store.save('library-model-source-page',{'items':rows})
            if not rows: break
        row=rows[state['buffer_offset']]; state['buffer_offset']+=1; scanned+=1
        try:
            if not isinstance(row,dict): raise ValueError('Invalid model record')
            uuid=_identity(row.get('uuid'),'model UUID')
            library=_identity(row.get('libraryUuid'),'library UUID')
            if library!=query['library_uuid']: raise ValueError('Model belongs to another library')
        except ValueError:
            excluded['invalid_identity']+=1
            continue
        identity=library+':'+uuid
        if identity in seen:
            excluded['duplicate']+=1
            continue
        seen.add(identity); selected.append(row)
    state['seen']=sorted(seen)
    buffered=state['buffer_offset']<len(rows)
    more=buffered or (not state['exhausted'] and state['source_page']<=MAX_NATIVE_PAGES)
    number=state['page']; state['page']+=1
    cursor=w.store.save('library-model-search-cursor',state) if more else None
    artifact=w.store.save('library-model-search',{'schema':'library-model-search-result-v1','query':query,
        'session':p['session'],'page':number,'items':selected,'reason':state.get('reason'),
        'checked_at':datetime.now(timezone.utc).isoformat()})
    summary=[]
    for row in selected:
        item={k:row[k] for k in ('uuid','libraryUuid')}
        item.update({k:str(row[k])[:160] for k in ('name','description','type') if row.get(k) is not None})
        summary.append(item)
    result_state=('candidates' if len(selected)==query['limit'] else 'scan_limit') if more else ('exhausted' if state['exhausted'] else 'refine_query')
    return {'items':summary,'page':number,'returned':len(summary),'search_id':artifact,'artifact_id':artifact,
            'next_cursor':cursor,'state':result_state,'scanned':scanned,'excluded':dict(excluded),
            'details':'Full model records stay in the artifact. Continue only after rejecting this batch; inspect finalists. Metadata does not verify mesh fit.'}
