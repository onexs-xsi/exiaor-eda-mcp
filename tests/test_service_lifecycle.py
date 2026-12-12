import socket

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.service_lifecycle import service_listener


def test_second_service_cannot_initialize_shared_jobs(tmp_path):
    settings = Settings(tmp_path, 0, 'test')
    with service_listener(settings) as first:
        assert first is not None
        with service_listener(settings) as second:
            assert second is None
    with service_listener(settings) as restarted:
        assert restarted is not None


def test_old_service_port_prevents_new_state_initialization(tmp_path):
    with socket.socket() as old:
        old.bind(('127.0.0.1', 0))
        old.listen()
        with service_listener(Settings(tmp_path, old.getsockname()[1], 'test')) as second:
            assert second is None
    assert not (tmp_path / 'state.sqlite3').exists()
