"""Locate the optional Board Lab installation without importing GPU dependencies."""
import json
import os
from pathlib import Path
import re
import sys


def runtime_root() -> Path:
    if configured := os.environ.get('EXIAOR_EDA_MCP_LAB_RUNTIME_DIR'):
        return Path(configured).expanduser().resolve()
    if getattr(sys, 'frozen', False):
        app = Path(sys.executable).resolve().parent
        if app.parent.parent.name == 'dist':
            return app.parent.parent.parent / 'lab_runtime'
        return app / 'lab_runtime'
    return Path(__file__).resolve().parents[3] / 'lab_runtime'


def active_runtime(root: Path) -> Path:
    """Only activate a verified local release within this runtime directory."""
    marker = root / 'current.json'
    if not marker.is_file():
        return root
    try:
        item = json.loads(marker.read_text(encoding='utf-8'))
        key = item.get('release') if isinstance(item, dict) else None
        if isinstance(key, str) and re.fullmatch(r'[0-9a-f]{64}', key):
            candidate = root / 'releases' / key
            if candidate.resolve() == root.resolve() / 'releases' / key:
                return candidate
    except (ValueError, OSError):
        pass
    # A broken selection must never redirect execution elsewhere or break CPU mode.
    return root / 'unavailable'


def interpreter(directory: Path) -> Path:
    return directory / 'venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
