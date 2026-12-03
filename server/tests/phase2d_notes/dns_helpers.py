"""Importable resolvers for testing isolated processes without external DNS."""

import os
import signal
import threading
import time
from pathlib import Path


def blocked(host, port, *, marker, ignore_term=False, wait=False, **kwargs):
    if ignore_term:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path(marker).write_text(str(os.getpid()))
    if wait:
        threading.Event().wait()
    else:
        time.sleep(3600)
    raise AssertionError("a blocked resolver must be terminated")


def public(host, port, **kwargs):
    return [(2, 1, 6, "", ("8.8.8.8", port))]


def failed(host, port, **kwargs):
    raise OSError("private DNS failure details")


def large(host, port, **kwargs):
    # Exercise pipe draining above capacity before waiting for process exit.
    return public(host, port) * 3000


def blocked_once(host, port, *, marker, **kwargs):
    if Path(marker).exists():
        return public(host, port, **kwargs)
    return blocked(host, port, marker=marker, **kwargs)
