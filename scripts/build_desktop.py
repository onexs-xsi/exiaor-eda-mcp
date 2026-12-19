"""Build an offline Windows directory with native GUI, MCP CLI and the editor adapter."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

from exiaor_eda_mcp import APP_ID, CLI_EXE, GUI_EXE, BRAND, MCP_TITLE, PRODUCT, WORKBENCH_CAPTION, WORKBENCH_TITLE, __version__


def build_grid_search(source: Path, work: Path):
    compiler = shutil.which('g++') if sys.platform == 'win32' else None
    if compiler is None:
        return []
    destination = work / 'pcb-grid-search.dll'
    subprocess.run([compiler, '-std=c++17', '-O3', '-shared', '-static', '-s', '-Wl,--no-insert-timestamp',
                    str(source), '-o', str(destination)], check=True)
    return [(str(destination), 'exiaor_eda_mcp/data')]


def copy_python_runtime(root: Path, target: Path) -> None:
    from exiaor_eda_mcp.python_runtime import verify_runtime
    source = root / '.exiaor-eda-mcp' / 'python'
    integrity = verify_runtime(source)
    if not integrity['valid']:
        raise RuntimeError(f'Bundled Python runtime failed integrity verification: {integrity}')
    worker = root / 'src' / 'exiaor_eda_mcp' / 'python_worker.py'
    if not worker.is_file():
        raise RuntimeError(f'Python execution worker is missing: {worker}')
    destination = target / 'python'
    shutil.copytree(source, destination)
    shutil.copy2(worker, destination / 'exiaor_eda_mcp_worker.py')
    integrity = verify_runtime(destination)
    if not integrity['valid']:
        raise RuntimeError(f'Copied Python runtime failed integrity verification: {integrity}')


def icon(path):
    from io import BytesIO
    from PIL import Image
    source = Path(__file__).resolve().parents[1] / 'src/exiaor_eda_mcp/data/exiaor.png'
    sizes = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
    entries, pixels = bytearray(), bytearray()
    with Image.open(source) as image:
        for size in sizes:
            png = BytesIO()
            image.resize((size, size), Image.Resampling.LANCZOS).save(png, 'PNG')
            entries += struct.pack('<BBBBHHII', size % 256, size % 256, 0, 0, 1, 32,
                                   png.tell(), 6 + 16 * len(sizes) + len(pixels))
            pixels += png.getvalue()
    path.write_bytes(struct.pack('<HHH', 0, 1, len(sizes)) + entries + pixels)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--staging', action='store_true', help='Build beside the active version so its process or working directory cannot lock the output')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    from exiaor_eda_mcp.build_info import assert_release_versions
    assert_release_versions(root,__version__)
    from prepare_python_runtime import prepare_runtime
    prepare_runtime(root / '.exiaor-eda-mcp' / 'python')
    from exiaor_eda_mcp.build_info import source_digest
    output = root / 'dist' / (__version__ + ('-staging' if args.staging else ''))
    work = root / '.exiaor-eda-mcp' / 'desktop-build' / __version__
    work.mkdir(parents=True, exist_ok=True)
    from exiaor_eda_mcp.cli_host import adapter_source
    adapter = work / 'cli-host.js'
    adapter.write_bytes(adapter_source().encode('utf-8'))
    manifest = {'version': __version__, 'source_sha256': source_digest(root/'src'/'exiaor_eda_mcp'),
                'cli_host_sha256': hashlib.sha256(adapter.read_bytes()).hexdigest(),
                'document_probe_sha256': hashlib.sha256(
                    (root/'src'/'exiaor_eda_mcp'/'data'/'current-document.js').read_bytes()).hexdigest()}
    (root/'src'/'exiaor_eda_mcp'/'data'/'build-info.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    output.mkdir(parents=True, exist_ok=True)
    # Readers ignore a bundle until every build/copy step has completed.
    (output / APP_ID / 'desktop-release.json').unlink(missing_ok=True)
    if not (output / APP_ID).resolve().is_relative_to((root / 'dist').resolve()):
        raise ValueError('Build output escapes the intended Windows distribution directory')
    icon_path = work / 'exiaor-eda-mcp.ico'
    icon(icon_path)
    grid_search = build_grid_search(root / 'src/exiaor_eda_mcp/data/pcb_grid_search.cpp', work)
    spec = work / 'exiaor-eda-mcp.spec'
    # Keep PE filenames in sync with download verification and handoff.
    # Windows shows the localized product and application names from PE resources.
    windows_version = (*map(int, __version__.split('.')), 0)
    spec.write_text(f'''from PyInstaller.utils.hooks import collect_data_files, copy_metadata
from PyInstaller.utils.win32.versioninfo import (
    VSVersionInfo, FixedFileInfo, StringFileInfo, StringTable, StringStruct, VarFileInfo, VarStruct,
)

def metadata(title, filename):
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers={windows_version!r}, prodvers={windows_version!r}),
        kids=[
            StringFileInfo([StringTable('080404B0', [
                StringStruct('CompanyName', {BRAND!r}),
                StringStruct('ProductName', {PRODUCT!r}),
                StringStruct('FileDescription', title),
                StringStruct('InternalName', title),
                StringStruct('OriginalFilename', filename),
                StringStruct('FileVersion', {__version__!r}),
                StringStruct('ProductVersion', {__version__!r}),
            ])]),
            VarFileInfo([VarStruct('Translation', [2052, 1200])]),
        ],
    )

datas = collect_data_files('exiaor_eda_mcp') + copy_metadata('exiaor-eda-mcp')
datas += copy_metadata('mcp')
datas.append(({str(adapter)!r}, 'exiaor_eda_mcp/data'))
a = Analysis([{str(root / 'scripts/desktop_entry.py')!r}], pathex=[{str(root / 'src')!r}], datas=datas, binaries={grid_search!r},
             hiddenimports=['websockets.asyncio.server','websockets.asyncio.client'],
             excludes=['tkinter','PySide6.QtQml','PySide6.QtQuick','PySide6.QtWebEngineCore'])
pyz = PYZ(a.pure)
gui = EXE(pyz,a.scripts,[],exclude_binaries=True,name={APP_ID!r},console=False,icon={str(icon_path)!r},version=metadata({WORKBENCH_TITLE!r}, {GUI_EXE!r}))
cli = EXE(pyz,a.scripts,[],exclude_binaries=True,name={Path(CLI_EXE).stem!r},console=True,icon={str(icon_path)!r},version=metadata({MCP_TITLE!r}, {CLI_EXE!r}))
coll = COLLECT(gui,cli,a.binaries,a.datas,name={APP_ID!r})
''', encoding='utf-8')
    system = Path(os.environ.get('SYSTEMROOT', r'C:\Windows'))
    # Binding Qt against unrelated Poppler/Conda ICU DLLs on the developer PATH
    # produces a valid-looking package whose QtCore import fails on Windows.
    # Keep discovery inside this interpreter and Windows' own runtime directories.
    trusted_path = [system / 'System32', system, Path(sys.base_prefix), Path(sys.executable).parent]
    environment = {**os.environ, 'PATH': os.pathsep.join(str(path) for path in trusted_path)}
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--distpath', str(output),
                    '--workpath', str(work / 'work'), str(spec)], cwd=root, env=environment, check=True)
    target = output / APP_ID
    for meta in (target / '_internal').glob('*.dist-info'):
        for item in ('direct_url.json', 'RECORD', 'INSTALLER', 'REQUESTED', 'uv_cache.json'):
            (meta / item).unlink(missing_ok=True)
    copy_python_runtime(root, target)
    installed = target / '_internal/exiaor_eda_mcp/data/cli-host.js'
    if hashlib.sha256(installed.read_bytes()).hexdigest() != manifest['cli_host_sha256']:
        raise RuntimeError('The packaged CLI adapter differs from the verified input')
    if any(target.rglob('*.eext')) or (target / 'updates').exists():
        raise RuntimeError('Unexpected extension assets in the desktop distribution')
    shutil.copy2(root / 'LICENSE', target / 'LICENSE')
    shutil.copy2(root / 'THIRD_PARTY.md', target / 'THIRD_PARTY.md')
    # Keep the upstream notices with the redistributable shared libraries.
    from importlib.metadata import distributions
    licenses = target / 'licenses'
    for distribution in distributions():
        for file in distribution.files or []:
            if '.dist-info/licenses/' in str(file).replace('\\', '/'):
                destination = licenses / distribution.metadata['Name'] / Path(str(file).replace('\\', '/').split('/licenses/', 1)[1])
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(distribution.locate_file(file), destination)
    (target / '使用说明.txt').write_text(
        f'{WORKBENCH_CAPTION} · v{__version__}\n\n'
        f'双击 {GUI_EXE} 阅读并确认授权，随后启动工作台和后台服务。\n'
        '打开支持官方 CLI 的嘉立创 EDA 专业版，打开工程和图页。\n'
        '在工作台「连接设置」重新检测窗口，核对客户端版本和目标图纸。\n'
        '「工程与图纸」按工程、板和原理图展示图页。关闭前请保存并占用目标，确认暂停手动编辑。\n'
        '从错误提示或「运行日志」反馈时默认附带本次诊断日志，可取消。预览并确认后才会发送。\n'
        f'MCP 客户端命令为 {CLI_EXE}，参数为 serve。各客户端自动具有独立身份。\n'
        'Python 执行工具使用随附 python 目录中的 CPython 3.15.2，无需系统 Python；包含标准库与 EXIAOR SDK，不包含 pip 或第三方包。\n'
        '脚本在独立进程运行，可访问本机文件和网络；该执行环境不是操作系统安全沙箱。\n'
        '更新中心支持匿名检查和下载。最新正式版 https://github.com/onexs-xsi/exiaor-eda-mcp/releases/latest\n'
        '首次授权框默认勾选，确认后向 onexs.xyz 发送专用机器码、安装实例、日期、系统类别、版本和使用及升级事件，保留 90 天。拒绝或在更新中心撤回授权后退出，后台与 MCP 服务停用。\n'
        '对应源码见 https://github.com/onexs-xsi/exiaor-eda-mcp/releases ，本项目许可为 AGPL-3.0-only。\n'
        f'请保留整个 {APP_ID} 文件夹，不能只复制其中的 exe。\n'
        '第三方组件授权文件位于 _internal 对应模块目录和 licenses 目录。\n', encoding='utf-8-sig')
    release_receipt = target / 'desktop-release.json'
    temporary = release_receipt.with_suffix('.tmp')
    temporary.write_text(json.dumps({'version': __version__, 'handoff_protocol': 1, 'complete': True,
                                    'source_sha256': manifest['source_sha256'], 'cli_host_sha256': manifest['cli_host_sha256']}, indent=2), encoding='utf-8')
    temporary.replace(release_receipt)
    print(json.dumps({'version': __version__, 'directory': str(target), 'gui': str(target / GUI_EXE)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
