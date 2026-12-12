"""Acquire process ownership before touching shared job state."""
from contextlib import contextmanager
import os
import socket


@contextmanager
def service_listener(settings):
    """One initializer per data directory; reserve the port before Service.__init__.

    Simultaneous GUI/MCP startup must not let a losing process mark the winner's
    running jobs interrupted. The socket check also respects older live services
    which don't hold this file lock yet.
    """
    lock = (settings.directory / 'service.lock').open('a+b')
    acquired = False
    listener = None
    try:
        lock.seek(0, os.SEEK_END)
        if lock.tell() == 0:
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError:
            yield None
            return
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.bind(('127.0.0.1', settings.port))
            listener.listen()
            listener.setblocking(False)
        except OSError as error:
            if getattr(error, 'winerror', None) == 10048 or error.errno == 98:
                yield None
                return
            raise
        yield listener
    finally:
        if listener is not None:
            listener.close()
        if acquired:
            lock.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()
