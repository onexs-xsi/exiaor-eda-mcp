"""Entry point shared by the Windows GUI and its companion console executable."""
import multiprocessing
import os
from pathlib import Path
import sys


def startup_folder():
    from exiaor_eda_mcp.config import default_directory
    folder = Path(os.environ.get('EXIAOR_EDA_MCP_DATA_DIR', default_directory()))
    # Neither log may create the migration target before the offline copy.
    if folder == default_directory() and not (folder / 'token').exists():
        folder = folder.parent
    folder.mkdir(parents=True, exist_ok=True)
    return folder


if __name__ == '__main__':
    multiprocessing.freeze_support()
    # A windowed frozen executable has no console streams. Keep library error
    # reporting functional for the background service without opening a console.
    if sys.stdout is None or sys.stderr is None:
        stream = (startup_folder() / 'desktop.log').open('a', encoding='utf-8', buffering=1)
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream
    from exiaor_eda_mcp.cli import main
    if os.environ.get('EXIAOR_EDA_MCP_DEBUG_STARTUP') == '1':
        import faulthandler
        trace = (startup_folder() / 'startup-trace.log').open('w', encoding='utf-8')
        faulthandler.dump_traceback_later(8, file=trace)
    main()
