"""Bounded outbound Notes compensation with durable, owner-local reconciliation."""

import base64
import inspect
import ipaddress
import json
import logging
import math
import pickle
import re
import socket
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from decimal import Decimal
from time import monotonic, time
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpcore
import httpx
from httpcore._backends.sync import SyncStream

from .hmac_auth import IntegrationPrincipal, generate_nonce, normalize_clock, sign_request_headers
from .secret_resolver import valid_identifier
from .service import NotesService
from .validation import (
    MAX_BATCH_BYTES,
    NotesError,
    parse_strict_json_bytes,
    source_app,
    validate_note_event,
)

_ERROR_CODES = frozenset(
    {
        "provider_payload_too_large",
        "provider_redirect_blocked",
        "provider_rate_limited",
        "provider_unavailable",
        "provider_unauthorized",
        "provider_forbidden",
        "provider_bad_request",
        "provider_not_found",
        "provider_http_error",
        "provider_network_error",
        "provider_timeout",
        "provider_invalid_json",
        "provider_invalid_schema",
        "provider_secret_unavailable",
        "provider_ssrf_blocked",
        "reconcile_page_limit_exceeded",
        "reconcile_cursor_expired",
        "storage_unavailable",
        "provider_configuration_mismatch",
        "provider_cursor_expired",
    }
)


def _is_blocked_ip(ip_obj) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_unspecified
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or not ip_obj.is_global
        or (
            isinstance(ip_obj, ipaddress.IPv4Address)
            and ip_obj in ipaddress.ip_network("100.64.0.0/10")
        )
    )


def validate_pull_base_url(
    base_url: str,
    *,
    allow_loopback: bool = False,
    resolve_dns: bool = False,
    dns_resolver=socket.getaddrinfo,
) -> str:
    try:
        if (
            not isinstance(base_url, str)
            or not 1 <= len(base_url) <= 2048
            or re.search(r"[^\x21-\x7e]|[\\?#%]", base_url)
        ):
            raise ValueError
        parsed = urlsplit(base_url)
        host = parsed.hostname
        port = parsed.port
        if (
            not host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or (port is not None and not 1 <= port <= 65535)
            or ".." in parsed.path
            or "//" in parsed.path
        ):
            raise ValueError
        loopback = allow_loopback and host in {"127.0.0.1", "::1", "localhost"}
        if parsed.scheme not in ({"http", "https"} if loopback else {"https"}):
            raise ValueError
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None:
            if _is_blocked_ip(literal) and not loopback:
                raise ValueError
        elif not loopback:
            host = host.lower()
            if (
                host == "localhost"
                or host.endswith((".localhost", ".local", ".internal", "."))
                or "." not in host
                or not re.fullmatch(r"[a-z0-9.-]+", host)
                or all(re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", part) for part in host.split("."))
                or any(
                    not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                    for part in host.split(".")
                )
            ):
                raise ValueError
        if resolve_dns:
            addresses = dns_resolver(
                host, port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM
            )
            if not addresses:
                raise ValueError
            for entry in addresses:
                address = ipaddress.ip_address(entry[4][0])
                if _is_blocked_ip(address) and not (loopback and address.is_loopback):
                    raise ValueError
        return base_url.rstrip("/")
    except _PullFailure:
        raise
    except Exception:
        raise ValueError("invalid notes pull URL") from None


@dataclass(frozen=True, repr=False)
class PullSyncProviderConfig:
    integration_id: str
    base_url: str
    export_path: str = "/notes/export"
    source_app: str | None = None
    key_id: str | None = None
    header_style: Literal["legacy", "modern"] = "legacy"
    page_limit: int = 100
    max_pages_per_tick: int = 10
    max_reconcile_pages: int = 1000
    timeout_seconds: float = 10.0
    max_response_bytes: int = MAX_BATCH_BYTES
    enabled: bool = True

    def __post_init__(self):
        try:
            if not valid_identifier(self.integration_id) or (
                self.key_id is not None and not valid_identifier(self.key_id)
            ):
                raise ValueError
            if (
                not isinstance(self.export_path, str)
                or not self.export_path.startswith("/")
                or len(self.export_path) > 2048
                or ".." in self.export_path
                or "//" in self.export_path
                or re.search(r"[^\x21-\x7e]|[?#%\\]", self.export_path)
            ):
                raise ValueError
            if self.source_app is not None:
                source_app(self.source_app)
            if self.header_style not in {"legacy", "modern"} or type(self.enabled) is not bool:
                raise ValueError
            for name, minimum, maximum in (
                ("page_limit", 1, 100),
                ("max_pages_per_tick", 1, None),
                ("max_reconcile_pages", 1, None),
                ("max_response_bytes", 1024, MAX_BATCH_BYTES),
            ):
                value = getattr(self, name)
                if (
                    type(value) is not int
                    or value < minimum
                    or (maximum is not None and value > maximum)
                ):
                    raise ValueError
            if (
                isinstance(self.timeout_seconds, bool)
                or not math.isfinite(self.timeout_seconds)
                or not 0 < self.timeout_seconds <= 120
            ):
                raise ValueError
            # Syntax permits explicit harness loopback; the runner enforces the production policy.
            object.__setattr__(
                self, "base_url", validate_pull_base_url(self.base_url, allow_loopback=True)
            )
            object.__setattr__(self, "timeout_seconds", float(self.timeout_seconds))
        except Exception:
            raise ValueError("invalid notes pull provider") from None

    def __repr__(self):
        return "PullSyncProviderConfig(<redacted>)"


def parse_pull_sync_providers(
    raw: str | Sequence[Mapping[str, Any]] | None,
) -> tuple[PullSyncProviderConfig, ...]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return ()
    try:
        if isinstance(raw, str):
            raw = parse_strict_json_bytes(raw.encode("utf-8"))
        if isinstance(raw, Mapping):
            if set(raw) != {"providers"}:
                raise ValueError
            raw = raw["providers"]
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)):
            raise ValueError
        result = []
        seen = set()
        allowed = {field.name for field in fields(PullSyncProviderConfig)}
        for item in raw:
            if not isinstance(item, Mapping) or not set(item) <= allowed | {"batch_limit"}:
                raise ValueError
            item = dict(item)
            if "batch_limit" in item:
                if "page_limit" in item:
                    raise ValueError
                item["page_limit"] = item.pop("batch_limit")
            if isinstance(item.get("timeout_seconds"), Decimal):
                item["timeout_seconds"] = float(item["timeout_seconds"])
            provider = PullSyncProviderConfig(**item)
            if provider.integration_id in seen:
                raise ValueError
            seen.add(provider.integration_id)
            result.append(provider)
        return tuple(result)
    except Exception:
        raise ValueError("invalid notes pull providers") from None


class _PullFailure(Exception):
    def __init__(self, code, retry_after=None):
        self.code = code if code in _ERROR_CODES else "storage_unavailable"
        self.retry_after = retry_after
        super().__init__(self.code)


_pull_logging = threading.local()


class _PrivateTransportLogs(logging.Filter):
    def filter(self, record):
        # httpcore DEBUG traces can include response headers and exception text,
        # including provider echoes. Filter at the originating logger, before
        # any application/root handler, only on this pull request's thread.
        return not getattr(_pull_logging, "active", False)


_private_transport_logs = _PrivateTransportLogs()


def _protect_transport_logs():
    for name in list(logging.Logger.manager.loggerDict):
        if name == "httpx" or name.startswith(("httpx.", "httpcore.")) or name == "httpcore":
            logging.getLogger(name).addFilter(_private_transport_logs)


class _RequestBudget:
    """One deadline and cancellation latch, including sockets before headers."""

    def __init__(self, timeout, stop):
        self.deadline = monotonic() + timeout
        self.stop = stop
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.sockets = []
        self.processes = []
        self.cancel_event = threading.Event()

    def remaining(self):
        if self.stop.is_set():
            raise _PullFailure("provider_unavailable")
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise _PullFailure("provider_timeout")
        return remaining

    def track(self, sock):
        with self.lock:
            self.sockets.append(sock)
        self.remaining()

    def track_process(self, proc):
        with self.lock:
            self.processes.append(proc)
        self.remaining()

    def interrupt(self):
        self.cancel_event.set()
        with self.lock:
            for proc in self.processes:
                if proc.poll() is None:
                    proc.terminate()
            for sock in self.sockets:
                try:
                    # close alone need not wake another thread blocked in recv.
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()


# Capture the original callable so monkeypatching socket.getaddrinfo never
# mistakes an injected Python resolver for the production libc lookup.
_REAL_GETADDRINFO = socket.getaddrinfo
_DNS_HELPER = """
import json, socket, sys
host, port, kwargs, custom = json.loads(sys.argv[1])
resolver = socket.getaddrinfo
if custom is not None:
    import base64, pickle
    paths, serialized = custom
    sys.path.extend(paths)
    resolver = pickle.loads(base64.b64decode(serialized))
print(json.dumps(resolver(host, port, **kwargs)), flush=True)
"""


class _BoundedDNS:
    """Own and reap every production/importable resolver process.

    Unpicklable stateful test doubles cannot be killed safely in Python. They
    must explicitly accept cancel_event and cooperate with cancellation, or
    accept timeout and finish each short attempt within that bound. They run
    on the caller's worker, preserving parent-side assertions without creating
    abandoned DNS threads or holding a resolver slot. Unsupported callables
    fail closed before invocation; never use fork or asynchronous exceptions.
    """

    def __init__(self, resolver):
        self.resolver = resolver
        self.custom = None
        self.cooperative = None
        if resolver is _REAL_GETADDRINFO or (
            getattr(resolver, "__module__", None) == "socket"
            and getattr(resolver, "__name__", None) == "getaddrinfo"
        ):
            return
        try:
            serialized = pickle.dumps(resolver)
        except (pickle.PickleError, TypeError, AttributeError):
            try:
                parameters = inspect.signature(resolver).parameters
            except (TypeError, ValueError):
                parameters = {}
            self.cooperative = next(
                (name for name in ("cancel_event", "timeout") if name in parameters), None
            )
            if self.cooperative is None:
                raise ValueError(
                    "unpicklable DNS resolver must explicitly accept cancel_event or timeout"
                ) from None
        else:
            # Only a trusted application-injected callable is unpickled. The
            # isolated helper imports its module using explicit application
            # paths; it never loads site hooks or inherits database handles.
            self.custom = (list(sys.path), base64.b64encode(serialized).decode("ascii"))

    @staticmethod
    def _reap(proc):
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=0.05)
                except subprocess.TimeoutExpired:
                    proc.kill()
            proc.wait()
        finally:
            proc.stdout.close()

    def resolve(self, host, port, *, budget, **kwargs):
        budget.remaining()
        if self.cooperative == "cancel_event":
            result = self.resolver(host, port, cancel_event=budget.cancel_event, **kwargs)
            budget.remaining()
            return result
        if self.cooperative == "timeout":
            while True:
                try:
                    result = self.resolver(
                        host, port, timeout=min(0.01, budget.remaining()), **kwargs
                    )
                except TimeoutError:
                    continue
                budget.remaining()
                return result
        proc = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                "-c",
                _DNS_HELPER,
                json.dumps((host, port, kwargs, self.custom)),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        try:
            budget.track_process(proc)
            while True:
                try:
                    output, _ = proc.communicate(timeout=min(0.01, budget.remaining()))
                    break
                except subprocess.TimeoutExpired:
                    continue
            budget.remaining()
            if proc.returncode:
                raise _PullFailure("provider_network_error")
            try:
                return json.loads(output)
            except (ValueError, UnicodeError):
                raise _PullFailure("provider_network_error") from None
        finally:
            self._reap(proc)
            with budget.lock:
                budget.processes.remove(proc)


class _DeadlineStream(SyncStream):
    def __init__(self, sock, budget):
        super().__init__(sock)
        self.budget = budget

    def read(self, max_bytes, timeout=None):
        result = super().read(max_bytes, timeout=self.budget.remaining())
        self.budget.remaining()
        return result

    def write(self, buffer, timeout=None):
        # Bound each send in SyncStream's loop by the same absolute deadline.
        super().write(buffer, timeout=self.budget.remaining())
        self.budget.remaining()

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        try:
            # Track the SSL socket before its blocking handshake; wrapping with
            # the default handshake detaches the only cancellable raw socket.
            with self.budget.lock:
                self._sock.settimeout(self.budget.remaining())
                sock = ssl_context.wrap_socket(
                    self._sock, server_hostname=server_hostname, do_handshake_on_connect=False
                )
                self.budget.sockets.append(sock)
            try:
                sock.settimeout(self.budget.remaining())
                sock.do_handshake()
                self.budget.remaining()
                return _DeadlineStream(sock, self.budget)
            except BaseException:
                sock.close()
                raise
        except socket.timeout as error:
            raise httpcore.ConnectTimeout() from error
        except OSError as error:
            raise httpcore.ConnectError() from error


class _PinnedNetworkBackend(httpcore.SyncBackend):
    """Resolve and validate once per connection, then dial only literal IPs."""

    def __init__(self, dns_resolver, budget=None):
        self._dns_resolver = dns_resolver
        self._budget = budget

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        deadline = None if timeout is None else monotonic() + timeout
        try:
            resolved = self._dns_resolver(host, port, type=socket.SOCK_STREAM)
            addresses = [ipaddress.ip_address(entry[4][0]) for entry in resolved]
        except (ValueError, IndexError, TypeError):
            raise _PullFailure("provider_ssrf_blocked") from None
        except socket.timeout as error:
            raise httpcore.ConnectTimeout(str(error)) from error
        except OSError as error:
            raise httpcore.ConnectError(str(error)) from error
        # Validate the entire answer before opening even the first connection.
        if not addresses or any(_is_blocked_ip(address) for address in addresses):
            raise _PullFailure("provider_ssrf_blocked")
        last_error = None
        for address in addresses:
            sock = None
            try:
                family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
                sock = socket.socket(family, socket.SOCK_STREAM)
                if self._budget is not None:
                    self._budget.track(sock)
                remaining = None if deadline is None else deadline - monotonic()
                if self._budget is not None:
                    remaining = self._budget.remaining()
                if remaining is not None and remaining <= 0:
                    raise socket.timeout("connection timed out")
                sock.settimeout(remaining)
                for option in socket_options or ():
                    sock.setsockopt(*option)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                if local_address is not None:
                    sock.bind((str(ipaddress.ip_address(local_address)), 0))
                # socket.connect on a canonical numeric address performs no DNS.
                sock.connect((str(address), port))
                return (
                    SyncStream(sock)
                    if self._budget is None
                    else _DeadlineStream(sock, self._budget)
                )
            except BaseException as error:
                if sock is not None:
                    sock.close()
                if not isinstance(error, OSError):
                    raise
                last_error = error
        if isinstance(last_error, socket.timeout):
            raise httpcore.ConnectTimeout(str(last_error)) from last_error
        raise httpcore.ConnectError(str(last_error)) from last_error


class _PinnedHTTPTransport(httpx.HTTPTransport):
    def __init__(self, dns_resolver, budget=None):
        # Keep the original origin in httpcore: it passes that hostname to
        # SyncStream.start_tls for SNI and normal certificate verification.
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(trust_env=False),
            network_backend=_PinnedNetworkBackend(dns_resolver, budget),
        )


class NotesPullSyncRunner:
    def __init__(
        self,
        *,
        control_store,
        kb_store,
        notes_service: NotesService,
        secret_resolver,
        providers: Sequence[PullSyncProviderConfig] = (),
        enabled: bool = False,
        poll_interval_seconds: float = 60.0,
        base_backoff_seconds: float = 5.0,
        max_backoff_seconds: float = 300.0,
        clock=time,
        http_transport: httpx.BaseTransport | None = None,
        allow_loopback_transport: bool = False,
        dns_resolver=socket.getaddrinfo,
    ):
        if type(enabled) is not bool or type(allow_loopback_transport) is not bool:
            raise ValueError("invalid notes pull configuration")
        if allow_loopback_transport and http_transport is None:
            raise ValueError("loopback requires an injected transport")
        for duration in (poll_interval_seconds, base_backoff_seconds, max_backoff_seconds):
            if isinstance(duration, bool) or not math.isfinite(duration) or duration <= 0:
                raise ValueError("invalid notes pull interval")
        self.providers = tuple(providers)
        if len({p.integration_id for p in self.providers}) != len(self.providers):
            raise ValueError("duplicate notes pull provider")
        for provider in self.providers:
            validate_pull_base_url(provider.base_url, allow_loopback=allow_loopback_transport)
        self.control = control_store
        self.kb = kb_store
        self.service = notes_service
        self.secret_resolver = secret_resolver
        self.enabled = enabled
        self.poll_interval_seconds = poll_interval_seconds
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.clock = normalize_clock(clock)
        self._transport = http_transport
        self._allow_loopback = allow_loopback_transport
        self._dns_resolver = dns_resolver
        self._bounded_dns = _BoundedDNS(dns_resolver)
        self._tick_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._health_lock = threading.Lock()
        self._client_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._client = None
        self._response = None
        self._budget = None
        self._health = {
            "enabled": enabled,
            "running": False,
            "status": "idle" if enabled else "disabled",
            "targets_configured": 0,
            "last_tick_at": None,
            "last_success_at": None,
            "last_error_at": None,
            "last_error_code": None,
            "consecutive_failures": 0,
            "total_ticks": 0,
            "total_pages_fetched": 0,
            "total_events_applied": 0,
            "total_reconciliations": 0,
            "in_backoff_targets": 0,
            "max_lag_seconds": 0,
        }

    def __repr__(self):
        return "NotesPullSyncRunner(<redacted>)"

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.stop()

    def start(self) -> None:
        if not self.enabled:
            return
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="notes-pull-sync", daemon=True)
            self._thread.start()

    def _run(self):
        try:
            while not self._stop.is_set():
                self.tick()
                self._stop.wait(self.poll_interval_seconds)
        finally:
            with self._tick_lock:
                self._close_client()

    def _close_client(self):
        with self._client_lock:
            client, self._client = self._client, None
            response, self._response = self._response, None
        previous_logging = getattr(_pull_logging, "active", False)
        _pull_logging.active = True
        try:
            for resource in (response, client):
                if resource is not None:
                    try:
                        resource.close()
                    except Exception:
                        pass
        finally:
            _pull_logging.active = previous_logging

    def stop(self, timeout_seconds: float = 5.0) -> None:
        if not math.isfinite(timeout_seconds) or timeout_seconds < 0:
            raise ValueError("invalid notes pull stop timeout")
        with self._lifecycle_lock:
            self._stop.set()
            with self._client_lock:
                budget = self._budget
            if budget is not None:
                budget.interrupt()
            self._close_client()
            thread = self._thread
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout_seconds)

    def health(self) -> dict[str, Any]:
        with self._health_lock:
            result = dict(self._health)
        result["running"] = bool(self._thread and self._thread.is_alive())
        return result

    def _targets(self):
        targets = []
        with self.control.connection() as db:
            for provider in self.providers:
                if not provider.enabled:
                    continue
                registration = db.execute(
                    "SELECT integration_id,source_app,secret_ref,enabled FROM wb_external_integrations WHERE integration_id=? AND enabled=1",
                    (provider.integration_id,),
                ).fetchone()
                if not registration or (
                    provider.source_app is not None
                    and provider.source_app != registration["source_app"]
                ):
                    continue
                owners = db.execute(
                    "SELECT DISTINCT b.owner_user_id FROM wb_integration_bindings b JOIN wb_auth_members m ON m.user_id=b.owner_user_id WHERE b.integration_id=? AND b.enabled=1 AND m.status='active' ORDER BY b.owner_user_id",
                    (provider.integration_id,),
                ).fetchall()
                targets.extend((provider, dict(registration), row[0]) for row in owners)
        return targets

    def _secret(self, provider, registration):
        try:
            active = getattr(self.secret_resolver, "resolve_active", None)
            if provider.key_id is None and active is not None:
                key_id, secret = active(provider.integration_id)
            else:
                key_id = (
                    provider.key_id if provider.key_id is not None else registration["secret_ref"]
                )
                resolve = getattr(self.secret_resolver, "resolve", self.secret_resolver)
                secret = resolve(provider.integration_id, key_id)
            if not valid_identifier(key_id) or not isinstance(secret, (str, bytes)) or not secret:
                raise ValueError
            return key_id, secret
        except Exception:
            raise _PullFailure("provider_secret_unavailable") from None

    def _fetch(self, provider, registration, owner, cursor, now):
        budget = _RequestBudget(provider.timeout_seconds, self._stop)
        _protect_transport_logs()
        previous_logging = getattr(_pull_logging, "active", False)
        _pull_logging.active = True
        with self._client_lock:
            self._budget = budget

        def watch():
            while not budget.done.wait(min(0.01, max(0, budget.deadline - monotonic()))):
                if self._stop.is_set() or monotonic() >= budget.deadline:
                    budget.interrupt()
                    self._close_client()
                    return

        watcher = threading.Thread(target=watch, name="notes-pull-deadline", daemon=True)
        watcher.start()
        try:
            return self._fetch_with_budget(provider, registration, owner, cursor, now, budget)
        except (httpx.HTTPError, OSError):
            # Cancellation-induced read/connect errors retain the deadline's
            # safe code rather than exposing transport exception text.
            budget.remaining()
            raise _PullFailure("provider_network_error") from None
        finally:
            budget.done.set()
            watcher.join()
            self._close_client()
            with self._client_lock:
                self._budget = None
            _pull_logging.active = previous_logging

    def _fetch_with_budget(self, provider, registration, owner, cursor, now, budget):
        def dns(host, port, **kwargs):
            return self._bounded_dns.resolve(host, port, budget=budget, **kwargs)

        budget.remaining()
        try:
            base = validate_pull_base_url(
                provider.base_url,
                allow_loopback=self._allow_loopback,
                resolve_dns=self._transport is None,
                dns_resolver=dns,
            )
        except ValueError:
            raise _PullFailure("provider_ssrf_blocked") from None
        key_id, secret = self._secret(provider, registration)
        path = (
            urlsplit(base).path
            + provider.export_path
            + "?owner_user_id="
            + quote(owner, safe="")
            + "&limit="
            + str(provider.page_limit)
        )
        if cursor is not None:
            path += "&since_cursor=" + quote(cursor, safe="")
        headers = sign_request_headers(
            secret,
            integration_id=provider.integration_id,
            timestamp=str(int(now)),
            nonce=generate_nonce(),
            method="GET",
            path_and_query=path,
            key_id=key_id,
            header_style=provider.header_style,
        )
        headers["Accept-Encoding"] = "identity"
        with self._client_lock:
            budget.remaining()
            # Direct transport use has no CookieJar, redirect engine, ambient
            # credentials/proxies, or httpx._client full-URL INFO logger.
            self._client = (
                self._transport
                if self._transport is not None
                else _PinnedHTTPTransport(dns, budget)
            )
            transport = self._client
        try:
            request = httpx.Request(
                "GET",
                urlsplit(base)._replace(path="").geturl() + path,
                headers=headers,
                extensions={"timeout": httpx.Timeout(budget.remaining()).as_dict()},
            )
            response = transport.handle_request(request)
            with self._client_lock:
                self._response = response
            try:
                budget.remaining()
                stream = response.extensions.get("network_stream")
                sock = stream.get_extra_info("socket") if stream is not None else None
                if sock is not None:
                    budget.track(sock)
                if 300 <= response.status_code < 400:
                    raise _PullFailure("provider_redirect_blocked")
                retry_after = response.headers.get("Retry-After", "")
                retry = None
                if response.status_code in {429, 503} and re.fullmatch(
                    r"[0-9]{1,16}(?:\.[0-9]{1,6})?", retry_after
                ):
                    retry = min(self.max_backoff_seconds, max(1, float(retry_after)))
                if response.status_code not in {200, 410}:
                    code = {
                        429: "provider_rate_limited",
                        401: "provider_unauthorized",
                        403: "provider_forbidden",
                        400: "provider_bad_request",
                        404: "provider_not_found",
                    }.get(response.status_code)
                    raise _PullFailure(
                        code
                        or (
                            "provider_unavailable"
                            if response.status_code >= 500
                            else "provider_http_error"
                        ),
                        retry,
                    )
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise _PullFailure("provider_invalid_schema")
                raw = bytearray()
                # Do not coalesce tiny chunks: each read must check the total
                # budget, even if a provider drips below the per-read timeout.
                chunks = iter(response.iter_bytes())
                while True:
                    remaining = budget.remaining()
                    if sock is not None:
                        sock.settimeout(remaining)
                    try:
                        chunk = next(chunks)
                    except StopIteration:
                        break
                    budget.remaining()
                    if len(raw) + len(chunk) > provider.max_response_bytes:
                        raise _PullFailure("provider_payload_too_large")
                    raw.extend(chunk)
                budget.remaining()
                try:
                    document = parse_strict_json_bytes(raw)
                except NotesError:
                    raise _PullFailure("provider_invalid_json") from None
                return response.status_code, document
            finally:
                response.close()
        except httpx.TimeoutException:
            raise _PullFailure("provider_timeout") from None

    @staticmethod
    def _page(document, owner, provider, registration, cursor):
        try:
            if (
                not isinstance(document, dict)
                or set(document) != {"identity", "events", "nextCursor", "hasMore"}
                or document["identity"] != {"kind": "workbench_user_id", "value": owner}
                or not isinstance(document["events"], list)
                or len(document["events"]) > provider.page_limit
                or not isinstance(document["nextCursor"], str)
                or not 1 <= len(document["nextCursor"]) <= 4096
                or type(document["hasMore"]) is not bool
                or (document["hasMore"] and document["nextCursor"] == cursor)
            ):
                raise ValueError
            document["nextCursor"].encode("utf-8")
            events = [validate_note_event(event) for event in document["events"]]
            if any(event["sourceApp"] != registration["source_app"] for event in events):
                raise ValueError
            # Keep raw targets transiently for the service's legacy digest migration.
            return document
        except Exception:
            raise _PullFailure("provider_invalid_schema") from None

    def _failure(self, owner, integration_id, code, now, retry=None):
        code = code if code in _ERROR_CODES else "storage_unavailable"
        state = self.service.read_pull_state(owner, integration_id)
        failures = state.get("consecutive_failures", 0) + 1
        # Cap the exponent before exponentiation, including very long outages.
        exponent = min(failures - 1, 2100)
        delay = self.base_backoff_seconds
        for _ in range(exponent):
            delay = min(self.max_backoff_seconds, delay * 2)
            if delay >= self.max_backoff_seconds:
                break
        delay = min(self.max_backoff_seconds, max(delay, retry or 0))
        state.update(
            consecutive_failures=failures,
            last_error_code=code,
            last_error_at=now,
            next_retry_at=now + delay,
        )
        self.service.write_pull_state(owner, integration_id, state)

    def _target(self, provider, registration, owner, now, counters, *, fixed_time=False):
        state = self.service.read_pull_state(owner, provider.integration_id)
        if now < state.get("next_retry_at", 0):
            return
        counters["processed_targets"] += 1
        principal = IntegrationPrincipal(
            provider.integration_id, registration["source_app"], "", "GET", provider.export_path
        )
        if state.get("source_app", registration["source_app"]) != registration["source_app"]:
            raise _PullFailure("provider_configuration_mismatch")
        reconciliation = self.service.read_pull_reconciliation(owner, provider.integration_id)
        if state.get("needs_reconciliation") and reconciliation is None:
            reconciliation = self.service.start_pull_reconciliation(principal, owner)
        for _ in range(provider.max_pages_per_tick):
            if self._stop.is_set():
                break
            cursor = reconciliation["scanCursor"] if reconciliation else state.get("cursor")
            status, document = self._fetch(
                provider, registration, owner, cursor, now if fixed_time else self.clock()
            )
            counters["pages_fetched"] += 1
            if status == 410:
                if (
                    not isinstance(document, dict)
                    or not isinstance(document.get("error"), dict)
                    or document["error"].get("code") != "cursor_expired"
                ):
                    raise _PullFailure("provider_invalid_schema")
                if reconciliation is not None:
                    self.service.abort_pull_reconciliation(owner, provider.integration_id)
                    raise _PullFailure("reconcile_cursor_expired")
                reconciliation = self.service.start_pull_reconciliation(principal, owner)
                continue
            page = self._page(document, owner, provider, registration, cursor)
            if (
                reconciliation
                and reconciliation["pagesScanned"] + 1 > provider.max_reconcile_pages
                and page["hasMore"]
            ):
                self.service.abort_pull_reconciliation(owner, provider.integration_id)
                raise _PullFailure("reconcile_page_limit_exceeded")
            outcome = self.service.apply_pull_page(
                principal, owner, page, since_cursor=cursor, now=now
            )
            for name in ("events_applied", "reconciliations_completed"):
                counters[name] += outcome[name]
            state = self.service.read_pull_state(owner, provider.integration_id)
            reconciliation = self.service.read_pull_reconciliation(owner, provider.integration_id)
            if not page["hasMore"]:
                break

    def tick(self, *, now: float | None = None) -> dict[str, Any]:
        counters = {
            "enabled": self.enabled,
            "status": "idle" if self.enabled else "disabled",
            "processed_targets": 0,
            "pages_fetched": 0,
            "events_applied": 0,
            "reconciliations_completed": 0,
            "errors": 0,
        }
        if not self.enabled:
            return counters
        with self._tick_lock:
            current_now = self.clock() if now is None else now
            if isinstance(current_now, bool) or not math.isfinite(current_now):
                raise ValueError("invalid notes pull time")
            targets = []
            last_code = None
            states = []
            try:
                targets = self._targets()
                for provider, registration, owner in targets:
                    try:
                        self._target(
                            provider,
                            registration,
                            owner,
                            current_now,
                            counters,
                            fixed_time=now is not None,
                        )
                    except Exception as error:
                        code = (
                            error.code if isinstance(error, _PullFailure) else "storage_unavailable"
                        )
                        retry = error.retry_after if isinstance(error, _PullFailure) else None
                        counters["errors"] += 1
                        last_code = code
                        try:
                            self._failure(owner, provider.integration_id, code, current_now, retry)
                        except Exception:
                            last_code = "storage_unavailable"
                    states.append(self.service.read_pull_state(owner, provider.integration_id))
            except Exception:
                counters["errors"] += 1
                last_code = "storage_unavailable"
            finally:
                if self._stop.is_set() or self._thread is None or not self._thread.is_alive():
                    self._close_client()
            backoff = sum(current_now < state.get("next_retry_at", 0) for state in states)
            degraded = bool(
                counters["errors"] or any(state.get("consecutive_failures", 0) for state in states)
            )
            counters["status"] = "degraded" if degraded else "healthy" if targets else "idle"
            successes = [
                state["last_success_at"]
                for state in states
                if state.get("last_success_at") is not None
            ]
            with self._health_lock:
                health = self._health
                health.update(
                    status=counters["status"],
                    targets_configured=len(targets),
                    last_tick_at=current_now,
                    in_backoff_targets=backoff,
                    consecutive_failures=max(
                        [state.get("consecutive_failures", 0) for state in states]
                        or [int(bool(counters["errors"]))]
                    ),
                    max_lag_seconds=max(
                        [max(0, current_now - success) for success in successes] or [0]
                    ),
                )
                if successes:
                    health["last_success_at"] = max(successes)
                if last_code:
                    health.update(last_error_code=last_code, last_error_at=current_now)
                elif degraded:
                    failed = [state for state in states if state.get("consecutive_failures")]
                    if failed:
                        latest = max(failed, key=lambda state: state.get("last_error_at", 0))
                        code = latest.get("last_error_code")
                        health["last_error_code"] = (
                            code if code in _ERROR_CODES else "storage_unavailable"
                        )
                        health["last_error_at"] = latest.get("last_error_at")
                else:
                    health["last_error_code"] = None
                health["total_ticks"] += 1
                health["total_pages_fetched"] += counters["pages_fetched"]
                health["total_events_applied"] += counters["events_applied"]
                health["total_reconciliations"] += counters["reconciliations_completed"]
            return counters
