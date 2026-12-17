"""Request-local permissions for operations that may open an EDA project."""
from contextlib import contextmanager
from contextvars import ContextVar
import sys

from .jlc_cli import JlcCliError

NOTICE = "打开本地工程（包括隐藏副本）可能使所有 EDA 窗口从全在线变为半离线。"
ASK = (NOTICE + "请先说明具体工程和影响，并询问用户是否允许打开。"
       "用户已明确要求打开该工程时只需事先提示，无需重复询问。")
_open = ContextVar("local_project_open", default=False)


def check_open():
    if not _open.get():
        raise JlcCliError(ASK, "local_open_required")


@contextmanager
def permitted_open(decision):
    """Scope permission to this operation, including its nested copy checks."""
    if decision not in ("user_requested", "user_confirmed"):
        raise JlcCliError(ASK, "local_open_required")
    token = _open.set(True)
    try:
        yield
    finally:
        _open.reset(token)


def run_native(decision, function, *args, **kwargs):
    with permitted_open(decision):
        return function(*args, **kwargs)


def console_decision(explicit, targets):
    # Keep stdout reserved for machine-readable results, including on refusal.
    print(NOTICE, file=sys.stderr, flush=True)
    if explicit:
        return "user_requested"
    if sys.stdin.isatty() and sys.stderr.isatty():
        print("允许为此次操作打开本地工程副本吗？" + " ".join(map(ascii, targets)) +
              " [y/N] ", file=sys.stderr, end="", flush=True)
        if sys.stdin.readline().strip().lower() in ("y", "yes", "是"):
            return "user_confirmed"
    raise JlcCliError(ASK + "已明确授权的单次命令可使用 --open-local。", "local_open_required")
