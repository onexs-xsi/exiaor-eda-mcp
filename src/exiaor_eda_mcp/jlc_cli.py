"""Read-only access to the official JLCEDA Pro CLI on Windows.

The CLI can run arbitrary code. Only this module owns its executable, arguments
and fixed query. Target identities travel as JSON data, never as source text.
"""

import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time

from . import eprj3
from .library_export import _json


class JlcCliError(ValueError):
    """A missing CLI, failed command or unverifiable result."""


_MAX_OUTPUT = 10 * 1024 * 1024
_MAX_PROBLEMS = 20
_RECORD_TYPES = frozenset({"COMPONENT", "WIRE", "LINE", "ATTR", "PIN", "BUS", "BUS_ENTRY",
                           "NO_CONNECT", "JUNCTION", "TEXT", "POLYGON", "ARC", "CIRCLE", "RECT"})
_BAD_REPLY = "嘉立创 EDA CLI 返回格式异常，无法确认结果。"
_NO_CLI = "未找到签名有效的嘉立创 EDA 专业版，请检查 Windows 正式版安装。"

# Only machine-wide install locations. Do not trust PATH, working directory,
# file associations, caller-supplied executables or arbitrary running processes.
_DISCOVER = r"""
$ErrorActionPreference = 'Stop'
$env:PSModulePath = "$PSHOME\Modules"
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$paths = foreach ($key in 'HKLM:\SOFTWARE\WOW6432Node', 'HKLM:\SOFTWARE') {
  $app = Get-ItemProperty -LiteralPath "$key\Microsoft\Windows\CurrentVersion\Uninstall\{AE7E9847-9DF3-48EC-8A82-766094DE876F}_is1" -ErrorAction SilentlyContinue
  if ($app.InstallLocation) { $app.InstallLocation }
}
$default = [IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'lceda-pro')
foreach ($root in (@($paths) + $default)) {
  if ($root -notmatch '^[a-zA-Z]:[\\/]') { continue }
  $file = [IO.Path]::Combine($root, 'lceda-pro.exe')
  if (![IO.File]::Exists($file)) { continue }
  $sig = Get-AuthenticodeSignature -LiteralPath $file
  if ($sig.Status -ne 'Valid') { continue }
  $name = $sig.SignerCertificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false)
  $info = [Diagnostics.FileVersionInfo]::GetVersionInfo($file)
  if ($name -eq '深圳嘉立创科技集团股份有限公司' -and $info.ProductName -eq '嘉立创EDA(专业版)') {
    @{ path=$file; version=$info.ProductVersion } | ConvertTo-Json -Compress
    exit 0
  }
}
exit 1
"""

# No openDocument, activation or netlist export. V4 export can annotate and
# save other documents. A source read requires the same active tab on both sides.
_INSPECT = r"""
const {project_id, document_id} = __CLI__.args;
const project = await eda.dmt_Project.getCurrentProjectInfo();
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
const active = await eda.dmt_SelectControl.getCurrentDocumentInfo();
const isPage = doc => doc?.documentType === 1 && doc.parentProjectUuid === project.uuid;
const result = {project:{id:project.uuid,name:project.friendlyName || project.name},
                schematics,active_document_id:isPage(active) ? active.uuid : null};
if (document_id) {
  if (project.uuid !== project_id || result.active_document_id !== document_id || !active.tabId ||
      !schematics.some(s => s.pages.some(p => p.id === document_id))) return result;
  const source = await eda.sys_FileManager.getDocumentSource();
  const after = await eda.dmt_SelectControl.getCurrentDocumentInfo();
  if (!isPage(after) || after.uuid !== document_id || after.tabId !== active.tabId)
    throw Error('FOCUS_CHANGED');
  if (typeof source !== 'string' || !source || source.length > 4194304) throw Error('SOURCE_UNAVAILABLE');
  result.source = source;
}
return result;
"""


def _run(program: Path, args: list[str], timeout: float, limit: int = _MAX_OUTPUT):
    """Read one bounded JSON reply. Never relay raw CLI diagnostics or logs."""
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("NODE_", "ELECTRON_", "PSMODULEPATH"))}
    try:
        proc = subprocess.Popen(
            [str(program), *args], cwd=program.parent, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        raise JlcCliError("无法启动嘉立创 EDA CLI。") from None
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
        reader.join(timeout)
        if reader.is_alive():
            raise subprocess.TimeoutExpired(program.name, timeout)
        if not output or len(output[0]) > limit:
            raise JlcCliError("嘉立创 EDA CLI 输出超出限制或无法读取。")
        status = proc.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        raise JlcCliError("嘉立创 EDA CLI 超时，宿主可能仍在处理，未自动重试。") from None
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
        raise JlcCliError(f"嘉立创 EDA CLI 调用失败（{reason}），未自动重试。")
    return reply


def _discover() -> tuple[Path, str]:
    if os.name != "nt":
        raise JlcCliError("嘉立创 EDA CLI 接入目前支持 Windows 正式版。")
    directory = ctypes.create_unicode_buffer(32768)
    if not 0 < ctypes.windll.kernel32.GetSystemDirectoryW(directory, len(directory)) < len(directory):
        raise JlcCliError(_NO_CLI)
    powershell = Path(directory.value) / "WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = _run(powershell, ["-NoProfile", "-NonInteractive", "-Command", _DISCOVER], 12, 8192)
    except JlcCliError:
        raise JlcCliError(_NO_CLI) from None
    path, version = result.get("path"), result.get("version")
    if (not isinstance(path, str) or not Path(path).is_absolute() or Path(path).name != "lceda-pro.exe"
            or not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+(?:\.\d+)?", version)):
        raise JlcCliError(_NO_CLI)
    return Path(path), version


def _command(args: list[str]) -> tuple[str, object]:
    executable, version = _discover()
    reply = _run(executable, args, 20)
    if reply.get("ok") is not True or "value" not in reply:
        raise JlcCliError(_BAD_REPLY)
    return version, reply["value"]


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
    version, rows = _command(["session", "list"])
    if not isinstance(rows, list):
        raise JlcCliError(_BAD_REPLY)
    sessions = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("headless"), bool):
            raise JlcCliError(_BAD_REPLY)
        session = row.get("sessionId")
        if type(session) is int and session > 0:
            session = str(session)
        sessions.append({
            "session_id": _id(session), "title": _text(row.get("title")),
            "status": _text(row.get("status")), "headless": row["headless"],
            "origin": _text(row.get("origin")),
        })
    return {"version": version, "sessions": sessions}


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
        raise JlcCliError("原理图源码身份或记录流无法核实。") from None
    return {"project_id": project_id, "document_id": document_id, "sha256": digest,
            "body_sha256": body_digest, "records": records, "record_types": counts}


def inspect_session(session_id: str, project_id: str | None = None, document_id: str | None = None) -> dict:
    """Inspect the focused project. Only an explicitly targeted active page can supply evidence."""
    session_id = _id(session_id)
    if project_id is not None or document_id is not None:
        project_id, document_id = _id(project_id), _id(document_id)
    args = json.dumps({"project_id": project_id, "document_id": document_id})
    version, data = _command(["invoke", "--session", session_id, "--code", _INSPECT,
                              "--args", args, "--timeout", "12000"])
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
    result = {"version": version, "session_id": session_id, "project": project,
              "schematics": schematics, "active_document_id": active}
    if document_id is not None:
        if (not project or project["id"] != project_id or document_id != active or document_id not in page_ids
                or not isinstance(data.get("source"), str)):
            raise JlcCliError("请先在指定 EDA 会话中激活目标工程和原理图页，未自动切换。")
        result["evidence"] = _evidence(data["source"], project_id, document_id)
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


def validate_schematic(path: str | Path) -> dict:
    """Validate an immutable copy. Process success alone does not imply a valid file."""
    raw = _snapshot(path)
    try:
        with tempfile.TemporaryDirectory(prefix="exiaor-validate-") as directory:
            copy = Path(directory) / "page.esch2"
            copy.write_bytes(raw)
            version, result = _command(["format", "validate", "--file", str(copy),
                                        "--max-problems", str(_MAX_PROBLEMS)])
    except OSError:
        raise JlcCliError("无法准备或清理原理图校验副本。") from None
    if (not isinstance(result, dict) or not isinstance(result.get("ok"), bool)
            or not isinstance(result.get("summary"), dict) or not isinstance(result.get("input"), dict)
            or not isinstance(result.get("problems"), list)):
        raise JlcCliError(_BAD_REPLY)
    summary = {k: _count(result["summary"].get(k)) for k in ("error", "warning", "info")}
    if _count(result["input"].get("bytes")) != len(raw) or result["ok"] != (summary["error"] == 0):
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
