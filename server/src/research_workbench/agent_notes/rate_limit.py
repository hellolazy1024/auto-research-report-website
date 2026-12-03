"""Bounded, private, process-local abuse budgets for Notes authentication."""

import hashlib
import hmac
import math
import os
import re
import secrets
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, fields
from time import time


def _positive_int(value):
    if type(value) is not int or value <= 0:
        raise ValueError("notes limits must be positive integers")
    return value


@dataclass(frozen=True)
class NotesSecurityLimits:
    webhook_rate_limit_per_minute: int = 120
    pat_rate_limit_per_minute: int = 120
    pat_invalid_rate_limit_per_minute: int = 30
    max_nonces: int = 50_000
    max_nonces_per_integration: int = 20_000
    max_rate_buckets: int = 10_000

    def __post_init__(self):
        for field in fields(self):
            _positive_int(getattr(self, field.name))

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "NotesSecurityLimits":
        env = os.environ if environ is None else environ
        values = {}
        for field in fields(cls):
            raw = env.get("WORKBENCH_NOTES_" + field.name.upper())
            if raw is not None:
                if not isinstance(raw, str) or re.fullmatch(r"[0-9]{1,16}", raw) is None:
                    raise ValueError("invalid notes security limit")
                values[field.name] = _positive_int(int(raw))
        return cls(**values)


class BoundedRateLimiter:
    def __init__(
        self,
        *,
        limit_per_window: int,
        window_seconds: float = 60.0,
        max_buckets: int = 10_000,
        clock=time,
    ):
        self.limit_per_window = _positive_int(limit_per_window)
        self.max_buckets = _positive_int(max_buckets)
        if (
            isinstance(window_seconds, bool)
            or not math.isfinite(window_seconds)
            or window_seconds <= 0
        ):
            raise ValueError("invalid rate window")
        self.window_seconds = float(window_seconds)
        self.clock = clock if callable(clock) else clock.time
        self._key = secrets.token_bytes(32)
        self._buckets = OrderedDict()
        self._lock = threading.Lock()
        self._last_now = -math.inf

    def _digest(self, key):
        return hmac.digest(self._key, key.encode("utf-8"), hashlib.sha256)

    def _now(self):
        now = float(self.clock())
        if not math.isfinite(now):
            raise ValueError("invalid rate clock")
        now = self._last_now = max(now, self._last_now)
        while self._buckets and next(iter(self._buckets.values()))[0] <= now:
            self._buckets.popitem(last=False)
        return now

    def _check(self, key, now):
        bucket = self._buckets.get(key)
        if bucket is None:
            if len(self._buckets) >= self.max_buckets:
                return False, math.ceil(self.window_seconds)
        elif bucket[1] >= self.limit_per_window:
            return False, max(1, math.ceil(bucket[0] - now))
        return True, 0

    def check_only(self, bucket_key: str) -> tuple[bool, int]:
        key = self._digest(bucket_key)
        with self._lock:
            return self._check(key, self._now())

    def check_and_consume(self, bucket_key: str) -> tuple[bool, int]:
        return self.check_many_and_consume((bucket_key,))

    def check_many_and_consume(self, bucket_keys) -> tuple[bool, int]:
        """Reserve related budgets atomically, without charging rejected requests."""
        keys = tuple(dict.fromkeys(self._digest(key) for key in bucket_keys))
        with self._lock:
            now = self._now()
            for key in keys:
                allowed, retry = self._check(key, now)
                if not allowed:
                    return allowed, retry
            if (
                len(self._buckets) + sum(key not in self._buckets for key in keys)
                > self.max_buckets
            ):
                return False, math.ceil(self.window_seconds)
            for key in keys:
                expires, count = self._buckets.get(key, (now + self.window_seconds, 0))
                self._buckets[key] = (expires, count + 1)
            return True, 0
