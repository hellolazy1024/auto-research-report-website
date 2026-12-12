"""Bounded, disposable PDF page extraction; no persistent derivative cache."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from .errors import fail

PAGE_TIMEOUT = 12
MAX_PAGE_BYTES = 16 * 1024 * 1024
_PAGE_SLOTS = threading.BoundedSemaphore(2)


class PageOutput:
    """Hold a slot until the response discards its anonymous PDF, even for slow clients."""

    def __init__(self, descriptor):
        self.descriptor = descriptor
        self._lock = threading.Lock()

    def close(self):
        with self._lock:
            descriptor, self.descriptor = self.descriptor, None
        if descriptor is not None:
            try:
                os.close(descriptor)
            finally:
                _PAGE_SLOTS.release()

    def __del__(self):
        self.close()


def page_unavailable(reason):
    return fail("page_unavailable", reason=reason)


def extract_page(descriptor, page, *, probe=False):
    """Return an owned anonymous output (or None for a legacy page-count probe).

    Only the child imports a PDF library. The read-only original FD is inherited;
    output is an anonymous, size-limited FD, discarded after each response.
    Slots are acquired without queuing so prefetch cannot create an unbounded
    backlog. Callers close the returned PageOutput after streaming or failure.
    """
    if not _PAGE_SLOTS.acquire(blocking=False):
        raise page_unavailable("busy")
    output = None
    process = None
    slot_held = True
    try:
        if not probe:
            if hasattr(os, "memfd_create"):
                output = os.memfd_create("local-file-page", os.MFD_CLOEXEC)
            else:
                # Some supported Python builds omit memfd_create. TemporaryFile
                # is already anonymous/unlinked and private before it is shared.
                with tempfile.TemporaryFile(prefix="local-file-page-") as temporary:
                    output = os.dup(temporary.fileno())
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).with_name("page_process.py")),
                str(descriptor),
                str(page),
                str(output) if output is not None else "probe",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            pass_fds=(descriptor,) if probe else (descriptor, output),
            start_new_session=True,
            env={
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "LANG": "C.UTF-8",
                "PYTHONNOUSERSITE": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
        try:
            raw, _ = process.communicate(timeout=PAGE_TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise page_unavailable("timeout") from None
        if process.returncode or len(raw) > 1024:
            raise page_unavailable("resource_limit")
        try:
            result = json.loads(raw)
        except (ValueError, TypeError):
            raise page_unavailable("extraction_failed") from None
        if result.get("status") == "not_found":
            raise fail("not_found")
        if result.get("status") != "ok":
            reason = result.get("reason")
            if reason not in {"unsupported_structure", "resource_limit", "extraction_failed"}:
                reason = "extraction_failed"
            raise page_unavailable(reason)
        if probe:
            return None
        if not 0 < os.fstat(output).st_size <= MAX_PAGE_BYTES:
            raise page_unavailable("resource_limit")
        result = PageOutput(output)
        output = None
        slot_held = False
        return result
    except OSError:
        raise page_unavailable("extraction_failed") from None
    finally:
        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
        if output is not None:
            os.close(output)
        if slot_held:
            _PAGE_SLOTS.release()
