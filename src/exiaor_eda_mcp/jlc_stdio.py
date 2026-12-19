"""Private sequential JLCEDA stdio clients. No shell or external MCP server."""
from contextlib import suppress
import json
from pathlib import Path
import subprocess
import threading
import time

from .jlc_cli import (JlcCliError, _BAD_REPLY, _MAX_OUTPUT, _MAX_PROBLEMS,
                      _discover, _environment)
from .library_export import _json

_PROTOCOL = "2025-06-18"
_TARGET = "format.validate"


def _require(ok):
    if not ok:
        raise JlcCliError(_BAD_REPLY)


def _object(raw):
    try:
        result = _json(raw)
    except (ValueError, TypeError, RecursionError):
        raise JlcCliError(_BAD_REPLY) from None
    _require(isinstance(result, dict))
    return result


class PrivateClient:
    """One owner, one outstanding request. Concrete clients pin command schemas."""

    commands = {}
    reply_limit = _MAX_OUTPUT
    rpc_timeout = 20

    def __init__(self, deadline, cancel):
        self.deadline = deadline
        self.cancel = cancel
        self.sequence = 0
        self.process = None

    def _check(self):
        if self.cancel is not None and self.cancel.is_set():
            raise JlcCliError("已取消官方 CLI 请求。", "cancelled")
        if time.monotonic() >= self.deadline:
            raise JlcCliError("已达到官方 CLI 的时间上限。", "time_limit")

    def __enter__(self):
        self._check()
        installation = _discover(cancel=self.cancel)
        exe, self.version = installation.path, installation.version
        self._check()
        try:
            self.process = subprocess.Popen(
                [str(exe), "--mcp", "stdio"], cwd=exe.parent, env=_environment(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), shell=False,
            )
        except OSError:
            raise JlcCliError("无法启动官方 CLI 进程。", "launch_failed") from None
        try:
            hello = self._rpc("initialize", {
                "protocolVersion": _PROTOCOL, "capabilities": {},
                "clientInfo": {"name": "exiaor-project-check", "version": "1.0"},
            })
            server = hello.get("serverInfo")
            _require(hello.get("protocolVersion") == _PROTOCOL and isinstance(server, dict)
                     and server.get("name") == "JLCEDA Pro")
            actual = server.get("version")
            if not isinstance(actual, str) or not (actual == self.version or actual.startswith(self.version + ".")):
                raise JlcCliError("官方 CLI 进程与已验签客户端版本不符。", "version_mismatch")
            self._rpc("notifications/initialized", {}, notify=True)
            tools = self._rpc("tools/list", {}).get("tools")
            _require(isinstance(tools, list) and all(isinstance(t, dict) for t in tools))
            names = [t.get("name") for t in tools]
            _require(all(names.count(name) == 1 for name in ("lceda-pro.help", "lceda-pro.call")))
            for command, required in self.commands.items():
                help_info = self._tool("lceda-pro.help", {"path": command})
                schema = help_info.get("inputSchema")
                _require(help_info.get("path") == command and isinstance(schema, dict)
                         and isinstance(schema.get("properties"), dict)
                         and required <= schema["properties"].keys())
            return self
        except BaseException:
            self._close(abort=True)
            raise

    def _close(self, *, abort):
        # Only this batch's stdio child is owned here. Never stop the editor bridge.
        proc = self.process
        if abort and proc.poll() is None:
            proc.kill()
        with suppress(OSError):
            proc.stdin.close()
        try:
            status = proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
            status = -1
        finally:
            proc.stdout.close()
        if status != 0 and not abort:
            raise JlcCliError("批量校验进程异常退出，请复核结果。", "process_exit")

    def __exit__(self, kind, value, traceback):
        self._close(abort=kind is not None)

    def _rpc(self, method, params, *, notify=False):
        self._check()
        self.sequence += 1
        frame = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            frame["id"] = self.sequence
        payload = json.dumps(frame, allow_nan=False).encode("ascii") + b"\n"
        proc = self.process
        output = []

        def exchange():
            try:
                proc.stdin.write(payload)
                proc.stdin.flush()
                if not notify:
                    line = proc.stdout.readline(self.reply_limit + 1)
                    # Windows JLCEDA 4.1.128 emits an initial CRLF before initialize.
                    if method == "initialize" and line in (b"\r\n", b"\n"):
                        line = proc.stdout.readline(self.reply_limit + 1)
                    output.append(line)
            except (OSError, ValueError):
                output.append(b"")

        # Bound both a blocked write and a stalled/oversized line on Windows pipes.
        worker = threading.Thread(target=exchange, daemon=True)
        limit = time.monotonic() + self.rpc_timeout
        worker.start()
        while worker.is_alive():
            self._check()
            if time.monotonic() >= limit:
                raise JlcCliError("官方 CLI 超时，已停止本次调用。", "timeout")
            worker.join(.05)
        self._check()
        if notify and not output:
            return
        if not output or not output[0]:
            raise JlcCliError("官方 CLI 连接中断。", "process_exit")
        line = output[0]
        _require(len(line) <= self.reply_limit and line.endswith(b"\n"))
        reply = _object(line)
        _require(reply.get("jsonrpc") == "2.0" and type(reply.get("id")) is int
                 and reply["id"] == self.sequence and "error" not in reply
                 and isinstance(reply.get("result"), dict))
        return reply["result"]

    def _tool(self, name, args):
        result = self._rpc("tools/call", {"name": name, "arguments": args})
        blocks = result.get("content")
        _require(isinstance(blocks, list) and len(blocks) == 1
                 and isinstance(blocks[0], dict) and blocks[0].get("type") == "text"
                 and isinstance(blocks[0].get("text"), str))
        data = _object(blocks[0]["text"])
        error = data.get("error")
        if (name == "lceda-pro.call" and data.get("ok") is False and isinstance(error, dict)
                and error.get("code") == "REQUEST_TIMEOUT"):
            raise JlcCliError("官方 CLI 未在时限内确认请求。", "request_timeout")
        _require(result.get("isError") is False)
        return data


class FormatBatch(PrivateClient):
    """This client can only validate a bounded copy."""

    commands = {_TARGET: {"file", "maxProblems"}}

    def validate_copy(self, path: Path):
        result = self._tool("lceda-pro.call", {
            "path": _TARGET, "input": {"file": path.as_posix(), "maxProblems": _MAX_PROBLEMS},
        })
        _require(result.get("ok") is True and result.get("path") == _TARGET)
        data = result.get("data")
        _require(isinstance(data, dict) and isinstance(data.get("input"), dict)
                 and isinstance(data["input"].get("path"), str)
                 and Path(data["input"]["path"]) == path)
        return self.version, data
