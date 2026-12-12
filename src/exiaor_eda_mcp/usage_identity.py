"""Application-specific pseudonyms. Never serialize a raw OS identifier or a path."""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import re
import secrets
import sys
from uuid import UUID


def _seed(directory: Path) -> str:
    try:
        if sys.platform == 'win32':
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Microsoft\Cryptography',
                                0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
                value = winreg.QueryValueEx(key, 'MachineGuid')[0]
        elif sys.platform == 'linux':
            value = Path('/etc/machine-id').read_text('ascii').strip()
        else:
            value = ''
        if isinstance(value, str) and UUID(value).int:
            return UUID(value).hex
    except (OSError, ValueError):
        pass
    # No platform identifier available. Limit continuity to this user profile.
    path = directory / 'usage-device-fallback'
    try:
        with path.open('x', encoding='ascii') as out:
            out.write(secrets.token_hex(16))
    except FileExistsError:
        pass
    value = path.read_text('ascii')
    if not re.fullmatch('[0-9a-f]{32}', value):
        raise ValueError('Invalid device fallback')
    return value


def _digest(label, *values):
    material = '\0'.join(('exiaor-eda-mcp', 'v2', label, *values))
    return sha256(material.encode('utf-8')).hexdigest()


@lru_cache(maxsize=8)
def identifiers(directory):
    from .usage_reporting import identity
    if not identity(directory):
        raise ValueError('Usage permission required')
    device = _digest('device', sys.platform, _seed(Path(directory)))
    folder = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[2]
    # Both executables in one portable directory have the same file-system identity.
    stat = folder.stat()
    born = getattr(stat, 'st_birthtime_ns', 0)
    instance = _digest('install', device, str(stat.st_dev), str(stat.st_ino), str(born))
    return device, instance[:32]


def display_code(directory):
    from .usage_reporting import identity
    if not identity(directory):
        return ''
    try:
        device, _ = identifiers(directory)
        return sha256(bytes.fromhex(device)).hexdigest()[:16].upper()
    except (ValueError, OSError):
        return ''
