"""Model the bundled adapter at the simulated official CLI boundary."""
import base64
import hashlib
import json


def unpack(frame):
    data = frame['json'].encode('ascii')
    assert hashlib.sha256(data).hexdigest() == frame['sha256']
    return json.loads(data)


def pack(**reply):
    data = json.dumps(reply, ensure_ascii=False).encode('utf-8')
    return dict(base64=base64.b64encode(data).decode('ascii'), sha256=hashlib.sha256(data).hexdigest())
