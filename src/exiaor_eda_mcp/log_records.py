"""Shared, bounded diagnostic metadata; raw engineering payloads stay in artifacts."""
import re
import os
import json


def process_birth(pid):
    if os.name != 'nt':
        try:
            from pathlib import Path
            return Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()[19]
        except (OSError,IndexError): return None
    import ctypes
    from ctypes import wintypes
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];kernel.OpenProcess.restype=wintypes.HANDLE
    kernel.GetProcessTimes.argtypes=[wintypes.HANDLE,*([ctypes.POINTER(wintypes.FILETIME)]*4)]
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=kernel.OpenProcess(0x1000,False,pid)
    if not handle:return None
    try:
        times=[wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle,*[ctypes.byref(v) for v in times]):return None
        return str((times[0].dwHighDateTime<<32)|times[0].dwLowDateTime)
    finally:kernel.CloseHandle(handle)


PROCESS_BIRTH=process_birth(os.getpid())

PRIVATE = re.compile(r'token|password|secret|authorization|api.?key', re.I)
OBSERVERS = {'job.list', 'engineering_jobs', 'dashboard.state', 'logs', 'performance.read', 'storage.usage', 'artifact.slice',
             'observability.query', 'observability.trace', 'observability.events', 'observability.export',
             'performance_read', 'storage_usage', 'debug_logs', 'artifact_slice', 'activity_query'}
QUIET_POLL_OPERATIONS = frozenset({'dashboard.state', 'logs'})


def message(value, secrets=(), limit=1500):
    text = str(value)
    for secret in secrets:
        if secret: text = text.replace(secret, '[REDACTED]')
    text = re.sub(r'(?i)((?:token|password|secret|authorization|api[_-]?key)[\s\"\x27:=]+)(?:Bearer\s+)?[^\s,;\"\x27}]+', r'\1[REDACTED]', text)
    text = re.sub(r'\b[A-Za-z0-9+/=_-]{120,}\b', '[LONG DATA]', text)
    return ''.join(c for c in text if c in '\n\t' or ord(c) >= 32)[:limit]


def metadata(value, secrets=(), depth=0):
    if depth > 4: return '[nested]'
    if isinstance(value, dict):
        return {str(k)[:100]: '[REDACTED]' if PRIVATE.search(str(k)) else
                '[payload omitted]' if str(k) in {'args','parameters','base64','source','result'} else
                message(v, secrets, 8000) if str(k) == 'error_details' and isinstance(v, str) else
                metadata(v, secrets, depth+1) for k,v in list(value.items())[:40]}
    if isinstance(value, (list, tuple)): return [metadata(v, secrets, depth+1) for v in value[:30]]
    return message(value, secrets) if isinstance(value, str) else value if value is None or type(value) in (int,float,bool) else message(value,secrets)


def outcome(value):
    if not isinstance(value, dict): return {}
    selected = {k:v for k,v in value.items() if k in {'state','result_state','execution_state','acceptance','requires_attention','job_id','artifact_id','response_mode'}
                and (v is None or type(v) in (bool,int,float) or isinstance(v,str) and len(v)<200)}
    for field in ('data', 'result'):
        if isinstance(value.get(field), dict):
            inner = outcome(value[field])
            selected.update({k:v for k,v in inner.items() if k not in selected or k in {'artifact_id','response_mode','result_state'}})
    if value.get('response_mode') == 'artifact' and type(value.get('bytes')) is int:
        selected['raw_response_bytes'] = value['bytes']
    error = value.get('error') or value.get('error_message')
    if error:
        if isinstance(error, dict):
            selected['error_message'] = message(error.get('message') or error.get('reason') or error.get('code') or '未提供错误说明')
            if error.get('code') is not None:selected['error_code'] = message(error['code'])
            if error.get('type'):selected['error_type'] = message(error['type'])
            if error.get('details'):
                detail=error['details']
                selected['error_details'] = message(detail if isinstance(detail,str) else json.dumps(metadata(detail),ensure_ascii=False), limit=8000)
        else:
            selected['error_message'] = message(error)
            if isinstance(error,str) and len(error)>1500:selected['error_details']=message(error,limit=8000)
    for field in ('error_code','error_type','error_details'):
        if value.get(field):
            detail=value[field]
            if isinstance(detail,(dict,list,tuple)):detail=json.dumps(metadata(detail),ensure_ascii=False)
            selected[field]=message(detail,limit=8000 if field=='error_details' else 1500)
    if value.get('warnings'):
        selected['requires_attention']=True
        selected['warning_count']=len(value['warnings']) if isinstance(value['warnings'],(list,dict)) else 1
        warnings=value['warnings'] if isinstance(value['warnings'],list) else [value['warnings']]
        selected['warning_messages']=[message(w.get('message') or w.get('reason') or w.get('code') or metadata(w))
                                      if isinstance(w,dict) else message(w) for w in warnings[:10]]
    return selected


def exception_info(error, secrets=()):
    """Keep useful structured rejections without recording argument values."""
    result={'error_type':type(error).__name__,'error_message':message(error,secrets)}
    if type(error).__name__=='ValidationError':
        result['error_message']='工具参数校验未通过'
        from pydantic import ValidationError
        if isinstance(error,ValidationError):
            result['error_details']='\n'.join('字段 '+'.'.join(map(str,item.get('loc',())))+'：'+str(item.get('type','invalid'))
                for item in error.errors(include_input=False,include_url=False)[:30])
    code=getattr(error,'code',None)
    if code:result['error_code']=message(code,secrets)
    details=getattr(error,'details',None)
    if details:
        result['error_details']=message(details if isinstance(details,str) else json.dumps(metadata(details,secrets),ensure_ascii=False),secrets,8000)
    elif len(str(error))>1500 and type(error).__name__!='ValidationError':
        result['error_details']=message(error,secrets,8000)
    cause=error.__cause__
    for _ in range(3):
        if cause is None or cause is error:break
        if getattr(cause,'code',None):result.setdefault('error_code',message(cause.code,secrets))
        detail=getattr(cause,'details',None)
        if detail:
            result.setdefault('error_details',message(detail if isinstance(detail,str) else json.dumps(metadata(detail,secrets),ensure_ascii=False),secrets,8000))
        cause=cause.__cause__
    return result
