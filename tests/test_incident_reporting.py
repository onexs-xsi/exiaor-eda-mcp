"""Offline contract tests for optional incident reporting. No real profile, device or network."""
import base64
from contextlib import closing
from io import BytesIO
import json
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from exiaor_eda_mcp import incident_content, incident_reporting as reports, updates, usage_identity, usage_reporting


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(usage_identity, '_seed', lambda directory: '1' * 32)
    monkeypatch.setattr(reports.http.client, 'HTTPSConnection', lambda *a, **kw: pytest.fail('network access'))
    monkeypatch.delenv('EXIAOR_TELEMETRY', raising=False)
    # Tests drive single deliveries under a controlled clock unless exercising the actual worker.
    retry = reports.retry
    monkeypatch.setattr(reports, 'retry', lambda directory: None)
    usage_reporting.consent(tmp_path, True)
    grant = usage_reporting.identity(tmp_path)
    sent = []

    def send(body):
        sent.append(json.loads(body))
        return 204

    monkeypatch.setattr(reports, '_send', send)
    yield SimpleNamespace(path=tmp_path, grant=grant, sent=sent, retry=retry,
                          deliver=lambda: reports._deliver(tmp_path, grant))
    reports.revoke(tmp_path)
    usage_identity.identifiers.cache_clear()


def test_manual_review_is_bound_to_original_fields_and_grant(profile):
    path = profile.path
    assert not reports.status(path)['auto']
    reports.capture(path, 'desktop', 'startup', RuntimeError('not opted in'))
    assert not (path / reports._DB).exists()
    payload = reports.preview(path, 'plugin', 'connection', steps=['open', 'read', 'export'], connected=True)
    assert payload['device'] == usage_identity.identifiers(path)[0]
    assert set(payload) == set(('schema report_id day source component area kind code operation impact frequency '
                                 'steps version runtime shell platform arch python connected duration frames '
                                 'device exception').split())
    assert reports.status(path)['pending'] == 0
    for edit in ({'extra': 'no'}, {'source': 'auto'}, {'steps': ['read']}, {'device': '0' * 64}, {'area': 'board'}):
        with pytest.raises(ValueError):
            reports.submit(path, {**payload, **edit})
    report_id = reports.submit(path, payload)
    with pytest.raises(ValueError):
        reports.submit(path, payload)
    assert report_id == payload['report_id']
    assert reports.status(path) == dict(auto=False, pending=1, last_id=report_id, last_state='pending')
    profile.deliver()
    assert profile.sent == [payload]
    assert reports.status(path) == dict(auto=False, pending=0, last_id=report_id, last_state='sent')
    pending = reports.preview(path, 'desktop', 'tasks')
    usage_reporting.consent(path, False)
    with pytest.raises(ValueError):
        reports.preview(path, 'desktop', 'tasks')
    usage_reporting.consent(path, True)
    with pytest.raises(ValueError):
        reports.submit(path, pending)
    assert reports.status(path)['last_state'] == 'idle'


@pytest.mark.parametrize('invalid', [
    {'area': 'C:/secret'}, {'component': 'my-custom-tool'}, {'steps': ['read'] * 9},
    {'steps': ['private_name']}, {'steps': 'read'}, {'kind': 'message'}, {'impact': 'major'},
    {'frequency': 0}, {'runtime': '123-foo'}, {'shell': '1.0'}, {'connected': 1}, {'code': ['busy']},
])
def test_structured_preview_rejects_unknown_fields(profile, invalid):
    args = {'area': 'other', 'component': 'backend', **invalid}
    with pytest.raises(ValueError):
        reports.preview(profile.path, **args)
    assert not (profile.path / reports._DB).exists()


def _jpeg(size=(640, 480), **options):
    buffer = BytesIO()
    Image.new('RGB', size, 'teal').save(buffer, 'JPEG', **options)
    return base64.b64encode(buffer.getvalue()).decode('ascii')


@pytest.mark.parametrize('content', [None, []])
def test_no_manual_content_keeps_original_wire_contract(profile, content):
    payload = reports.preview(profile.path, 'desktop', 'other', content=content)
    assert payload['schema'] == 1 and 'content' not in payload
    assert not reports.incident_payload.valid(profile.path, dict(payload, content=[]))
    assert not reports.incident_payload.valid(profile.path, dict(payload, schema=2, content=[]))


def test_formatted_content_is_bound_to_review_and_erased_after_delivery(profile):
    path = profile.path
    image = _jpeg()
    runs = [{'text': '操作步骤\n\t', 'style': 15}, {'image': image}, {'text': '有误 😃', 'style': 0}]
    payload = reports.preview(path, 'desktop', 'overview', content=runs)
    assert payload['schema'] == 2 and payload['content'] == runs
    assert len(reports._encode(payload)) > 4096 and not (path / reports._DB).exists()
    runs[0]['style'] = 1
    assert payload['content'][0]['style'] == 15
    for changed in (runs, runs[::-1], [{'image': _jpeg((1, 1))}], [{'text': '另一次报告', 'style': 0}]):
        with pytest.raises(ValueError):
            reports.submit(path, dict(payload, content=changed))
    assert reports.submit(path, payload) == payload['report_id']
    with pytest.raises(ValueError):
        reports.submit(path, payload)
    reports.set_auto(path, False)
    profile.deliver()
    assert profile.sent == [payload]
    with closing(sqlite3.connect(path / reports._DB)) as db:
        assert db.execute('SELECT state, body, signature FROM reports').fetchone() == ('sent', None, None)
    assert image.encode('ascii') not in (path / reports._DB).read_bytes()


@pytest.mark.parametrize('sensitive', [
    'token=synthetic-private', 'Authorization: Bearer example', '"password": "demo long password"',
    'api_key=synthetic', '密码：示例', 'ghp_syntheticExample', 'Bearer demo.token',
    '-----BEGIN PRIVATE KEY-----\nSYNTHETIC\n-----END PRIVATE KEY-----', 'demo@example.test',
    '+86 138-0000-0000', '(212) 555-0100', 'https://demo:pwd@example.test/private',
    r'C:\Users\Test User\demo.esch', r'\\host\share\demo', '/home/user/secret',
])
def test_masking_crosses_all_format_boundaries_before_preview(profile, sensitive):
    runs = [{'text': char, 'style': i % 16} for i, char in enumerate(sensitive)]
    payload = reports.preview(profile.path, 'desktop', 'tasks', content=runs)
    masked = payload['content']
    assert payload['schema'] == 2 and [r['style'] for r in masked] == [r['style'] for r in runs]
    assert set(''.join(r['text'] for r in masked)) <= {'█', '\n'}
    assert reports.incident_payload.valid(profile.path, payload)
    assert not reports.incident_payload.valid(profile.path, dict(payload, content=runs))


def test_masking_also_crosses_images_and_only_masked_text_is_queued(profile):
    path = profile.path
    runs = [{'text': '错误\nto', 'style': 1}, {'image': _jpeg()}, {'text': 'ken=synthetic-secret\n结束', 'style': 0}]
    payload = reports.preview(path, 'desktop', 'tasks', content=runs)
    assert payload['content'][0]['text'].startswith('错误\n')
    assert payload['content'][-1]['text'].endswith('\n结束')
    reports.submit(path, payload)
    assert b'synthetic-secret' not in (path / reports._DB).read_bytes()
    profile.deliver()
    assert profile.sent == [payload] and 'synthetic-secret' not in json.dumps(profile.sent)


@pytest.mark.parametrize('invalid', [
    '', {}, (), False, [None], [{'text': 'hi'}], [{'text': '', 'style': 0}],
    [{'text': 123, 'style': 0}], [{'text': '\0', 'style': 0}], [{'text': '\r', 'style': 0}],
    [{'text': '\x7f', 'style': 0}], [{'text': '\ud800', 'style': 0}],
    [{'text': 'a', 'style': True}], [{'text': 'a', 'style': 1.0}],
    [{'text': 'a', 'style': 16}], [{'text': 'a', 'style': -1}], [{'html': '<b>unsafe</b>'}],
    [{'text': 'a', 'style': 0, 'path': 'private'}], [{'text': 'a', 'style': 0, 'image': 'xxx'}],
    [{'image': ''}], [{'image': 23}], [{'image': 'data:image/jpeg;base64,AA=='}], [{'image': 'YWJj'}],
])
def test_unknown_or_invalid_manual_runs_never_reach_the_queue(profile, invalid):
    with pytest.raises(ValueError):
        reports.preview(profile.path, 'desktop', 'overview', content=invalid)
    assert not (profile.path / reports._DB).exists()


def test_content_limits_are_aggregate_and_count_unicode_codepoints(profile, monkeypatch):
    preview = lambda runs: reports.preview(profile.path, 'desktop', 'overview', content=runs)
    runs = [{'text': '图', 'style': i % 16} for i in range(255)]
    text = runs + [{'text': '😃' * (4000 - len(runs)), 'style': 15}]
    assert preview(text)['content'] == text
    with pytest.raises(ValueError, match='256'):
        preview(runs + runs)
    text[-1]['text'] += 'a'
    with pytest.raises(ValueError, match='4000'):
        preview(text)
    image = {'image': _jpeg((1920, 1))}
    assert preview([image] * 3)['content'] == [image] * 3
    with pytest.raises(ValueError, match='3 张'):
        preview([image] * 4)
    with pytest.raises(ValueError, match='1920'):
        preview([{'image': _jpeg((1, 1921))}])
    with pytest.raises(ValueError, match='768'):
        preview([{'image': 'A' * 1048577}])
    monkeypatch.setattr(incident_content, 'MAX_TOTAL_IMAGE_BYTES', 2 * len(base64.b64decode(image['image'])))
    assert preview([image] * 2)['content'] == [image] * 2
    with pytest.raises(ValueError, match='1.5 MiB'):
        preview([image] * 3)


def test_manual_images_reject_noncanonical_or_unreviewable_bytes(profile):
    encoded = _jpeg()
    raw = base64.b64decode(encoded)
    invalid = [encoded + '\n', encoded + '=', _jpeg(comment=b'private'), _jpeg(exif=b'Exif\0\0private'),
               _jpeg(progressive=True)]
    invalid.extend(base64.b64encode(data).decode('ascii') for data in (
        raw[:-2], raw + b'private\xff\xd9', raw[:-2] + b'\xff\xfe\x00\x08secret\xff\xd9',
        raw[:20] + b'\xff\xda\x00\x02data\xff\xd9',
    ))
    for value in invalid:
        with pytest.raises(ValueError):
            reports.preview(profile.path, 'desktop', 'tasks', content=[{'image': value}])


def test_per_report_and_total_encoded_byte_limits(profile, monkeypatch):
    path = profile.path
    first, second = [reports.preview(path, 'desktop', 'tasks', content=[{'image': _jpeg()}]) for _ in range(2)]
    length = len(reports._encode(first))
    assert reports._MAX_CONTENT_BYTES == 2359296
    monkeypatch.setattr(reports, '_MAX_CONTENT_BYTES', length - 1)
    with pytest.raises(ValueError, match='报告过大'):
        reports.submit(path, first)
    monkeypatch.setattr(reports, '_MAX_CONTENT_BYTES', length)
    monkeypatch.setattr(reports, '_MAX_PENDING_BYTES', length)
    reports.submit(path, first)
    with pytest.raises(ValueError, match='已满'):
        reports.submit(path, second)
    profile.deliver()
    reports.submit(path, second)
    usage_reporting.consent(path, False)
    with closing(sqlite3.connect(path / reports._DB)) as db:
        assert not db.execute('SELECT 1 FROM reports').fetchone()
    assert profile.sent == [first]


@pytest.mark.parametrize('change', [
    {'source': 'auto', 'kind': 'failure'}, {'content': [{'text': 'token=secret', 'style': 0}]},
    {'content': [{'image': 'YWJj'}]}, {'content': []}, {'extra': 'sensitive'}, {'schema': 1},
])
def test_even_signed_tampering_cannot_bypass_content_or_automatic_report_rules(profile, change):
    path = profile.path
    reports.set_auto(path, True)
    payload = reports.preview(path, 'desktop', 'overview', content=[{'text': '连不上', 'style': 3}])
    reports.submit(path, payload)
    edited = {**payload, **change}
    body = reports._encode(edited)
    with closing(sqlite3.connect(path / reports._DB)) as db, db:
        db.execute('UPDATE reports SET body=?,source=?,signature=?',
                   (body, edited['source'], reports._signature(profile.grant, body)))
    profile.deliver()
    assert not profile.sent and reports.status(path)['last_state'] == 'rejected'


def test_auto_only_uses_fixed_categories_and_product_traceback(profile):
    path = profile.path
    reports.set_auto(path, True)
    secret = r'D:\private\customer.pcb?token=do-not-send'
    try:
        updates.version(secret)
    except ValueError as error:
        for duration in (5010, 1000):
            reports.capture(path, 'backend', secret, error, code=secret, runtime=secret, shell='1.0.1',
                            operation=secret, duration_ms=duration, connected=secret)
    assert reports.status(path)['pending'] == 1
    profile.deliver()
    event, = profile.sent
    assert event['exception'] == 'ValueError' and event['code'] == 'invalid'
    assert event['duration'] == '5to30s' and event['connected'] is None
    assert event['area'] == 'other' and event['operation'] == 'unknown'
    assert event['runtime'] == '' and event['shell'] == '1.0.1'
    assert len(event['frames']) == 1 and event['frames'][0].startswith('updates:')
    assert 'customer' not in json.dumps(event) and 'do-not-send' not in json.dumps(event)
    assert profile.grant not in json.dumps(event)
    reports.capture(path, 'updater', 'update', TimeoutError(secret), duration_ms=30001)
    profile.deliver()
    assert profile.sent[-1]['kind'] == 'timeout'
    assert profile.sent[-1]['duration'] == 'gt30s'


def test_auto_off_preserves_manual_but_full_revocation_forgets_all(profile):
    path = profile.path
    reports.set_auto(path, True)
    reports.capture(path, 'desktop', 'settings')
    payload = reports.preview(path, 'plugin', 'other')
    reports.submit(path, payload)
    assert reports.status(path)['pending'] == 2
    reports.set_auto(path, False)
    assert reports.status(path)['pending'] == 1
    profile.deliver()
    assert profile.sent == [payload]
    reports.set_auto(path, True)
    reports.capture(path, 'mcp', 'other')
    reports.clear(path)
    assert reports.status(path)['pending'] == 0 and reports.status(path)['auto']
    reports.revoke(path)
    assert reports.status(path) == dict(auto=False, last_id='', last_state='idle', pending=0)


def test_qa_environment_never_sends_or_collects_automatically(profile, monkeypatch):
    path = profile.path
    monkeypatch.setenv('EXIAOR_TELEMETRY', '0')
    reports.set_auto(path, True)
    reports.capture(path, 'desktop', 'tasks')
    reports.submit(path, reports.preview(path, 'desktop', 'tasks'))
    profile.retry(path)
    assert profile.deliver() is None
    assert path not in reports._WORKERS and not profile.sent
    assert reports.status(path)['last_state'] == 'disabled'
    assert reports.status(path)['pending'] == 1


def test_backoff_retry_reuses_report_id_and_permanent_error_stops(profile, monkeypatch):
    path = profile.path
    clock = [time.time()]
    monkeypatch.setattr(reports, 'time', SimpleNamespace(time=lambda: clock[0]))
    responses = iter([TimeoutError(), 429, 204, 422])

    def offline(body):
        profile.sent.append(json.loads(body))
        result = next(responses)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(reports, '_send', offline)
    payload = reports.preview(path, 'updater', 'update')
    reports.submit(path, payload)
    profile.deliver()
    assert profile.deliver() == 60
    clock[0] += 60
    profile.deliver()
    assert profile.deliver() == 60
    clock[0] += 61
    assert profile.deliver() == 59
    clock[0] += 59
    profile.deliver()
    assert profile.sent == [payload, payload, payload]
    assert reports.status(path)['last_state'] == 'sent'
    reports.submit(path, reports.preview(path, 'desktop', 'tasks'))
    profile.deliver()
    assert reports.status(path)['last_state'] == 'rejected'
    assert profile.deliver() is None


def test_bounded_queue_and_seven_day_expiration(profile, monkeypatch):
    path = profile.path
    monkeypatch.setattr(reports, '_MAX_PENDING', 3)
    monkeypatch.setattr(reports, '_MAX_AUTO', 2)
    reports.set_auto(path, True)
    for area in ('documents', 'tasks', 'board'):
        reports.capture(path, 'desktop', area)
    assert reports.status(path)['pending'] == 2
    reports.submit(path, reports.preview(path, 'desktop', 'other'))
    with pytest.raises(ValueError):
        reports.submit(path, reports.preview(path, 'plugin', 'pcb'))
    monkeypatch.setattr(reports, 'time', SimpleNamespace(time=lambda: time.time() + 7 * 86400))
    assert profile.deliver() is None
    assert reports.status(path)['pending'] == 0 and not profile.sent


@pytest.mark.parametrize('signed', [False, True])
def test_tampered_queue_is_never_sent(profile, signed):
    path = profile.path
    payload = reports.preview(path, 'desktop', 'overview')
    reports.submit(path, payload)
    malicious = reports._encode({**payload, 'message': 'unapproved content'})
    signature = reports._signature(profile.grant, malicious) if signed else b'invalid'
    with closing(sqlite3.connect(path / reports._DB)) as db, db:
        db.execute('UPDATE reports SET body=?,signature=?', (malicious, signature))
    profile.deliver()
    assert not profile.sent and reports.status(path)['last_state'] == 'rejected'


def test_revocation_between_claim_and_network_blocks_delivery(profile, monkeypatch):
    path = profile.path
    reports.set_auto(path, True)
    reports.capture(path, 'mcp', 'automation', PermissionError())
    validate = reports._valid

    def revoke(*args):
        valid = validate(*args)
        reports.set_auto(path, False)
        return valid

    monkeypatch.setattr(reports, '_valid', revoke)
    profile.deliver()
    assert not profile.sent and reports.status(path)['pending'] == 0


def test_async_worker_does_not_hold_queue_open_or_lose_wakeup(profile, monkeypatch):
    path = profile.path
    started, release = threading.Event(), threading.Event()

    def blocking(body):
        profile.sent.append(json.loads(body))
        started.set()
        release.wait(3)
        return 204

    monkeypatch.setattr(reports, '_send', blocking)
    monkeypatch.setattr(reports, 'retry', profile.retry)
    first = reports.preview(path, 'mcp', 'connection')
    second = reports.preview(path, 'updater', 'update')
    try:
        reports.submit(path, first)
        assert started.wait(3)
        assert profile.deliver() > 0  # Another sender cannot claim the leased report.
        reports.submit(path, second)
        assert reports.status(path)['pending'] == 2
    finally:
        release.set()
    deadline = time.monotonic() + 4
    while path in reports._WORKERS and time.monotonic() < deadline:
        time.sleep(.01)
    assert path not in reports._WORKERS
    assert [e['report_id'] for e in profile.sent] == [first['report_id'], second['report_id']]
    assert reports.status(path)['pending'] == 0


@pytest.mark.parametrize('body, expected_timeout', [(b'{}', 5), (b'0' * 4097, 15)])
def test_transport_only_posts_to_fixed_origin(monkeypatch, body, expected_timeout):
    monkeypatch.delenv('EXIAOR_TELEMETRY', raising=False)
    posted = []

    class Connection:
        def __init__(self, hostname, timeout):
            assert hostname == 'onexs.xyz' and timeout == expected_timeout

        def request(self, method, path, body, headers):
            assert method == 'POST' and path == '/api/v1/eda-telemetry/reports'
            assert set(headers) == {'Content-Type', 'User-Agent'}
            posted.append(body)

        def getresponse(self):
            return SimpleNamespace(status=204)

        def close(self):
            posted.append('closed')

    monkeypatch.setattr(reports.http.client, 'HTTPSConnection', Connection)
    assert reports._send(body) == 204
    assert posted == [body, 'closed']


def test_usage_revocation_purges_pending_and_reauthorization_is_opted_out(profile):
    path = profile.path
    reports.set_auto(path, True)
    reports.capture(path, 'desktop', 'startup', OSError('secret'))
    reports.submit(path, reports.preview(path, 'desktop', 'other'))
    usage_reporting.consent(path, False)
    with closing(sqlite3.connect(path / reports._DB)) as db:
        assert not db.execute('SELECT 1 FROM permission').fetchone()
        assert not db.execute('SELECT 1 FROM reports').fetchone()
    usage_reporting.consent(path, True)
    reports.capture(path, 'desktop', 'startup')
    assert not reports.status(path)['auto'] and not reports.status(path)['pending']


def test_capture_fails_closed_on_corrupt_storage(profile):
    path = profile.path
    (path / reports._DB).write_bytes(b'corrupted')
    reports.capture(path, 'desktop', 'startup', RuntimeError())
    assert reports.status(path)['last_state'] == 'disabled'
    with pytest.raises(ValueError):
        reports.submit(path, reports.preview(path, 'desktop', 'other'))
    assert not profile.sent


def test_altered_auto_preference_does_not_enable_reporting(profile):
    path = profile.path
    reports.set_auto(path, False)
    with closing(sqlite3.connect(path / reports._DB)) as db, db:
        db.execute('UPDATE permission SET auto=1')
    reports.capture(path, 'desktop', 'startup')
    assert not reports.status(path)['auto']
    assert not reports.status(path)['pending']


def test_explicit_retry_bypasses_backoff_but_never_an_existing_lease(profile, monkeypatch):
    path = profile.path
    sent = reports._send
    first = reports.submit(path, reports.preview(path, 'desktop', 'overview'))
    monkeypatch.setattr(reports, '_send', lambda body: 503)
    profile.deliver()
    second = reports.submit(path, reports.preview(path, 'plugin', 'connection'))
    with reports._transaction(path, profile.grant) as db:
        claimed, _ = reports._claim(db, time.time())
        assert claimed['id'] == second
    monkeypatch.setattr(reports, '_send', sent)
    try:
        profile.retry(path, force=True)
        deadline = time.monotonic() + 3
        while reports.status(path, report_id=first)['last_state'] != 'sent' and time.monotonic() < deadline:
            time.sleep(.01)
        assert [row['report_id'] for row in profile.sent] == [first]
        assert reports.status(path, report_id=first)['last_state'] == 'sent'
        assert reports.status(path, report_id=second)['last_state'] == 'pending'
        assert reports.status(path, report_id='missing')['last_id'] == ''
        assert reports.status(path)['pending'] == 1
    finally:
        reports.clear(path)
        profile.retry(path)
        deadline = time.monotonic() + 3
        while path in reports._WORKERS and time.monotonic() < deadline:
            time.sleep(.01)
