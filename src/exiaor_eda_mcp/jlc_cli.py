"""Read-only access to the official JLCEDA Pro CLI on Windows.

The CLI can run arbitrary code. Keep the executable and subprocess policy here.
All queries are fixed. Target identities travel as JSON data, never as source text.
"""

from contextlib import ExitStack
import base64
import ctypes
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import BinaryIO

from . import __version__, eprj3
from .library_export import _json


class JlcCliError(ValueError):
    """A missing CLI, failed command or unverifiable result."""

    def __init__(self, message, code="invalid_reply"):
        super().__init__(message)
        self.code = code


_MAX_OUTPUT = 10 * 1024 * 1024
_MAX_PROBLEMS = 20
_RECORD_TYPES = frozenset({"COMPONENT", "WIRE", "LINE", "ATTR", "PIN", "BUS", "BUS_ENTRY",
                           "NO_CONNECT", "JUNCTION", "TEXT", "POLYGON", "ARC", "CIRCLE", "RECT"})
_BAD_REPLY = "嘉立创 EDA CLI 返回格式异常，无法确认结果。"
_NO_CLI = "未找到签名有效的嘉立创 EDA 专业版，请检查 Windows 正式版安装。"
_CHANGED = "嘉立创 EDA 安装已变化或无法确认，已停止读取。请重新查询。"

# Only machine-wide install locations. Do not trust PATH, working directory,
# file associations, caller-supplied executables or arbitrary running processes.
_UNINSTALL_KEY = r"Microsoft\Windows\CurrentVersion\Uninstall\{AE7E9847-9DF3-48EC-8A82-766094DE876F}_is1"
_DISCOVER = r"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = "$PSHOME\Modules"
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$paths = foreach ($key in 'HKLM:\SOFTWARE\WOW6432Node', 'HKLM:\SOFTWARE') {
  $app = Get-ItemProperty -LiteralPath "$key\__UNINSTALL_KEY__" -ErrorAction SilentlyContinue
  if ($app.InstallLocation) { $app.InstallLocation }
}
$default = [IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'lceda-pro')
$reason = 'not_installed'
foreach ($root in (@($paths) + $default)) {
  if ($root -notmatch '^[a-zA-Z]:[\\/]') { continue }
  $file = [IO.Path]::Combine($root, 'lceda-pro.exe')
  if (![IO.File]::Exists($file)) { continue }
  $reason = 'signature_invalid'
  $stream = $null
  try {
    if ($pin) { $stream = [IO.File]::OpenRead($file) }
    $sig = Get-AuthenticodeSignature -LiteralPath $file
    if ($sig.Status -ne 'Valid') { continue }
    $name = $sig.SignerCertificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false)
    $info = [Diagnostics.FileVersionInfo]::GetVersionInfo($file)
    if ($name -eq '深圳嘉立创科技集团股份有限公司' -and $info.ProductName -eq '嘉立创EDA(专业版)') {
      $result = @{ path=$file; version=$info.ProductVersion }
      if ($pin) {
        $hash = [Security.Cryptography.SHA256CryptoServiceProvider]::new()
        try { $result.sha256 = [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-','') }
        finally { $hash.Dispose() }
      }
      $result | ConvertTo-Json -Compress
      exit 0
    }
  } finally {
    if ($stream) { $stream.Dispose() }
  }
}
@{ reason=$reason } | ConvertTo-Json -Compress
""".replace("__UNINSTALL_KEY__", _UNINSTALL_KEY)

# No openDocument, activation or netlist export. V4 export can annotate and
# save other documents. A source read requires the same active tab on both sides.
def _document_probe(directory):
    raw = (directory / 'current-document.js').read_bytes()
    if getattr(sys, 'frozen', False):
        manifest = json.loads((directory / 'build-info.json').read_bytes())
        if (manifest.get('version') != __version__
                or manifest.get('document_probe_sha256') != hashlib.sha256(raw).hexdigest()):
            raise JlcCliError('文档读取脚本与构建清单不一致。', 'probe_mismatch')
    return raw.decode('utf-8').removeprefix('export ')


_DOCUMENT_PROBE = _document_probe(Path(__file__).parent / 'data')
_INSPECT = _DOCUMENT_PROBE + r"""
const {project_id, document_id} = __CLI__.args;
let inventory;
const active = await readDocumentIdentity(eda, true, value => { inventory = value; });
const project = inventory ? inventory.project : await eda.dmt_Project.getCurrentProjectInfo();
if (!project) return {project:null,schematics:[],active_document_id:null};
if (!project.uuid || !Array.isArray(project.data)) throw Error('PROJECT_NOT_READY');
const schematics = [];
for (const item of project.data) {
  const sch = item.itemType === 'Board' ? item.schematic : item;
  if (!sch || !['Schematic','CBB Schematic'].includes(sch.itemType)) continue;
  if (!Array.isArray(sch.page) || (sch.parentProjectUuid && sch.parentProjectUuid !== project.uuid))
    throw Error('INCONSISTENT_PROJECT');
  const pages = sch.page.map(page => {
    if ((page.parentProjectUuid && page.parentProjectUuid !== project.uuid) ||
        (page.parentSchematicUuid && page.parentSchematicUuid !== sch.uuid))
      throw Error('INCONSISTENT_PAGE');
    return {id:page.uuid, name:page.name};
  });
  schematics.push({id:sch.uuid, name:sch.name, pages});
}
const isPage = doc => doc?.documentType === 1 && doc.parentProjectUuid === project.uuid && !!doc.tabId;
const result = {project:{id:project.uuid,name:project.friendlyName || project.name},
                schematics,active_document_id:isPage(active) ? active.uuid : null,
                read_only:!!inventory, active_page_only:!!inventory?.partial};
if (document_id) {
  if (project.uuid !== project_id || result.active_document_id !== document_id || !active.tabId ||
      !schematics.some(s => s.pages.some(p => p.id === document_id))) return result;
  const source = await eda.sys_FileManager.getDocumentSource();
  const after = await readDocumentIdentity(eda, true);
  if (!isPage(after) || after.uuid !== document_id || after.tabId !== active.tabId)
    return {...result, read_error:'focus_changed'};
  if (typeof source !== 'string' || !source || source.length > 4194304) throw Error('SOURCE_UNAVAILABLE');
  // Keep multibyte source characters intact across CLI output boundaries.
  const bytes = new TextEncoder().encode(source);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 8192)
    binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  result.source_base64 = btoa(binary);
}
return result;
"""


def _environment():
    return {k: v for k, v in os.environ.items()
            if not k.upper().startswith(("NODE_", "ELECTRON_", "PSMODULEPATH"))}


def _run(program: Path, args: list[str], timeout: float, limit: int = _MAX_OUTPUT, *, cancel=None):
    """Read one bounded JSON reply. Never relay raw CLI diagnostics or logs."""
    try:
        proc = subprocess.Popen(
            [str(program), *args], cwd=program.parent, env=_environment(), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        raise JlcCliError("无法启动嘉立创 EDA CLI。", "launch_failed") from None
    output = []

    def read():
        with proc.stdout as stream:
            try:
                output.append(stream.read(limit + 1))
            except OSError:
                pass

    reader = threading.Thread(target=read, daemon=True)
    deadline = time.monotonic() + timeout
    try:
        reader.start()
        while reader.is_alive() and time.monotonic() < deadline:
            if cancel is not None and cancel.is_set():
                raise JlcCliError("已取消校验。", "cancelled")
            reader.join(min(.1, max(0, deadline - time.monotonic())))
        if reader.is_alive():
            raise subprocess.TimeoutExpired(program.name, timeout)
        if not output or len(output[0]) > limit:
            raise JlcCliError("嘉立创 EDA CLI 输出超出限制或无法读取。")
        status = proc.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        raise JlcCliError("嘉立创 EDA CLI 超时，宿主可能仍在处理，未自动重试。", "timeout") from None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)
    try:
        reply = _json(output[0].decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise JlcCliError(_BAD_REPLY) from None
    if not isinstance(reply, dict):
        raise JlcCliError(_BAD_REPLY)
    if status != 0 or reply.get("ok") is False:
        error = reply.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        reason = code if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{1,64}", code) else "CLI_ERROR"
        code = 'request_timeout' if reason == 'REQUEST_TIMEOUT' else 'command_failed'
        raise JlcCliError(f"嘉立创 EDA CLI 调用失败（{reason}），单次调用未收到成功回执。", code)
    return reply


def _install_locations():
    """Watch both machine registrations, including a change of preferred root."""
    import winreg

    roots = []
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\" + _UNINSTALL_KEY,
                                access=winreg.KEY_QUERY_VALUE | view) as key:
                roots.append(winreg.QueryValueEx(key, "InstallLocation"))
        except FileNotFoundError:
            roots.append(None)
        except OSError:
            raise JlcCliError(_CHANGED, "installation_changed") from None
    return tuple(roots)


def _file_id(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@dataclass(frozen=True)
class _Installation:
    path: Path
    version: str
    pin: BinaryIO | None = None
    snapshot: tuple = ()

    def check(self):
        if self.pin is None:
            return
        try:
            if not self.pin.closed and self.snapshot == (_install_locations(), _file_id(self.path.stat())):
                return
        except OSError:
            pass
        raise JlcCliError(_CHANGED, "installation_changed")


def _pin_executable(path, digest, scope):
    """Bind the signed bytes to a read-only handle until this inspection exits."""
    import _winapi
    import msvcrt

    if not isinstance(digest, str) or not re.fullmatch("[0-9a-fA-F]{64}", digest):
        raise JlcCliError(_NO_CLI, "discovery_failed")
    try:
        # FILE_SHARE_READ only. Deny writes and replacement, including via hard links.
        handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, 1, 0, _winapi.OPEN_EXISTING, 0, 0)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_BINARY | os.O_RDONLY)
        except BaseException:
            _winapi.CloseHandle(handle)
            raise
        stream = scope.enter_context(os.fdopen(fd, "rb"))
        info = os.fstat(fd)
        if info.st_ino and hashlib.file_digest(stream, "sha256").hexdigest() == digest.lower():
            return stream, _file_id(info)
    except OSError:
        pass
    raise JlcCliError(_CHANGED, "installation_changed")


def _discover(*, cancel=None, scope: ExitStack | None = None) -> _Installation:
    if os.name != "nt":
        raise JlcCliError("嘉立创 EDA CLI 接入目前支持 Windows 正式版。", "unsupported_platform")
    directory = ctypes.create_unicode_buffer(32768)
    if not 0 < ctypes.windll.kernel32.GetSystemDirectoryW(directory, len(directory)) < len(directory):
        raise JlcCliError(_NO_CLI)
    powershell = Path(directory.value) / "WindowsPowerShell/v1.0/powershell.exe"
    locations = _install_locations() if scope is not None else ()
    try:
        options = {"cancel": cancel} if cancel is not None else {}
        script = "$pin = $true\n" + _DISCOVER if scope is not None else _DISCOVER
        result = _run(powershell, ["-NoProfile", "-NonInteractive", "-Command", script], 12, 8192, **options)
    except JlcCliError as exc:
        if exc.code in ("timeout", "cancelled"):
            raise
        raise JlcCliError("无法核验嘉立创 EDA 的安装和签名。", "discovery_failed") from None
    if result.get("reason") == "not_installed":
        raise JlcCliError("未找到嘉立创 EDA 专业版，请检查 Windows 正式版安装。", "not_installed")
    if result.get("reason") == "signature_invalid":
        raise JlcCliError("客户端签名、发布者或产品名校验失败，已停止调用。", "signature_invalid")
    path, version = result.get("path"), result.get("version")
    if (not isinstance(path, str) or not Path(path).is_absolute() or Path(path).name != "lceda-pro.exe"
            or not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+(?:\.\d+)?", version)):
        raise JlcCliError(_NO_CLI)
    if scope is None:
        return _Installation(Path(path), version)
    pin, identity = _pin_executable(Path(path), result.get("sha256"), scope)
    return _Installation(Path(path), version, pin, (locations, identity))


def _command(args: list[str], *, installation=None, cancel=None) -> tuple[str, object]:
    client = installation or _discover(cancel=cancel)
    client.check()
    reply = _run(client.path, args, 20, cancel=cancel)
    client.check()
    if reply.get("ok") is not True or "value" not in reply:
        raise JlcCliError(_BAD_REPLY)
    return client.version, reply["value"]


def _id(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value):
        raise JlcCliError("会话、工程或图页标识无效，请重新查询。")
    return value


def _text(value, length=256) -> str:
    result = " ".join(value.split())[:length] if isinstance(value, str) else ""
    try:
        result.encode("utf-8")
    except UnicodeError:
        raise JlcCliError(_BAD_REPLY) from None
    return result


def list_sessions() -> dict:
    """Return official session IDs, without paths or raw host details."""
    return _list_sessions(_discover())


def _list_sessions(installation: _Installation) -> dict:
    version, probe = _command(["doctor"], installation=installation)
    if not isinstance(probe, dict) or type(probe.get("connected")) is not bool:
        raise JlcCliError(_BAD_REPLY)
    result = {"version": version, "data_source": "editor", "sessions": [], "alive": 0,
              "bridge_connected": probe["connected"]}
    if not probe["connected"]:
        return dict(result, state="bridge_disconnected", message="官方桥接未连接，请启动嘉立创 EDA 专业版。")
    if probe.get("versionMatch") is not True:
        return dict(result, state="bridge_mismatch", message="桥接版本与客户端不一致或无法确认，请检查运行版本。")
    _, rows = _command(["session", "list"], installation=installation)
    if not isinstance(rows, list):
        raise JlcCliError(_BAD_REPLY)
    sessions = result["sessions"]
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("headless"), bool):
            raise JlcCliError(_BAD_REPLY)
        session = row.get("sessionId")
        if type(session) is int and session > 0:
            session = str(session)
        session = _id(session)
        if session in seen:
            raise JlcCliError("官方会话标识重复，请刷新后重新选择。", "ambiguous_session")
        seen.add(session)
        title = _text(row.get("title"))
        if "/" in title or "\\" in title:
            title = ""
        sessions.append({
            "session_id": session, "title": title,
            "status": _text(row.get("status")), "headless": row["headless"],
            "origin": _text(row.get("origin")),
        })
    count = sum(row["status"] == "alive" for row in sessions)
    if not count:
        return dict(result, state="no_windows", message="桥接已连接，尚无可用窗口。请打开工程后刷新。")
    return dict(result, alive=count, state="ready", message=f"桥接已连接，{count} 个可用窗口。请按会话 ID 选择。")


def user_window(row):
    return row.get("status") == "alive" and row.get("headless") is False and row.get("origin") == "user"


def session_report(settings=None, *, include_inactive=False):
    """Standalone diagnosis uses only the official client."""
    try:
        result = list_sessions()
    except JlcCliError as exc:
        result = {"data_source": "editor", "version": None, "sessions": [], "alive": 0,
                  "state": "error", "reason": exc.code, "message": str(exc)}
    result["transport"] = "official-cli"
    sessions = result["sessions"]
    visible = [row for row in sessions if user_window(row)]
    result["visible"] = len(visible)
    result["excluded"] = 0 if include_inactive else len(sessions) - len(visible)
    if not include_inactive:
        result["sessions"] = visible
        result["alive"] = len(visible)
    if result.get("state") in ("ready", "no_windows"):
        result["state"] = "ready" if visible else "no_windows"
        result["message"] = (f"官方 CLI 已连接，{len(visible)} 个可见窗口。请按会话 ID 选择。"
                             if visible else "官方 CLI 已连接，没有可见的在线窗口。请打开工程后刷新。")
    return result


def _item(data) -> dict:
    if not isinstance(data, dict):
        raise JlcCliError(_BAD_REPLY)
    return {"id": _id(data.get("id")), "name": _text(data.get("name"))}


def _evidence(source: str, project_id: str, document_id: str) -> dict:
    """Hash only a verified page. The host generates fresh DOCHEAD metadata per read."""
    records = 0
    counts = {}
    try:
        lines = source.lstrip("\ufeff").strip().split("\n")
        for index, line in enumerate(lines):
            if not line.strip():
                continue
            header, delimiter, body = line.strip().partition("||")
            kind = _json(header)["type"]
            # 4.1.126 omits the final record terminator when reading an active tab.
            if (not delimiter or (index + 1 < len(lines) and not body.endswith("|"))
                    or not isinstance(kind, str) or not kind):
                raise ValueError
            payload = body.removesuffix("|")
            meta = _json(payload) if payload else None
            if meta is not None and not isinstance(meta, dict):
                raise ValueError
            if records == 0:
                if kind != "DOCHEAD" or meta["docType"] != "SCH_PAGE" or meta["uuid"] != document_id:
                    raise ValueError
            elif kind == "DOCHEAD":
                raise ValueError
            elif kind in _RECORD_TYPES and meta is not None:
                counts[kind] = counts.get(kind, 0) + 1
            records += 1
        if records < 2:
            raise ValueError
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
        body_digest = hashlib.sha256(source.partition("\n")[2].encode("utf-8")).hexdigest()
    except (KeyError, TypeError, ValueError, RecursionError):
        raise JlcCliError("原理图源码身份或记录流无法核实。", "source_unverified") from None
    return {"project_id": project_id, "document_id": document_id, "sha256": digest,
            "body_sha256": body_digest, "records": records, "record_types": counts}


def inspect_session(session_id: str, project_id: str | None = None, document_id: str | None = None) -> dict:
    """Inspect the focused project. Only an explicitly targeted active page can supply evidence."""
    session_id = _id(session_id)
    if project_id is not None or document_id is not None:
        project_id, document_id = _id(project_id), _id(document_id)

    def require_visible(installation):
        rows = _list_sessions(installation)["sessions"]
        if not any(row["session_id"] == session_id and user_window(row) for row in rows):
            raise JlcCliError("只能读取用户已打开的可见窗口，请刷新会话。", "window_not_visible")

    args = json.dumps({"project_id": project_id, "document_id": document_id})
    with ExitStack() as scope:
        installation = _discover(scope=scope)
        require_visible(installation)
        version, data = _command(["invoke", "--session", session_id, "--code", _INSPECT,
                                  "--args", args, "--timeout", "12000"], installation=installation)
        require_visible(installation)
    if not isinstance(data, dict) or "project" not in data or not isinstance(data.get("schematics"), list):
        raise JlcCliError(_BAD_REPLY)
    project = _item(data["project"]) if data["project"] is not None else None
    active = data.get("active_document_id")
    if active is not None:
        active = _id(active)
    schematics, page_ids = [], set()
    for row in data["schematics"]:
        item = _item(row)
        if not project or not isinstance(row.get("pages"), list):
            raise JlcCliError(_BAD_REPLY)
        pages = [_item(page) for page in row["pages"]]
        for page in pages:
            if page["id"] in page_ids:
                raise JlcCliError(_BAD_REPLY)
            page_ids.add(page["id"])
        schematics.append({**item, "pages": pages})
    if data.get("read_error") == "focus_changed":
        raise JlcCliError("读取期间活动标签页发生变化，结果已丢弃。请重新查询。", "focus_changed")
    if "read_error" in data:
        raise JlcCliError(_BAD_REPLY)
    if active and active not in page_ids:
        raise JlcCliError("活动图页与工程目录不一致，请等待加载完成后重新查询。", "page_mismatch")
    state, message = ("ready", "活动原理图页已确认。")
    if not project:
        state, message = "no_project", "窗口尚无活动工程，请等待工程加载或打开工程。"
    elif not active:
        state, message = "no_active_page", "请先在该窗口激活目标原理图页，再读取源码摘要。"
    result = {"version": version, "session_id": session_id, "project": project,
              "data_source": "editor", "state": state, "message": message,
              "schematics": schematics, "active_document_id": active}
    if data.get("read_only") is True:
        result["read_only"] = True
        result["message"] = "已交叉核对当前原理图，仅可只读复核。"
        if data.get("active_page_only") is True:
            result["inventory_scope"] = "active_page"
            result["message"] = "EDA 部分接口超时，仅列出已核验的当前原理图页，暂不可编辑。"
    if document_id is not None:
        if not project:
            raise JlcCliError(message, state)
        if project["id"] != project_id:
            raise JlcCliError("当前工程与指定工程不一致，请重新选择窗口。", "project_mismatch")
        if not active:
            raise JlcCliError(message, state)
        if document_id != active or not isinstance(data.get("source_base64"), str):
            raise JlcCliError("活动图页或标签与指定目标不一致，未自动切换。", "page_mismatch")
        try:
            source = base64.b64decode(data["source_base64"], validate=True).decode("utf-8")
        except ValueError:
            raise JlcCliError(_BAD_REPLY) from None
        result["evidence"] = _evidence(source, project_id, document_id)
    return result


def _snapshot(path: str | Path) -> bytes:
    try:
        return eprj3.read_sheet(path)
    except (TypeError, OSError, ValueError):
        raise JlcCliError("需要本地 .esch2 文件，源文件须非空且不能超过 32 MiB 或包含链接。") from None


def _count(number) -> int:
    if type(number) is not int or number < 0:
        raise JlcCliError(_BAD_REPLY)
    return number


def validate_schematic(path: str | Path, *, batch=None, cancel=None) -> dict:
    """Validate an immutable copy. Process success alone does not imply a valid file."""
    raw = _snapshot(path)
    try:
        with tempfile.TemporaryDirectory(prefix="exiaor-validate-") as directory:
            copy = Path(directory) / "page.esch2"
            copy.write_bytes(raw)
            if batch is None:
                options = {"cancel": cancel} if cancel is not None else {}
                version, result = _command(["format", "validate", "--file", str(copy),
                                            "--max-problems", str(_MAX_PROBLEMS)], **options)
            else:
                version, result = batch.validate_copy(copy)
            if copy.read_bytes() != raw:
                raise JlcCliError("校验副本内容发生变化。", "copy_changed")
    except OSError:
        raise JlcCliError("无法准备或清理原理图校验副本。") from None
    if (not isinstance(result, dict) or not isinstance(result.get("ok"), bool)
            or not isinstance(result.get("summary"), dict) or not isinstance(result.get("input"), dict)
            or not isinstance(result.get("problems"), list)):
        raise JlcCliError(_BAD_REPLY)
    summary = {k: _count(result["summary"].get(k)) for k in ("error", "warning", "info")}
    if (_count(result["input"].get("bytes")) != len(raw) or result["ok"] != (summary["error"] == 0)
            or len(result["problems"]) != min(_MAX_PROBLEMS, sum(summary.values()))):
        raise JlcCliError(_BAD_REPLY)
    problems = []
    for problem in result["problems"][:_MAX_PROBLEMS]:
        if not isinstance(problem, dict) or problem.get("severity") not in ("error", "warning", "info"):
            raise JlcCliError(_BAD_REPLY)
        line = problem.get("fileLine")
        problems.append({
            "severity": problem["severity"], "code": _text(problem.get("code"), 80),
            "message": _text(problem.get("message"), 320), "hint": _text(problem.get("hint"), 320),
            "line": _count(line) if line is not None else None,
        })
    if any(sum(p["severity"] == level for p in problems) > count for level, count in summary.items()):
        raise JlcCliError(_BAD_REPLY)
    return {"version": version, "sha256": hashlib.sha256(raw).hexdigest(), "valid": result["ok"],
            "records": _count(result["input"].get("records")), "summary": summary, "problems": problems,
            "problems_truncated": sum(summary.values()) > len(problems)}
