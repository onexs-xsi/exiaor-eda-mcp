"""Launch errors never become successful starts or engineering retries."""
import os
from types import SimpleNamespace

import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp import transport


@pytest.mark.skipif(os.name != 'nt', reason='Native WMI boundary')
@pytest.mark.parametrize('return_code,pid', [(2, 0), (0, 0)])
def test_windows_launch_rejects_provider_errors_and_invalid_pid(return_code, pid, monkeypatch):
    from exiaor_eda_mcp.service_launch import _launch_windows
    import win32com.client

    class NativeObject(SimpleNamespace):
        def SpawnInstance_(self):
            return NativeObject()

        def Methods_(self, name):
            assert name == 'Create'
            return SimpleNamespace(InParameters=NativeObject())

    class WMI:
        def Get(self, name):
            assert name in ('Win32_ProcessStartup', 'Win32_Process')
            return NativeObject()

        def ExecMethod(self, name, method, parameters):
            assert (name, method) == ('Win32_Process', 'Create')
            return SimpleNamespace(ReturnValue=return_code, ProcessId=pid)

    monkeypatch.setattr(win32com.client, 'GetObject', lambda moniker: WMI())
    with pytest.raises(OSError, match='Windows service launch'):
        _launch_windows(['C:/app/tool.exe', 'service'], {'EXIAOR_EDA_MCP_DATA_DIR': 'D:/isolated'}, 'C:/app')


async def test_failed_launcher_does_not_retry_or_send_engineering_request(tmp_path, monkeypatch):
    from exiaor_eda_mcp import service_launch
    attempts = []

    async def unavailable(*args, **kwargs):
        attempts.append('connect')
        raise OSError('No listener')

    def rejected(settings):
        attempts.append('launch')
        raise OSError('Windows service launch rejected')

    monkeypatch.setattr(transport, 'connect', unavailable)
    monkeypatch.setattr(service_launch, 'launch_service', rejected)
    with pytest.raises(OSError, match='launch rejected'):
        await transport.request(Settings(tmp_path, 12345, 'secret'), 'component.patch', {'allow_write': True})
    assert attempts == ['connect', 'launch']
    assert not (tmp_path / 'service-instance.json').exists()
