"""Explicit offline profile migration; originals and both AppData views are preserved."""
from contextlib import contextmanager, closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
from uuid import uuid4

from .config import default_directory, legacy_directory, read_token, service_port


class ProfileInUse(ValueError):
    pass


class ProfileConflict(ValueError):
    pass


def migration_error_message(error):
    if isinstance(error, ProfileInUse):
        return '本机服务端口仍在使用。请等待任务结束，退出旧工作台并用旧版 CLI 的 stop 命令停止后台后重试。'
    if isinstance(error, ProfileConflict):
        return '新数据目录已存在，未覆盖或合并。请核对该目录和凭据，已完成迁移时请重新启动工作台。'
    if isinstance(error, sqlite3.Error):
        return '无法读取或校验旧数据库。请确认旧后台已退出，并检查数据库和可用磁盘空间。'
    if isinstance(error, OSError):
        return '无法备份或写入数据。请确认旧后台已停止，并检查文件占用、目录权限和可用磁盘空间。'
    return '无法完成迁移。请检查旧目录、凭据和数据文件是否完整，确保源目录与目标目录相互独立。'


def physical_file(path):
    path = Path(path)
    if os.name != 'nt':
        return str(path.resolve())
    import ctypes
    import msvcrt
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE,wintypes.LPWSTR,wintypes.DWORD,wintypes.DWORD]
    kernel.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    with path.open('rb') as stream:
        buffer = ctypes.create_unicode_buffer(32768)
        length = kernel.GetFinalPathNameByHandleW(msvcrt.get_osfhandle(stream.fileno()),buffer,len(buffer),0)
        if not length or length >= len(buffer):raise ctypes.WinError(ctypes.get_last_error())
        return buffer.value.removeprefix('\\\\?\\')


@contextmanager
def profile_lock(directory):
    path = directory / 'service.lock'
    stream = path.open('a+b')
    acquired = False
    try:
        stream.seek(0,2)
        if not stream.tell():stream.write(b'0');stream.flush()
        stream.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        acquired=True
        yield
    finally:
        if acquired:
            stream.seek(0)
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(),fcntl.LOCK_UN)
        stream.close()


def copy_profile(source, destination):
    if destination.exists():raise ValueError('Profile backup destination already exists')
    if any(path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()) for path in source.rglob('*')):
        raise ValueError('Profile contains redirected links; explicit migration review is required')
    shutil.copytree(source,destination,ignore=shutil.ignore_patterns('service.lock','service-instances','state.sqlite3','state.sqlite3-wal','state.sqlite3-shm'))
    database=source/'state.sqlite3'
    if database.exists():
        with closing(sqlite3.connect(database.as_uri()+'?mode=ro',uri=True)) as src, closing(sqlite3.connect(destination/'state.sqlite3')) as dst:
            src.backup(dst)
            if dst.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise ValueError('Migrated database failed integrity check')


def migrate_profile(source=None, target=None, *, port=None, additional_sources=()):
    source=Path(source or legacy_directory()).resolve();target=Path(target or default_directory()).resolve()
    if not source.is_dir() or not (source/'token').is_file():raise ValueError('No legacy profile with a token exists')
    if source==target or source.is_relative_to(target) or target.is_relative_to(source):raise ValueError('Source and target profiles must be separate directories')
    if Path(physical_file(source/'token')) != (source/'token').resolve():
        raise ValueError('Legacy AppData is virtualized in this process; run migration from the standalone workbench/native process')
    if target.exists():raise ProfileConflict('Shared profile already exists; automatic overwrite or merge is refused')
    if port is None:
        port = service_port()
    try:
        with socket.create_connection(('127.0.0.1',port),timeout=.2):
            raise ProfileInUse('Stop the EXIAOR workbench/background service before migration')
    except OSError:
        pass
    token=read_token(source)
    target.parent.mkdir(parents=True,exist_ok=True)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+uuid4().hex[:8]
    backups=target.parent/'profile-backups'/stamp
    stage=target.parent/(target.name+'.migrating-'+uuid4().hex)
    with profile_lock(source):
        copy_profile(source,backups/'legacy')
        extras=[]
        for i,value in enumerate(additional_sources):
            extra=Path(value).resolve()
            if extra==source:continue
            if not extra.is_dir():raise ValueError('An additional legacy profile is missing')
            if backups.is_relative_to(extra) or target.is_relative_to(extra):raise ValueError('Backup would recurse into its source')
            copy_profile(extra,backups/f'additional-{i}')
            extras.append(str(extra))
        copy_profile(backups/'legacy',stage)
        if read_token(stage)!=token:raise ValueError('Migration changed the pairing credential')
        identity={'schema':1,'profile_id':uuid4().hex,'created_by':'profile-migration'}
        profile = stage/'profile.json'
        if profile.is_file():
            identity = json.loads(profile.read_text(encoding='utf-8'))
            if not isinstance(identity, dict) or not isinstance(identity.get('profile_id'), str) or not identity['profile_id']:
                raise ValueError('Invalid profile identity')
        else:
            profile.write_text(json.dumps(identity,indent=2),encoding='utf-8')
        report={'schema':1,'state':'migrated','source':str(source),'target':str(target),'backup_directory':str(backups),
                'additional_sources':extras,'profile_id':identity['profile_id'],'credentials_preserved':True,'database_integrity':'ok' if (stage/'state.sqlite3').exists() else 'no_database'}
        (stage/'migration.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        stage.rename(target)
    return report


def profile_diagnostics(settings):
    info={'directory':str(settings.directory),'shared_default':str(default_directory()),'uses_shared_default':settings.directory.resolve()==default_directory().resolve()}
    try:
        info['physical_token_file']=physical_file(settings.directory/'token')
        path=settings.directory/'profile.json'
        if path.is_file() and path.stat().st_size<=4096:info['profile_id']=json.loads(path.read_text(encoding='utf-8')).get('profile_id')
    except (OSError,ValueError):info['identity_unavailable']=True
    return info
