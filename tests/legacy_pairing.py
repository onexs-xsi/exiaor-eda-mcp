"""Short-lived local pairing, opened only through the authenticated controller."""
import math
import secrets
import time
from urllib.parse import urlsplit

def pairing(settings):
    return {'url': settings.url + '/extension', 'token': settings.token, 'protocol': 1}


class PairingWindow:
    def __init__(self, settings, clock=time.monotonic):
        self.settings = settings
        self.clock = clock
        self.code = None
        self.expires = 0
        self.attempts = 0

    def open(self, ttl_seconds=120):
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, (int, float)) or not 30 <= ttl_seconds <= 300:
            raise ValueError('配对有效期应为 30–300 秒')
        self.code = f'{secrets.randbelow(1000000):06d}'
        self.expires = self.clock() + ttl_seconds
        self.attempts = 0
        return self.status()

    def close(self):
        self.code = None
        self.expires = 0
        return self.status()

    def status(self):
        remaining = max(0, math.ceil(self.expires - self.clock()))
        enabled = bool(self.code and remaining and self.attempts < 5)
        return {'enabled': enabled, 'code': self.code if enabled else None,
                'expires_in': remaining if enabled else 0, 'port': self.settings.port}

    def discover(self):
        return {'type': 'discovery', 'service': 'exiaor-eda-mcp', 'protocol': 1,
                'pairing_open': self.status()['enabled'], 'code_required': True, 'port': self.settings.port}

    def exchange(self, code):
        if not self.status()['enabled']:
            raise ValueError('请先在 EXIAOR 桌面程序中开启配对')
        self.attempts += 1
        if not isinstance(code, str) or len(code) != 6 or not secrets.compare_digest(code, self.code):
            if self.attempts >= 5:
                self.close()
            raise ValueError('配对码不正确或已失效，请在桌面程序中查看或重新生成')
        result = {'type': 'paired', 'configuration': pairing(self.settings)}
        self.close()  # Each code can pair exactly once.
        return result


def allowed_pairing_origin(origin):
    # Native EDA sockets omit Origin. Web EDA editions use these exact origins.
    if origin is None:
        return True
    try:
        parsed = urlsplit(origin)
        return parsed.scheme == 'https' and parsed.netloc in {
            'pro.lceda.cn', 'pro.easyeda.com', 'pro.lceda.com'} and parsed.path in ('', '/')
    except ValueError:
        return False
