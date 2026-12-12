import pytest

from exiaor_eda_mcp.config import Settings
from exiaor_eda_mcp.pairing_service import PairingWindow, allowed_pairing_origin


def test_pairing_requires_window_and_one_time_code(tmp_path):
    now = [100.0]
    window = PairingWindow(Settings(tmp_path, 18767, 'private-token'), clock=lambda: now[0])
    assert not window.discover()['pairing_open']
    assert 'code' not in window.discover() and 'token' not in repr(window.discover())
    with pytest.raises(ValueError):
        window.exchange('123456')
    opened = window.open()
    assert len(opened['code']) == 6 and opened['expires_in'] == 120
    paired = window.exchange(opened['code'])
    assert paired['configuration']['token'] == 'private-token'
    assert not window.status()['enabled']
    with pytest.raises(ValueError):
        window.exchange(opened['code'])
    opened = window.open(30)
    now[0] += 31
    with pytest.raises(ValueError):
        window.exchange(opened['code'])


def test_pairing_failed_attempts_and_origins(tmp_path):
    window = PairingWindow(Settings(tmp_path, 18767, 'token'))
    code = window.open()['code']
    wrong = '000000' if code != '000000' else '111111'
    for _ in range(5):
        with pytest.raises(ValueError):
            window.exchange(wrong)
    assert not window.status()['enabled']
    assert allowed_pairing_origin(None)
    assert allowed_pairing_origin('https://pro.lceda.cn')
    assert not allowed_pairing_origin('https://pro.lceda.cn.attacker.example')
    assert not allowed_pairing_origin('http://127.0.0.1:1234')
    assert not allowed_pairing_origin('null')
