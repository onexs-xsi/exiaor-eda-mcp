from dataclasses import dataclass, field
import os
from pathlib import Path
import secrets

from . import APP_ID


@dataclass(frozen=True)
class Settings:
    directory: Path
    port: int
    token: str = field(repr=False)
    service_id: str | None = None

    @property
    def url(self) -> str:
        return f'ws://127.0.0.1:{self.port}'


def legacy_directory() -> Path:
    # Migration source only. Prefer the most recent shared profile over AppData.
    shared = Path(os.environ.get('USERPROFILE') or Path.home()) / '.otool' / 'jlceda'
    if (shared / 'token').is_file():
        return shared
    return Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'OTool' / 'JLCEDA'


def default_directory() -> Path:
    # AppData is redirected inside packaged desktop processes. The user-profile
    # directory is shared by the workbench, stdio MCP and ordinary processes.
    return Path(os.environ.get('USERPROFILE') or Path.home()) / f'.{APP_ID}' / 'jlceda'


def read_token(directory: Path) -> str:
    path = directory / 'token'
    if path.stat().st_size > 4096:
        raise ValueError('Local connection token file is invalid')
    token = path.read_text(encoding='utf-8-sig').strip()
    if not token:
        raise ValueError('Local connection token file is empty')
    return token


def settings() -> Settings:
    root = Path(os.environ.get('EXIAOR_EDA_MCP_DATA_DIR', str(default_directory())))
    if root == default_directory() and not (root / 'token').exists() and (legacy_directory() / 'token').exists():
        # Do not silently create a second identity, or copy a running SQLite DB.
        raise RuntimeError('检测到旧版工作台数据。请先运行 migrate-profile 显式迁移；旧目录和凭据将保留。')
    root.mkdir(parents=True, exist_ok=True)
    token_path = root / 'token'
    try:
        # Exclusive creation prevents two starting Codex sessions from replacing a token.
        with token_path.open('x', encoding='utf-8') as stream:
            stream.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    token = read_token(root)
    return Settings(root, int(os.environ.get('EXIAOR_EDA_MCP_PORT', '18767')), token)
