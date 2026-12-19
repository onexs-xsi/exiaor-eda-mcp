"""Real child processes, synthetic MCP frames. No EDA installation required."""
import asyncio
import hashlib
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from exiaor_eda_mcp import jlc_stdio, project_check, project_tools
from exiaor_eda_mcp.jlc_cli import _Installation
from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.mcp_server import create_server


SERVER = r'''
import sys,json,pathlib,time
mode=sys.argv[1]
print('',flush=True)
for line in sys.stdin:
    req=json.loads(line)
    if 'id' not in req:continue
    method=req['method']
    if method=='initialize':
        val=dict(protocolVersion='2025-06-18',serverInfo=dict(name='JLCEDA Pro',version='4.1.128.test' if mode!='version' else '4.1.1280'))
    elif method=='tools/list':
        val={'tools':[{'name':'lceda-pro.'+s} for s in ('help','call')]}
    else:
        tool=req['params']['name']
        target=req['params']['arguments']
        assert target['path']=='format.validate'
        if tool=='lceda-pro.help':
            data=dict(path='format.validate',inputSchema=dict(properties=dict(file={},maxProblems={})))
        else:
            assert tool=='lceda-pro.call' and target['input']['maxProblems']==20
            path=pathlib.Path(target['input']['file'])
            raw=path.read_bytes()
            if mode=='timeout':time.sleep(10)
            if mode=='exit':sys.exit(3)
            if mode=='oversized':
                print('x'*9000,flush=True)
                continue
            if mode=='mutate':path.write_bytes(b'changed')
            invalid=raw==b'bad'
            result={'ok':not invalid,'input':{'path':str(path),'bytes':len(raw),'records':1},
                    'summary':{'error':int(invalid),'warning':0,'info':0},
                    'problems':[dict(severity='error',code='INVALID')] if invalid else []}
            data=dict(ok=True,path='format.validate',data=result)
            if mode=='path':result['input']['path']='private'
            if mode=='bytes':result['input']['bytes']+=1
            if mode=='wrong_command':data['path']='invoke'
            if mode=='bad_ok':data['ok']=False
            if mode=='request_id':req['id']+=1
            if mode=='no_summary':result.pop('summary')
            if mode=='duplicate':print('{"id":0,"id":0}',flush=True);continue
        val=dict(isError=mode=='is_error',content=[dict(type='text',text=json.dumps(data))])
    print(json.dumps(dict(jsonrpc='2.0',id=req['id'],result=val)),flush=True)
if mode=='bad_shutdown':sys.exit(2)
'''


@pytest.fixture
def client(monkeypatch, tmp_path):
    launched = []
    discovered = []
    real = subprocess.Popen

    def install(mode):
        def discover(**kw):
            discovered.append(mode)
            return _Installation(Path(sys.executable), "4.1.128")

        def launch(args, **kw):
            assert args == [sys.executable, "--mcp", "stdio"]
            assert not kw["shell"] and not any(k.upper().startswith(("NODE_", "ELECTRON_")) for k in kw["env"])
            child = real([sys.executable, "-I", "-u", "-c", SERVER, mode], **kw)
            launched.append(child)
            return child

        monkeypatch.setattr(jlc_stdio, "_discover", discover)
        monkeypatch.setattr(jlc_stdio.subprocess, "Popen", launch)

    monkeypatch.setenv("NODE_OPTIONS", "private")
    monkeypatch.setenv("ELECTRON_RUN_AS_NODE", "1")
    monkeypatch.setattr(jlc_stdio, "_MAX_OUTPUT", 4096)
    yield install, launched, discovered
    assert all(p.poll() is not None for p in launched)


def inventory(tmp_path, n):
    pages = []
    index = tmp_path / "sample.eprj3"
    index.write_bytes(b"{}")
    for i in range(n):
        path = tmp_path / f"示例 {i}.esch2"
        raw = b"bad" if i == 1 else b"good"
        path.write_bytes(raw)
        pages.append(dict(file=path.name, sha256=hashlib.sha256(raw).hexdigest(), components=[], net_labels=[]))
    return index, dict(pages=pages, warnings=[], state="complete", fingerprint="same")


@pytest.mark.parametrize("n", [5, 20, 64, 65])
def test_one_verified_child_and_nested_failure(client, tmp_path, monkeypatch, n):
    install, launched, discovered = client
    install("normal")
    index, data = inventory(tmp_path, n)
    monkeypatch.setattr(project_check.eprj3, "inspect_eprj3", lambda _: data)
    result = project_check.analyze_project(index, validate=True)
    assert result["state"] == ("failed" if n <= 64 else "incomplete")
    assert result["coverage"] == dict(total=n, checked=min(n, 64), transport="stdio",
                                       reason=None if n <= 64 else "file_limit")
    assert not result["formats"][1]["valid"] and result["formats"][0]["valid"]
    assert len(launched) == len(discovered) == 1
    assert str(tmp_path) not in str(result)


@pytest.mark.parametrize("mode", ["exit", "path", "bytes", "wrong_command", "version", "bad_ok", "request_id",
                                  "is_error", "duplicate", "no_summary", "oversized", "mutate", "bad_shutdown"])
def test_fail_closed_no_fallback(client, tmp_path, monkeypatch, mode):
    install, launched, discovered = client
    install(mode)
    index, data = inventory(tmp_path, 2)
    monkeypatch.setattr(project_check.eprj3, "inspect_eprj3", lambda _: data)
    result = project_check.analyze_project(index, validate=True)
    assert result["state"] == "incomplete" and result["coverage"]["reason"]
    assert "private" not in str(result)
    assert len(launched) == len(discovered) == 1


@pytest.mark.parametrize("cancel", [True, False])
def test_interrupt_blocked_read(client, tmp_path, monkeypatch, cancel):
    client[0]("timeout")
    index, data = inventory(tmp_path, 2)
    event = threading.Event()
    monkeypatch.setattr(project_check.eprj3, "inspect_eprj3", lambda _: data)
    monkeypatch.setattr(project_check, "_FORMAT_SECONDS", 3 if cancel else .4)
    if cancel:
        threading.Timer(.4, event.set).start()
    start = time.monotonic()
    r = project_check.analyze_project(index, validate=True, cancel=event)
    assert time.monotonic() - start < 5
    assert r["state"] == "incomplete" and not r["formats"]
    assert r["coverage"]["reason"] == ("cancelled" if cancel else "time_limit")


def test_changed_source_during_batch(client, tmp_path, monkeypatch):
    client[0]("normal")
    index, data = inventory(tmp_path, 2)
    values = iter([data, {"fingerprint": "new"}])
    monkeypatch.setattr(project_check.eprj3, "inspect_eprj3", lambda _: next(values))
    with pytest.raises(ValueError, match="变更"):
        project_check.analyze_project(index, validate=True)


def test_partial_result_survives_artifact_pack(tmp_path):
    report = dict(state="incomplete", data_source="disk", coverage=dict(checked=2, total=65, reason="cancelled"),
                  pages=["a"*50000])
    packed = project_tools._bounded(tmp_path, lambda: report)
    assert packed["response_mode"] == "artifact"
    assert packed["coverage"] == report["coverage"] and packed["state"] == "incomplete"


async def test_mcp_cancellation_signals_worker(tmp_path, monkeypatch):
    started, stopped = threading.Event(), threading.Event()

    def check(path, *, cancel, **kwargs):
        started.set()
        if cancel.wait(5):
            stopped.set()
        return {"state": "incomplete"}

    monkeypatch.setattr(project_tools, "analyze_project", check)
    server = create_server(Settings(tmp_path, 18767, "offline"))
    task = asyncio.create_task(server.call_tool("eprj3_check", dict(local_files="user_selected", source="demo", validate=True)))
    assert await asyncio.to_thread(started.wait, 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(stopped.wait, 2)
