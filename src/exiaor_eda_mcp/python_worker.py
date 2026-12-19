"""Standalone stdlib-only worker for the bundled interpreter; not a sandbox."""
import json
import math
import socket
import sys
import time
import traceback

MAX_MESSAGE = 16 * 1024 * 1024


class ExiaorSDK:
    def __init__(self, stream):
        self.stream = stream
        self.sequence = 0

    def _request(self, method, **values):
        self.sequence += 1
        data = json.dumps({'id': self.sequence, 'method': method, **values}, ensure_ascii=False, allow_nan=False).encode('utf-8')
        if len(data) > MAX_MESSAGE:
            raise ValueError('SDK message exceeds 16 MiB')
        self.stream.write(data + b'\n')
        self.stream.flush()
        raw = self.stream.readline(MAX_MESSAGE + 1)
        if not raw.endswith(b'\n') or len(raw) > MAX_MESSAGE:
            raise RuntimeError('EXIAOR broker disconnected or returned an oversized message')
        reply = json.loads(raw)
        if reply.get('id') != self.sequence:
            raise RuntimeError('Mismatched EXIAOR SDK response')
        if not reply.get('ok'):
            raise RuntimeError(reply.get('error', 'EXIAOR tool failed'))
        return reply.get('result')

    def call(self, tool_name, arguments=None, /, **keyword_arguments):
        """Call one declared MCP tool using a parameter dict or keyword arguments."""
        if arguments is None:
            payload = keyword_arguments
        elif isinstance(arguments, dict):
            if keyword_arguments:
                raise TypeError('Pass tool arguments either as one dict or as keyword arguments, not both')
            payload = dict(arguments)
        else:
            raise TypeError('Tool arguments must be a dict or keyword arguments')
        return self._request('call', tool=tool_name, arguments=payload)

    def schema(self, tool_name):
        return self._request('schema', tool=tool_name)

    def wait_job(self, job_id, poll_seconds=0.25, timeout_seconds=None):
        """Wait without replaying a submitted job; status must be in allowed_tools."""
        if type(poll_seconds) not in (int, float) or not math.isfinite(poll_seconds) or not 0.1 <= poll_seconds <= 5:
            raise ValueError('poll_seconds must be 0.1..5')
        deadline = None
        if timeout_seconds is not None:
            if type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
                raise ValueError('timeout_seconds must be a positive number')
            deadline = time.monotonic() + timeout_seconds
        while True:
            value = self.call('engineering_job_status', job_id=job_id)
            if value.get('state') not in {'queued', 'running', 'cancelling'}:
                return value
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f'Timed out waiting for job {job_id} after {timeout_seconds}s')
                time.sleep(min(poll_seconds, remaining))
                if time.monotonic() >= deadline:
                    raise TimeoutError(f'Timed out waiting for job {job_id} after {timeout_seconds}s')
            else:
                time.sleep(poll_seconds)


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace', newline='\n', write_through=True)
    sys.stderr.reconfigure(encoding='utf-8', errors='replace', newline='\n', write_through=True)
    bootstrap = json.loads(sys.stdin.buffer.readline(MAX_MESSAGE + 1))
    with socket.create_connection(('127.0.0.1', bootstrap['port']), timeout=10) as connection:
        connection.settimeout(None)
        with connection.makefile('rwb') as stream:
            stream.write(json.dumps({'token': bootstrap['token']}).encode() + b'\n')
            stream.flush()
            if json.loads(stream.readline(MAX_MESSAGE + 1)).get('ok') is not True:
                raise RuntimeError('EXIAOR broker authentication failed')
            sdk = ExiaorSDK(stream)
            namespace = {'__name__': '__main__', '__file__': '<exiaor-eda-mcp-python>', 'exiaor_eda_mcp': sdk,
                         'inputs': bootstrap['inputs'], 'artifacts': bootstrap['artifacts'], 'result': None}
            try:
                exec(compile(bootstrap['code'], '<exiaor-eda-mcp-python>', 'exec'), namespace)
                result = namespace.get('result')
                try:
                    raw = json.dumps(result, ensure_ascii=False, allow_nan=False).encode('utf-8')
                except (ValueError, TypeError) as error:
                    raise ValueError('result must be finite JSON data') from error
                if len(raw) > 8 * 1024 * 1024:
                    raise ValueError('JSON result exceeds 8 MiB')
                sdk._request('finish', result=result)
            except BaseException:
                sdk._request('finish', error=traceback.format_exc()[-16000:])


if __name__ == '__main__':
    main()
