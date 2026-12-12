"""SQLite-side artifact projection; only selected chunks cross into Python."""
import hashlib
import json
from pathlib import Path
import sqlite3
from uuid import uuid4
import zlib

from .store import CAS_ENVELOPE_LEN, CAS_PREFIX, CAS_SUFFIX, cas_digest, resolved_value_sql

NAMES={'object':'dict','array':'list','text':'str','integer':'int','real':'float','true':'bool','false':'bool','null':'NoneType'}


class NonstandardJson(ValueError): pass


def validate_path(path):
    if (not isinstance(path,list) or len(path)>20 or any(type(x) not in (str,int) for x in path)
            or any((isinstance(x,str) and len(x)>1024) or (type(x) is int and x<0) for x in path)):
        raise ValueError('path must contain at most 20 literal keys/nonnegative indices')


def projection(db,key,path):
    resolved=resolved_value_sql('value')
    valid=db.execute(f'WITH src AS (SELECT {resolved} AS value FROM artifacts WHERE id=?) SELECT json_valid(value) FROM src',(key,)).fetchone()
    if valid is None:raise ValueError('Unknown artifact: '+key)
    if not valid[0]:raise NonstandardJson('Nonstandard Python JSON requires compatibility reading')
    ctes=[
        f'src AS (SELECT {resolved} AS value FROM artifacts WHERE id=?)',
        "n0 AS (SELECT json_type(value) AS type, CASE WHEN json_type(value) IN ('object','array','integer') THEN value ELSE json_extract(value,'$') END AS value FROM src)",
    ]
    args=[key]
    for i,part in enumerate(path):
        expected='array' if type(part) is int else 'object'
        ctes.append(f"n{i+1} AS (SELECT j.type,CASE WHEN j.type='integer' THEN j.json -> j.fullkey ELSE j.value END AS value FROM n{i},json_each(CASE WHEN n{i}.type='{expected}' THEN n{i}.value ELSE '[]' END) j WHERE j.key=? AND n{i}.type='{expected}')")
        args.append(part)
    return 'WITH '+','.join(ctes)+' ',args,'n'+str(len(path))


def slice_projected(store,key,path,offset,limit,mode='value'):
    validate_path(path)
    if mode not in ('value','json'):raise ValueError('mode must be value or json')
    if mode=='json' and not path:
        resolved=resolved_value_sql('value')
        row=store.db.execute(f'WITH src AS (SELECT {resolved} AS value FROM artifacts WHERE id=?) SELECT length(value),substr(value,?,?) FROM src',(key,offset+1,limit)).fetchone()
        if row is None:raise ValueError('Unknown artifact: '+key)
        return {'artifact_id':key,'path':path,'offset':offset,'total':row[0],'text':row[1],'value_type':'json',
                'next_offset':offset+len(row[1]) if offset+len(row[1])<row[0] else None,'projection':'sqlite','unit':'unicode_code_points'}
    cte,args,node=projection(store.db,key,path)
    if mode=='json':
        text=f"CASE WHEN type='text' THEN json_quote(value) WHEN type='true' THEN 'true' WHEN type='false' THEN 'false' WHEN type='null' THEN 'null' ELSE cast(value AS TEXT) END"
        row=store.db.execute(cte+f'SELECT length({text}),substr({text},?,?) FROM {node}',(*args,offset+1,limit)).fetchone()
        if row is None:raise ValueError('Artifact path is missing or has an incompatible type')
        return {'artifact_id':key,'path':path,'offset':offset,'total':row[0],'text':row[1],'value_type':'json',
                'next_offset':offset+len(row[1]) if offset+len(row[1])<row[0] else None,'projection':'sqlite','unit':'unicode_code_points'}
    total="CASE WHEN type='text' THEN length(value) WHEN type='array' THEN json_array_length(value) WHEN type='object' THEN (SELECT count(*) FROM json_each(value)) ELSE 1 END"
    info=store.db.execute(cte+f'SELECT type,{total} FROM {node}',args).fetchone()
    if info is None:raise ValueError('Artifact path is missing or has an incompatible type')
    kind,total=info
    if kind=='text' and store.db.execute(cte+f'SELECT instr(value,char(0)) FROM {node}',args).fetchone()[0]:
        raise NonstandardJson('Embedded NUL requires Python string slicing')
    result={'artifact_id':key,'path':path,'offset':offset,'total':total,'value_type':NAMES[kind],'projection':'sqlite'}
    if kind=='text':
        result['text']=store.db.execute(cte+f'SELECT substr(value,?,?) FROM {node}',(*args,offset+1,limit)).fetchone()[0]
        result['unit']='unicode_code_points';count=len(result['text'])
    elif kind in ('array','object'):
        sql=f'''SELECT j.key,j.type,
            CASE WHEN j.type='integer' THEN j.json -> j.fullkey
                 WHEN length(cast(j.value AS BLOB))<=1024 THEN j.value ELSE NULL END,
            coalesce(length(cast(j.value AS BLOB)),0),
            CASE WHEN j.type='text' THEN length(j.value) WHEN j.type='array' THEN json_array_length(j.value)
                 WHEN j.type='object' THEN (SELECT count(*) FROM json_each(j.value)) ELSE NULL END
            FROM {node},json_each({node}.value) j LIMIT ? OFFSET ?'''
        rows=store.db.execute(cte+sql,(*args,min(limit,20),offset)).fetchall()
        result['items']=[]
        for child,typ,payload,size,length in rows:
            entry={'path':[*path,child]}
            if size<=1024 or typ in ('integer','real','true','false','null'):
                entry.update(value=store._decode(typ,payload),inline=True)
            else:entry.update(value_type=NAMES[typ],inline=False,length=length)
            result['items'].append(entry)
        # Long literal paths/escaped strings must not recursively create new large-response artifacts.
        while len(result['items'])>1 and len(json.dumps(result,ensure_ascii=False).encode('utf-8'))>45000:
            result['items'].pop()
        count=len(result['items'])
    else:
        row=store.db.execute(cte+f'SELECT value FROM {node}',args).fetchone()
        result['value']=store._decode(kind,row[0]) if offset==0 else None;count=int(offset==0)
    result['next_offset']=offset+count if offset+count<total else None
    return result


def export_artifact(directory,key):
    directory=Path(directory);db=sqlite3.connect((directory/'state.sqlite3').as_uri()+'?mode=ro',uri=True)
    db.execute('BEGIN');folder=directory/'exports';folder.mkdir(exist_ok=True)
    target=folder/f'artifact-{uuid4().hex}.json'
    try:
        prefix_len,suffix_len=len(CAS_PREFIX),len(CAS_SUFFIX)
        suffix_pos,digest_pos=CAS_ENVELOPE_LEN-suffix_len+1,prefix_len+1
        row=db.execute(
            f"SELECT CASE WHEN length(value)=? AND substr(value,1,?)=? AND substr(value,?,?)=? "
            f"THEN substr(value,?,64) ELSE NULL END, length(value) FROM artifacts WHERE id=?",
            (CAS_ENVELOPE_LEN,prefix_len,CAS_PREFIX,suffix_pos,suffix_len,CAS_SUFFIX,digest_pos,key),
        ).fetchone()
        if row is None:raise ValueError('Unknown artifact: '+key)
        digest,raw_chars=row
        blob=None
        if digest and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='artifact_blobs'").fetchone():
            blob=db.execute('SELECT payload FROM artifact_blobs WHERE digest=?',(digest,)).fetchone()
        if blob is not None:
            with target.open('wb') as stream:
                stream.write(zlib.decompress(blob[0]))
        else:
            with target.open('w',encoding='utf-8',newline='') as stream:
                for offset in range(0,raw_chars,65536):
                    stream.write(db.execute('SELECT substr(value,?,65536) FROM artifacts WHERE id=?',(offset+1,key)).fetchone()[0])
        with target.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
        return {'path':str(target),'artifact_id':key,'bytes':target.stat().st_size,'sha256':digest}
    except BaseException:
        target.unlink(missing_ok=True);raise
    finally:db.rollback();db.close()
