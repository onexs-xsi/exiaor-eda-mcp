"""Start the persistent service independently of a short-lived MCP client."""
import os
import subprocess
import sys

from .config import Settings


def launch_service(settings: Settings) -> int:
    frozen = getattr(sys, 'frozen', False)
    command = ([sys.executable, 'service'] if frozen else
               [sys.executable, '-m', 'exiaor_eda_mcp', 'service'])
    environment = {**os.environ, 'EXIAOR_EDA_MCP_DATA_DIR': str(settings.directory),
                   'EXIAOR_EDA_MCP_PORT': str(settings.port)}
    if frozen:
        environment['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    if os.name == 'nt':
        # The MCP SDK owns a non-breakaway KILL_ON_JOB_CLOSE job. A normal
        # CreateProcess child dies when the first stdio client disconnects.
        # Local WMI creates in the caller's user context outside that job.
        return _launch_windows(command, environment, os.getcwd())
    with (settings.directory / 'service.log').open('ab') as log:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, env=environment,
                                   stdout=log, stderr=log, start_new_session=True, close_fds=True)
    return process.pid


def _launch_windows(command: list[str], environment: dict[str, str], directory: str, *, show_window: int = 0) -> int:
    # Static imports let PyInstaller collect the COM runtime and its hooks.
    import pythoncom
    import win32com.client

    pythoncom.CoInitialize()
    service = startup = process = parameters = result = None
    try:
        service = win32com.client.GetObject(r'winmgmts:{impersonationLevel=impersonate}!\\.\root\cimv2')
        startup = service.Get('Win32_ProcessStartup').SpawnInstance_()
        startup.ShowWindow = show_window
        # CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT. The latter is not
        # exposed by Python's subprocess module, but is a Win32 startup flag.
        startup.CreateFlags = 0x08000000 | 0x00000400
        startup.EnvironmentVariables = [key + '=' + value for key, value in
                                        sorted(environment.items(), key=lambda pair: pair[0].casefold())]
        process = service.Get('Win32_Process')
        parameters = process.Methods_('Create').InParameters.SpawnInstance_()
        parameters.CommandLine = subprocess.list2cmdline(command)
        parameters.CurrentDirectory = directory
        parameters.ProcessStartupInformation = startup
        result = service.ExecMethod('Win32_Process', 'Create', parameters)
        code = int(result.ReturnValue)
        pid = int(result.ProcessId or 0)
        if code != 0 or pid <= 0:
            raise OSError(f'Windows service launch failed (WMI result {code}, PID {pid})')
        return pid
    except OSError:
        raise
    except Exception as error:
        raise OSError('Windows service launch failed through the local WMI provider') from error
    finally:
        # COM proxies must be released before their worker apartment is closed.
        result = parameters = process = startup = service = None
        pythoncom.CoUninitialize()
