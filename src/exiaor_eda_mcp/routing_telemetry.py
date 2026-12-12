"""Per-invocation measurements for the local routing worker."""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

_current = ContextVar('route_performance',default=None)


@contextmanager
def observe_round():
    counters=dict(engines=Counter(),repour_s=0.)
    token=_current.set(counters)
    try:
        yield counters
    finally:
        _current.reset(token)


def backend(name):
    if (counters:=_current.get()) is not None:
        counters['engines'][name]+=1


@contextmanager
def repouring():
    counters=_current.get()
    started=monotonic()
    try:
        yield
    finally:
        if counters is not None: counters['repour_s']+=monotonic()-started
