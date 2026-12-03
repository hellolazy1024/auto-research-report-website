"""WB-NOTES-V1 authentication over exact ASGI wire bytes."""

import base64
import hashlib
import hmac
import inspect
import re
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from time import time
from urllib.parse import quote

from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from ..agent_storage.control_schema import ControlStoreError, ReplayDetectedError
from .rate_limit import BoundedRateLimiter, NotesSecurityLimits
from .validation import MAX_BATCH_BYTES, MAX_SAFE_INTEGER, NotesError

SECURITY_HEADERS = frozenset(
    {
        "x-integration-id",
        "x-timestamp",
        "x-nonce",
        "x-signature-256",
        "x-wb-integration-id",
        "x-wb-key-id",
        "x-wb-timestamp",
        "x-wb-nonce",
        "x-wb-content-sha256",
        "x-wb-signature",
        "idempotency-key",
        "content-type",
        "authorization",
        "cookie",
        "x-csrf-token",
        "origin",
        "x-note-version",
    }
)
LEGACY = ("x-integration-id", "x-timestamp", "x-nonce", "x-signature-256")
WB_HEADERS = ("x-wb-integration-id", "x-wb-timestamp", "x-wb-nonce", "x-wb-signature")


def normalize_clock(clock):
    return clock if callable(clock) else clock.time


async def read_bounded_body(request, maximum=MAX_BATCH_BYTES):
    # Inspect size before all security headers, including their duplicates.
    for key, value in request.headers.raw:
        if key.lower() == b"content-length":
            number = value.lstrip(b"0") or b"0"
            bound = str(maximum).encode("ascii")
            if (
                not value.isdigit()
                or len(number) > len(bound)
                or (len(number) == len(bound) and number > bound)
            ):
                raise NotesError(413, "payload_too_large")
    raw = bytearray()
    try:
        async for chunk in request.stream():
            if len(raw) + len(chunk) > maximum:
                raise NotesError(413, "payload_too_large")
            raw.extend(chunk)
    except ClientDisconnect:
        raise NotesError(400, "invalid_request") from None
    return bytes(raw)


def reject_duplicate_headers(request):
    seen = set()
    for key, _ in request.headers.raw:
        name = key.decode("latin-1").lower()
        if name in SECURITY_HEADERS and name in seen:
            raise NotesError(400, "invalid_request")
        seen.add(name)


def require_json(request):
    if not re.fullmatch(
        r'application/json(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?',
        request.headers.get("content-type", ""),
        re.IGNORECASE,
    ):
        raise NotesError(400, "invalid_request")


def idempotency_key(request, *, optional=False):
    value = request.headers.get("idempotency-key", "")
    if optional and value == "":
        return ""
    if re.fullmatch(r"[\x21-\x7e]{1,200}", value) is None:
        raise NotesError(400, "invalid_request")
    return value


def canonical_path_and_query(request):
    """Use the original escaped path, never URL-normalize it before signing."""
    scope = request.scope
    raw = scope.get("raw_path")
    path = (
        raw.decode("ascii")
        if isinstance(raw, bytes)
        else quote(scope["path"], safe="/!$&'()*+,;=:@-._~%")
    )
    root = quote(scope.get("root_path", "").rstrip("/"), safe="/!$&'()*+,;=:@-._~%")
    if root and path != root and not path.startswith(root + "/"):
        path = root + path
    query = scope.get("query_string", b"").decode("ascii")
    return path + ("?" + query if query else "")


def canonical_string(
    *, integration_id, timestamp, nonce, method, path_and_query, idempotency_key="", raw_body=b""
):
    if isinstance(raw_body, str):
        raw_body = raw_body.encode("utf-8")
    if type(timestamp) is int and 0 <= timestamp <= MAX_SAFE_INTEGER:
        timestamp = str(timestamp)
    if (
        not isinstance(timestamp, str)
        or not re.fullmatch(r"[0-9]{1,16}", timestamp)
        or int(timestamp) > MAX_SAFE_INTEGER
    ):
        raise ValueError("Invalid signing fields")
    fields = (integration_id, timestamp, nonce, method, path_and_query, idempotency_key)
    if any(not isinstance(v, str) or "\r" in v or "\n" in v for v in fields):
        raise ValueError("Invalid signing fields")
    if (
        not integration_id
        or not re.fullmatch(r"[A-Za-z]+", method)
        or not path_and_query.startswith("/")
    ):
        raise ValueError("Invalid signing fields")
    if not re.fullmatch(r"[\x21-\x7e]{22,200}", nonce):
        raise ValueError("Invalid signing fields")
    result = "\n".join(
        (
            "WB-NOTES-V1",
            integration_id,
            timestamp,
            nonce,
            method.upper(),
            path_and_query,
            idempotency_key,
            hashlib.sha256(raw_body).hexdigest(),
        )
    )
    result.encode("utf-8")
    return result


def generate_nonce() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(24)).decode("ascii")


def sign_request_headers(
    secret,
    *,
    integration_id,
    timestamp,
    nonce,
    method,
    path_and_query,
    idempotency_key="",
    raw_body=b"",
    key_id=None,
    header_style="legacy",
) -> dict[str, str]:
    if header_style not in {"legacy", "modern"} or (header_style == "modern" and not key_id):
        raise ValueError("Invalid signing fields")
    key = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    if not key:
        raise ValueError("Invalid signing fields")
    raw_body = raw_body.encode("utf-8") if isinstance(raw_body, str) else raw_body
    canonical = canonical_string(
        integration_id=integration_id,
        timestamp=timestamp,
        nonce=nonce,
        method=method,
        path_and_query=path_and_query,
        idempotency_key=idempotency_key,
        raw_body=raw_body,
    )
    signature = "sha256=" + hmac.new(key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    if header_style == "modern":
        from .secret_resolver import valid_identifier

        if not valid_identifier(key_id):
            raise ValueError("Invalid signing fields")
        headers = {
            "X-WB-Integration-Id": integration_id,
            "X-WB-Key-Id": key_id,
            "X-WB-Timestamp": str(timestamp),
            "X-WB-Nonce": nonce,
            "X-WB-Content-SHA256": hashlib.sha256(raw_body).hexdigest(),
            "X-WB-Signature": signature,
        }
    else:
        headers = {
            "X-Integration-Id": integration_id,
            "X-Timestamp": str(timestamp),
            "X-Nonce": nonce,
            "X-Signature-256": signature,
        }
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def verify(signature, secret, *, now_seconds=None, max_skew_seconds=300, **fields):
    """Reference-compatible pure verifier; replay requires HMACAuthenticator."""
    try:
        if not isinstance(signature, str) or not re.fullmatch(r"sha256=[0-9a-f]{64}", signature):
            return False
        key = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
        if not key:
            return False
        expected = (
            "sha256="
            + hmac.new(key, canonical_string(**fields).encode("utf-8"), hashlib.sha256).hexdigest()
        )
        valid = hmac.compare_digest(signature, expected)
        return valid and (
            now_seconds is None or abs(now_seconds - int(fields["timestamp"])) <= max_skew_seconds
        )
    except (ValueError, TypeError, UnicodeError, KeyError, OverflowError):
        return False


@dataclass(frozen=True)
class IntegrationPrincipal:
    integration_id: str
    source_app: str
    idempotency_key: str
    method: str
    path_and_query: str


class HMACAuthenticator:
    def __init__(
        self,
        control_store,
        integration_secret_resolver=None,
        *,
        clock=time,
        rate_limiter=None,
        limits=None,
        webhook_rate_limit_per_minute=None,
        max_nonces=None,
        max_nonces_per_integration=None,
        max_rate_buckets=None,
    ):
        self.control_store = control_store
        self.resolver = integration_secret_resolver
        self.clock = normalize_clock(clock)
        defaults = limits or NotesSecurityLimits()
        values = {field: getattr(defaults, field) for field in defaults.__dataclass_fields__}
        for name, value in (
            ("webhook_rate_limit_per_minute", webhook_rate_limit_per_minute),
            ("max_nonces", max_nonces),
            ("max_nonces_per_integration", max_nonces_per_integration),
            ("max_rate_buckets", max_rate_buckets),
        ):
            if value is not None:
                values[name] = value
        self.limits = NotesSecurityLimits(**values)
        self.max_nonces = self.limits.max_nonces
        self.max_nonces_per_integration = self.limits.max_nonces_per_integration
        self.rate_limiter = (
            rate_limiter
            if rate_limiter is not None
            else BoundedRateLimiter(
                limit_per_window=self.limits.webhook_rate_limit_per_minute,
                max_buckets=self.limits.max_rate_buckets,
                clock=self.clock,
            )
        )

    def _registered(self, integration_id):
        with self.control_store.connection() as db:
            row = db.execute(
                "SELECT integration_id,source_app,secret_ref,enabled FROM wb_external_integrations WHERE integration_id=?",
                (integration_id,),
            ).fetchone()
        if row is None or not row["enabled"]:
            raise NotesError(401, "invalid_signature")
        return dict(row)

    @contextmanager
    def _nonce_transaction(self):
        transaction = getattr(self.control_store, "transaction", None)
        if transaction is not None:
            with transaction() as db:
                yield db
        else:
            with self.control_store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    yield db
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise

    def _consume_nonce_with_limits(self, integration_id, nonce_digest, timestamp):
        with self._nonce_transaction() as db:
            now = self.clock()
            row = db.execute(
                "SELECT enabled FROM wb_external_integrations WHERE integration_id=?",
                (integration_id,),
            ).fetchone()
            if row is None or not row[0]:
                raise NotesError(401, "invalid_signature")
            db.execute("DELETE FROM wb_integration_nonces WHERE expires_at <= ?", (now,))
            if db.execute(
                "SELECT 1 FROM wb_integration_nonces WHERE integration_id=? AND nonce_digest=?",
                (integration_id, nonce_digest),
            ).fetchone():
                raise NotesError(409, "replay_detected")
            allowed, retry = self.rate_limiter.check_and_consume(integration_id)
            if not allowed:
                raise NotesError(429, "rate_limited", retry_after=retry)
            total = db.execute("SELECT COUNT(*) FROM wb_integration_nonces").fetchone()[0]
            count = db.execute(
                "SELECT COUNT(*) FROM wb_integration_nonces WHERE integration_id=?",
                (integration_id,),
            ).fetchone()[0]
            if total >= self.max_nonces or count >= self.max_nonces_per_integration:
                raise NotesError(503, "storage_unavailable")
            try:
                db.execute(
                    "INSERT INTO wb_integration_nonces(integration_id,nonce_digest,expires_at) VALUES(?,?,?)",
                    (integration_id, nonce_digest, max(int(timestamp) + 600, int(now) + 601)),
                )
            except sqlite3.IntegrityError:
                raise NotesError(409, "replay_detected") from None

    async def authenticate(self, request, raw_body=None, *, pull=False):
        raw = await read_bounded_body(request) if raw_body is None else raw_body
        if len(raw) > MAX_BATCH_BYTES:
            raise NotesError(413, "payload_too_large")
        reject_duplicate_headers(request)
        if not pull:
            require_json(request)
        elif raw:
            raise NotesError(400, "invalid_request")
        key = idempotency_key(request, optional=pull)
        headers = request.headers
        modern = any(
            name in headers for name in (*WB_HEADERS, "x-wb-key-id", "x-wb-content-sha256")
        )
        if modern and any(name in headers for name in LEGACY):
            raise NotesError(400, "invalid_request")
        names = WB_HEADERS if modern else LEGACY
        required = (*names, "x-wb-key-id", "x-wb-content-sha256") if modern else names
        if any(not headers.get(name) for name in required):
            raise NotesError(400, "invalid_request")
        integration_id, timestamp, nonce, signature = (headers[name] for name in names)
        if not re.fullmatch(r"[0-9]{1,16}", timestamp) or int(timestamp) > MAX_SAFE_INTEGER:
            raise NotesError(401, "invalid_signature")
        # User-requested pre-resolution timestamp check; no nonce is consumed here.
        if abs(self.clock() - int(timestamp)) > 300:
            raise NotesError(401, "timestamp_out_of_window")
        if not re.fullmatch(r"[\x21-\x7e]{22,200}", nonce):
            raise NotesError(401, "invalid_signature")
        if modern:
            digest = headers["x-wb-content-sha256"]
            if not re.fullmatch(r"[0-9a-f]{64}", digest) or not hmac.compare_digest(
                digest, hashlib.sha256(raw).hexdigest()
            ):
                raise NotesError(401, "invalid_signature")
        registration = await run_in_threadpool(self._registered, integration_id)
        if self.resolver is None:
            raise NotesError(401, "invalid_signature")
        key_id = headers["x-wb-key-id"] if modern else registration["secret_ref"]
        try:
            secret = await run_in_threadpool(self.resolver, integration_id, key_id)
            if inspect.isawaitable(secret):
                secret = await secret
            if not isinstance(secret, (str, bytes, bytearray)) or not secret:
                raise ValueError
            secret = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
            path = canonical_path_and_query(request)
        except (ValueError, TypeError, KeyError, UnicodeError):
            raise NotesError(401, "invalid_signature") from None
        if not verify(
            signature,
            secret,
            integration_id=integration_id,
            timestamp=timestamp,
            nonce=nonce,
            method=request.method,
            path_and_query=path,
            idempotency_key=key,
            raw_body=raw,
        ):
            raise NotesError(401, "invalid_signature")
        try:
            await run_in_threadpool(
                self._consume_nonce_with_limits,
                integration_id,
                hashlib.sha256(nonce.encode("ascii")).hexdigest(),
                timestamp,
            )
        except ReplayDetectedError:
            raise NotesError(409, "replay_detected") from None
        except ControlStoreError:
            raise NotesError(401, "invalid_signature") from None
        return IntegrationPrincipal(
            integration_id, registration["source_app"], key, request.method, path
        )
