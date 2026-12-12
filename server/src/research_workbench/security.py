"""Bounded same-origin requests and safe responses, including error responses."""

import asyncio
import logging
import re
from dataclasses import dataclass
from enum import Enum
from urllib.parse import unquote
from uuid import uuid4

from starlette.responses import JSONResponse

LOG = logging.getLogger(__name__)
MAX_BODY_BYTES = 16 * 1024
MAX_CHAT_BODY_BYTES = 64 * 1024
MAX_BODY_SECONDS = 10
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: https://avatars.githubusercontent.com; "
    "connect-src 'self'; frame-src 'self' blob:; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'self'"
)

STATIC_CACHE_MARKER_KEY = "research_workbench.static_cache"
CANONICAL_PATH_KEY = "research_workbench.canonical_path"


class StaticCacheToken:
    """An identity-only capability, private to one application instance."""

    __slots__ = ()


class CacheTier(Enum):
    IMMUTABLE = b"public, max-age=31536000, immutable"
    INDEX_SHORT = b"public, max-age=0, s-maxage=60"
    STATIC_MEDIUM = b"public, max-age=0, s-maxage=300"
    HTML_ENTRY = b"public, max-age=0, must-revalidate"
    NO_STORE = b"no-store"


@dataclass(frozen=True)
class StaticCacheMarker:
    token: StaticCacheToken
    path: str
    tier: CacheTier


def canonicalize_request_path(scope):
    # ASGI path is already URL-decoded. Never unquote it again, or normalize '..' away.
    raw_path = scope.get("raw_path")
    if isinstance(raw_path, bytes) and (
        re.search(rb"%2f|%5c|%00", raw_path, re.I)
        or re.search(rb"%(?![0-9a-f]{2})", raw_path, re.I)
    ):
        return None
    path = scope.get("path", "")
    # A percent sign is a valid Notes identity character only when its single
    # wire segment is correctly encoded. Never decode the ASGI path twice.
    literal_percent = (
        isinstance(path, str)
        and re.fullmatch(r"/api/notes/v1/items/[^/]+", path) is not None
        and isinstance(raw_path, bytes)
        and re.fullmatch(rb"/api/notes/v1/items/[^/]+", raw_path) is not None
        and unquote(raw_path.decode("ascii", errors="replace")) == path
        and b"%25" in raw_path.lower()
    )
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or any(ord(c) < 32 or ord(c) == 127 or c == "\\" for c in path)
        or ("%" in path and not literal_percent)
        or any(part in {".", ".."} for part in path.split("/"))
    ):
        return None
    return re.sub(r"/+", "/", path)


def is_forbidden_path(path):
    if path is None:
        return True
    path = re.sub(r"/+", "/", path).casefold()
    return any(
        path == prefix or path.startswith(prefix + "/")
        for prefix in ("/api", "/auth", "/healthz", "/readyz", "/research")
    )


def _merge_vary(headers):
    values = {}
    for key, value in headers:
        if key.lower() == b"vary":
            for token in value.split(b","):
                token = token.strip()
                if token:
                    values.setdefault(token.lower(), token)
    result = [(k, v) for k, v in headers if k.lower() != b"vary"]
    if values:
        result.append((b"vary", b"*" if b"*" in values else b", ".join(values.values())))
    return result, b"cookie" in values


def error_response(status, code, message):
    return JSONResponse({"detail": {"code": code, "message": message}}, status_code=status)


class RequestBoundary:
    def __init__(self, app, *, config, static_token=None):
        self.app = app
        self.config = config
        self.static_token = static_token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False
        canonical_path = canonicalize_request_path(scope)
        scope = {**scope, CANONICAL_PATH_KEY: canonical_path}
        normalized_path = (canonical_path or "").rstrip("/")
        auth_or_api = bool(canonical_path) and (
            normalized_path in {"/auth", "/api"} or normalized_path.startswith(("/auth/", "/api/"))
        )
        local_auth = normalized_path in {"/auth/local/register", "/auth/local/login"}
        notes_batch = (
            scope["method"] == "POST"
            and normalized_path == "/api/integrations/notes/v1/events:batch"
        )
        notes_items = canonical_path is not None and (
            canonical_path == "/api/notes/v1/items"
            or canonical_path.startswith("/api/notes/v1/items/")
        )
        # Even rejected traversal paths and unknown Notes routes must retain
        # the Notes error contract at this outermost boundary.
        notes_path = re.sub(r"/+", "/", canonical_path or scope.get("path", ""))
        notes = notes_path == "/notes/export" or any(
            notes_path == prefix or notes_path.startswith(prefix + "/")
            for prefix in ("/api/integrations/notes", "/api/notes")
        )
        agent_turn = scope["method"] == "POST" and bool(
            re.fullmatch(r"/api/agent/sessions/[^/]+/turns", canonical_path or "")
        )
        agent_memory_patch = scope["method"] == "PATCH" and bool(
            re.fullmatch(r"/api/agent/memories/[^/]+", canonical_path or "")
        )
        agent_events = scope["method"] == "GET" and bool(
            re.fullmatch(r"/api/agent/turns/[^/]+/events", canonical_path or "")
        )
        max_bytes = 4096 if local_auth else MAX_BODY_BYTES
        max_seconds = 5 if local_auth else MAX_BODY_SECONDS
        if notes_batch:
            max_bytes, max_seconds = 1024 * 1024, 30
        elif scope["method"] == "POST" and canonical_path == "/api/feedback/v1/items":
            max_bytes, max_seconds = 320 * 1024, 15
        elif (
            scope["method"] == "PATCH"
            and re.fullmatch(r"/api/feedback/v1/items/[^/]+", canonical_path or "")
        ) or (
            scope["method"] == "POST"
            and re.fullmatch(r"/api/feedback/v1/review/items/[^/]+/decisions", canonical_path or "")
        ):
            max_bytes, max_seconds = 128 * 1024, 15
        elif notes_items or agent_turn:
            max_bytes, max_seconds = 128 * 1024, 15
        elif agent_memory_patch:
            max_bytes, max_seconds = 64 * 1024, 15
        elif canonical_path == "/api/chat" and scope["method"] == "POST":
            max_bytes = MAX_CHAT_BODY_BYTES

        async def safe_send(message):
            nonlocal started
            marker = message.pop(STATIC_CACHE_MARKER_KEY, None)
            if message["type"] == "http.response.start":
                started = True
                headers = list(message.get("headers", []))
                if auth_or_api or notes:
                    headers.append((b"vary", b"Cookie"))
                if notes:
                    headers.append((b"vary", b"Authorization"))
                headers, vary_cookie = _merge_vary(headers)
                cookies = any(k.lower() == b"set-cookie" for k, _ in headers)
                trusted = (
                    isinstance(marker, StaticCacheMarker)
                    and self.static_token is not None
                    and marker.token is self.static_token
                )
                if trusted and cookies:
                    LOG.error("Static response unexpectedly contained Set-Cookie")
                if trusted and vary_cookie:
                    LOG.error("Static response unexpectedly contained Vary: Cookie")
                allowed = (
                    trusted
                    and marker.path == canonical_path
                    and isinstance(marker.tier, CacheTier)
                    and marker.tier != CacheTier.NO_STORE
                    and scope["method"] in {"GET", "HEAD"}
                    and message["status"] in {200, 304}
                    and not is_forbidden_path(canonical_path)
                    and not cookies
                    and not vary_cookie
                )
                replace = {
                    b"cache-control": marker.tier.value if allowed else b"no-store",
                    b"x-content-type-options": b"nosniff",
                    b"referrer-policy": b"no-referrer",
                    b"x-frame-options": b"SAMEORIGIN",
                    b"permissions-policy": b"camera=(), microphone=(), geolocation=()",
                }
                if agent_events and any(
                    k.lower() == b"content-type" and v.lower().startswith(b"text/event-stream")
                    for k, v in headers
                ):
                    # The inner auth middleware also sets no-store; restore the SSE
                    # directives here, at the final response boundary.
                    replace[b"cache-control"] = b"no-store, no-transform"
                    replace[b"x-accel-buffering"] = b"no"
                if not any(k.lower() == b"content-security-policy" for k, _ in headers):
                    replace[b"content-security-policy"] = CSP.encode("ascii")
                if self.config.origin.startswith("https://"):
                    replace[b"strict-transport-security"] = b"max-age=31536000"
                remove = set(replace) | {
                    b"expires",
                    b"cdn-cache-control",
                    b"cloudflare-cdn-cache-control",
                    b"surrogate-control",
                    b"pragma",
                }
                message = {
                    **message,
                    "headers": [(k, v) for k, v in headers if k.lower() not in remove]
                    + list(replace.items()),
                }
            await send(message)

        async def reject(status, code, message):
            if notes:
                code = {
                    "invalid_length": "invalid_request",
                    "request_timeout": "invalid_request",
                    "request_too_large": "payload_too_large",
                    "service_unavailable": "storage_unavailable",
                }.get(code, code)
                response = JSONResponse(
                    {"error": {"code": code, "message": message, "requestId": str(uuid4())}},
                    status_code=status,
                )
            else:
                response = error_response(status, code, message)
            await response(scope, receive, safe_send)

        headers = scope.get("headers", [])
        hosts = [
            v.decode("latin-1") if notes else v.decode("latin-1").lower()
            for k, v in headers
            if k == b"host"
        ]
        if hosts != [self.config.host]:
            await reject(400, "invalid_host", "请求入口无效。")
            return
        if canonical_path is None or (notes and scope.get("path") != canonical_path):
            await reject(404, "not_found", "Content not found.")
            return
        origins = [v.decode("latin-1") for k, v in headers if k == b"origin"]
        if origins and origins != [self.config.origin] and not notes:
            await reject(403, "origin_rejected", "请从研究工作台发起操作。")
            return
        path = canonical_path.rstrip("/")
        if (
            path == "/api/research/jobs"
            or path.startswith("/api/research/jobs/")
            or path in {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
        ):
            await reject(404, "not_found", "内容不存在、已到期或当前账号无法访问。")
            return
        unsafe = scope["method"] not in {"GET", "HEAD", "OPTIONS"}
        authorizations = [v for k, v in headers if k == b"authorization"]
        cookie_present = any(k == b"cookie" and v for k, v in headers)
        pat_without_cookie = (
            notes_items
            and len(authorizations) == 1
            and authorizations[0].lower().startswith(b"bearer ")
            and not cookie_present
        )
        origin_required = unsafe and not (notes_batch or pat_without_cookie)
        origin_rejected = (origins and origins != [self.config.origin]) or (
            origin_required and origins != [self.config.origin]
        )
        # Notes rejects oversized bodies before auth/header policy, including
        # streaming requests. Other routes preserve their existing error order.
        if origin_rejected and not notes:
            await reject(403, "origin_rejected", "请从研究工作台发起操作。")
            return
        local_upload = scope["method"] == "POST" and canonical_path == "/api/agent/local-files"
        # The authenticated upload route streams to a bounded private file.
        if (unsafe or notes) and not local_upload:
            lengths = [v for k, v in headers if k == b"content-length"]
            invalid_lengths = lengths and (
                len(lengths) != 1
                or not lengths[0].isdigit()
                or (not notes and len(lengths[0].lstrip(b"0")) > 6)
            )
            if invalid_lengths and not notes:
                await reject(400, "invalid_length", "请求长度无效。")
                return
            size_code = "input_too_large" if local_auth else "request_too_large"
            for value in lengths:
                # Size first even with duplicate headers. Avoid int() and its
                # digit limit for arbitrarily large decimal Content-Length.
                length = value.lstrip(b"0") or b"0"
                maximum = str(max_bytes).encode("ascii")
                if value.isdigit() and (
                    len(length) > len(maximum) or (len(length) == len(maximum) and length > maximum)
                ):
                    await reject(413, size_code, "请求内容过长。")
                    return
            body = bytearray()
            try:
                async with asyncio.timeout(max_seconds):
                    while True:
                        part = await receive()
                        if part["type"] == "http.disconnect":
                            return
                        chunk = part.get("body", b"")
                        if len(body) + len(chunk) > max_bytes:
                            await reject(413, size_code, "请求内容过长。")
                            return
                        body.extend(chunk)
                        if not part.get("more_body", False):
                            break
            except TimeoutError:
                await reject(
                    408,
                    "input_timeout" if local_auth else "request_timeout",
                    "提交超时，请重试。" if local_auth else "提交请求超时，请检查提交结果。",
                )
                return
            if invalid_lengths:
                await reject(400, "invalid_length", "请求长度无效。")
                return
            delivered = False

            async def bounded_receive():
                nonlocal delivered
                if delivered:
                    return await receive()
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            upstream_receive = bounded_receive
        else:
            upstream_receive = receive
        if notes:
            if authorizations and cookie_present:
                await reject(400, "invalid_request", "Cookie and Authorization cannot be combined.")
                return
            from .agent_notes.hmac_auth import SECURITY_HEADERS

            seen = set()
            for key, _ in headers:
                name = key.decode("latin-1").lower()
                if name in SECURITY_HEADERS and name in seen:
                    await reject(400, "invalid_request", "Duplicate security header.")
                    return
                seen.add(name)
        if origin_rejected:
            await reject(403, "origin_rejected", "请从研究工作台发起操作。")
            return
        try:
            await self.app(scope, upstream_receive, safe_send)
        except Exception as exc:
            # Never format the exception, traceback, URL, query, body or headers.
            LOG.error("Workbench request failed (%s)", type(exc).__name__)
            if not started:
                await reject(503, "service_unavailable", "研究服务暂不可用，请稍后重试。")
