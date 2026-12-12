"""Composable routes and mandatory session dependencies, without a second app."""

import asyncio
import base64
import hashlib
import ipaddress
import secrets
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from . import passwords
from .github import GitHubClient, GitHubUnavailable
from .models import SECRET, AuthError, CurrentMember, GitHubIdentity, github_login, safe_return_to
from .passwords import (
    display_name,
    validate_password,
    validate_username,
)
from .rate_limit import BoundedRateLimiter
from .security import AuthSecurityMiddleware, check_csrf, check_host, cookie, csrf_token


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Resolve(_Input):
    github_login: str = Field(min_length=1, max_length=256)

    @field_validator("github_login")
    @classmethod
    def valid_login(cls, value):
        return github_login(value)


class _Confirm(_Input):
    confirmation_token: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class _Membership(_Input):
    role: Literal["viewer", "researcher", "maintainer", "admin"] | None = None
    is_admin: bool | None = None
    status: Literal["active", "disabled"] | None = None
    daily_generation_limit: int | None = Field(default=None, ge=0, le=100000)
    active_job_limit: int | None = Field(default=None, ge=1, le=100)
    local_file_bytes_limit: int | None = Field(default=None, ge=1, lt=2**63)
    local_file_count_limit: int | None = Field(default=None, ge=1, lt=2**63)

    @field_validator("*")
    @classmethod
    def not_null(cls, value):
        if value is None:
            raise ValueError("a supplied membership value cannot be null")
        return value


class _LocalLogin(_Input):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(repr=False)

    @field_validator("password")
    @classmethod
    def valid_password(cls, value):
        return validate_password(value, minimum=1, maximum=256)


class _LocalRegister(_Input):
    username: str
    password: str = Field(repr=False)
    displayName: str | None = None

    @field_validator("username")
    @classmethod
    def valid_username(cls, value):
        return validate_username(value)

    @field_validator("password")
    @classmethod
    def valid_password(cls, value):
        return validate_password(value)

    @field_validator("displayName")
    @classmethod
    def valid_display_name(cls, value):
        return display_name(value, "")


async def _body(request, model, *, local=False):
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        raise AuthError(415, "json_required", "请使用 JSON 提交。")
    data = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(data) + len(chunk) > 4096:
                    raise AuthError(413, "input_too_large", "请求内容过长。")
                data.extend(chunk)
    except TimeoutError:
        raise AuthError(408, "input_timeout", "提交超时，请重试。") from None
    try:
        return model.model_validate_json(data)
    except ValidationError:
        if local:
            raise AuthError(400, "invalid_input", "提交内容无效，请核对后重试。") from None
        # Default validation responses can echo secrets or arbitrary supplied text.
        raise AuthError(422, "input_invalid", "提交内容无效，请核对后重试。") from None


def _service(request):
    service = getattr(request.app.state, "workbench_auth", None)
    if not isinstance(service, AuthService):
        raise AuthError(503, "auth_unavailable", "登录服务尚未配置完成，请联系管理员。")
    return service


def require_member(request: Request) -> CurrentMember:
    """Use on EVERY research read/download/write; unsafe requests also check CSRF."""
    member, _, token = _service(request).authenticate_request(request)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        check_csrf(request, _service(request).config, token)
    return member


def require_admin(request: Request) -> CurrentMember:
    member = require_member(request)
    if not member.is_admin:
        raise AuthError(403, "admin_required", "此操作需要管理员权限。")
    return member


def require_role(*roles: str):
    """Restrict an authenticated member; there is no implicit role hierarchy."""
    valid = {"viewer", "researcher", "maintainer", "admin"}
    if not roles or any(not isinstance(role, str) or role not in valid for role in roles):
        raise ValueError("at least one valid member role is required")
    allowed_roles = frozenset(roles)

    def dependency(member: CurrentMember = Depends(require_member)) -> CurrentMember:
        if member.role not in allowed_roles:
            raise AuthError(403, "forbidden", "当前角色无权执行此操作。")
        return member

    return dependency


def require_agent_member(request: Request) -> CurrentMember:
    """Admitted viewers may read/export/delete their own Agent data.

    Turn creation and content writes must additionally require a writing role.
    """
    member = require_member(request)
    if member.role not in {"viewer", "researcher", "maintainer", "admin"}:
        raise AuthError(403, "forbidden", "当前角色无权访问个人 Agent。")
    return member


class AuthService:
    def __init__(self, config, store, github=None):
        self.config = config
        self.store = store
        self.github = github if github is not None else GitHubClient(config)
        # Each process permits at most ten full per-key windows across rotating keys.
        self._rate_limits = {
            name: BoundedRateLimiter(
                limit,
                config.rate_limit_window_seconds,
                max_keys=config.rate_limit_max_keys,
                global_limit=limit * 10,
                clock=self.store.clock,
            )
            for name, limit in (
                ("login", config.oauth_login_rate_limit),
                ("callback", config.oauth_callback_rate_limit),
                ("invalid_callback", config.oauth_invalid_callback_rate_limit),
                ("resolve", config.admin_resolve_rate_limit),
                ("local_register", config.local_register_rate_limit),
                ("local_login_ip", config.local_login_ip_rate_limit),
                ("local_login_account", config.local_login_account_rate_limit),
            )
        }
        self._local_denial_audits = BoundedRateLimiter(
            1, config.rate_limit_window_seconds, max_keys=2, clock=self.store.clock
        )
        self.initialized = False
        self.router = self._router()

    def reset_rate_limits(self):
        self._local_denial_audits.reset()
        for limiter in self._rate_limits.values():
            limiter.reset()

    def _check_rate_limit(self, name, key):
        allowed, retry_after = self._rate_limits[name].check(key)
        if not allowed:
            raise AuthError(
                429,
                "rate_limited",
                "请求过于频繁，请稍后重试。",
                headers={"Retry-After": str(retry_after)},
            )

    async def _check_local_rate_limit(self, name, key):
        try:
            self._check_rate_limit(name, key)
        except AuthError:
            action = "auth.local.register" if name == "local_register" else "auth.local.login"
            if self._local_denial_audits.check(action)[0]:
                await asyncio.to_thread(self.store.audit_local_rate_limit, action)
            raise

    def _client_key(self, request):
        peer = (request.client.host if request.client else None) or "unknown"
        try:
            address = ipaddress.ip_address(peer)
        except ValueError:
            return peer
        address = getattr(address, "ipv4_mapped", None) or address
        peer = address.compressed
        header = self.config.trusted_proxy_client_ip_header
        if not header or not address.is_loopback:
            return peer
        values = request.headers.getlist(header)
        if not values or (header == "cf-connecting-ip" and len(values) != 1):
            return peer
        # The trusted loopback proxy must overwrite CF-Connecting-IP, or append
        # its observed client to X-Forwarded-For. Earlier XFF entries are untrusted.
        candidate = values[0] if header == "cf-connecting-ip" else values[-1].split(",")[-1]
        try:
            address = ipaddress.ip_address(candidate.strip())
        except ValueError:
            return peer
        return (getattr(address, "ipv4_mapped", None) or address).compressed

    def initialize(self):
        self.store.initialize()
        if self.config.configured and not self.config.local_only:
            self.store.bootstrap_admin(self.config)
        self.initialized = True

    def install(self, app):
        """Convenience for T04; it still owns the app, startup and all research wiring."""
        self.initialize()
        app.state.workbench_auth = self
        app.include_router(self.router)
        app.add_middleware(AuthSecurityMiddleware, config=self.config)

    def ensure_available(self, request):
        if not self.initialized or not self.config.configured:
            raise AuthError(503, "auth_unavailable", "登录服务尚未配置完成，请联系管理员。")
        check_host(request, self.config)

    def _name(self, kind):
        return self.config.cookie_prefix + kind

    def _set_cookie(self, response, kind, value, seconds):
        response.set_cookie(
            self._name(kind),
            value,
            max_age=seconds,
            path="/",
            secure=not self.config.development_http,
            httponly=True,
            samesite="lax",
        )

    def _clear_cookie(self, response, kind):
        response.delete_cookie(
            self._name(kind),
            path="/",
            secure=not self.config.development_http,
            httponly=True,
            samesite="lax",
        )

    def authenticate_request(self, request, *, touch=True):
        self.ensure_available(request)
        token = cookie(request, self._name("session"))
        if token is None:
            raise AuthError(401, "authentication_required", "请使用 GitHub 登录。")
        member, expires_at = self.store.authenticate(
            token,
            self.config.session_idle_seconds,
            touch=touch,
            touch_interval_seconds=self.config.session_touch_interval_seconds,
        )
        self.check_read_only(request, member)
        return member, expires_at, token

    def check_read_only(self, request, member):
        if (
            member.user_id in self.config.read_only_user_ids
            and request.method not in {"GET", "HEAD", "OPTIONS"}
            and request.url.path not in {"/api/session/logout", "/api/session/logout-all"}
        ):
            raise AuthError(
                403, "read_only_account", "当前账号仅供浏览验收，不能修改数据或启动任务。"
            )

    async def _failure(self, request, code, return_to, login=None, *, clear_session=False):
        self._check_rate_limit("invalid_callback", self._client_key(request))
        response = RedirectResponse(
            safe_return_to(return_to, self.config.login_return_path), status_code=303
        )
        self._set_cookie(
            response,
            "notice",
            await asyncio.to_thread(self.store.notice, code, login, self.config.notice_seconds),
            self.config.notice_seconds,
        )
        self._clear_cookie(response, "oauth")
        if clear_session:
            self._clear_cookie(response, "session")
        return response

    def _local_boundary(self, request):
        self.ensure_available(request)
        if request.headers.getlist("origin") != [
            self.config.workbench_origin
        ] or "cross-site" in request.headers.getlist("sec-fetch-site"):
            raise AuthError(403, "origin_rejected", "请求来源验证未通过，请通过本站重试。")

    def _session_payload(self, member, expires_at, token, *, status_code=200):
        return JSONResponse(
            {
                "authenticated": True,
                "member": {
                    **member.public(),
                    **(
                        {"read_only": True}
                        if member.user_id in self.config.read_only_user_ids
                        else {}
                    ),
                },
                "csrf_token": csrf_token(token),
                "expires_at": datetime.fromtimestamp(expires_at, timezone.utc)
                .isoformat()
                .replace("+00:00", "Z"),
            },
            status_code=status_code,
            headers={"Cache-Control": "no-store", "Vary": "Cookie"},
        )

    async def _local_response(self, token, *, status_code=200):
        member, expires_at = await asyncio.to_thread(
            self.store.authenticate, token, self.config.session_idle_seconds, touch=False
        )
        response = self._session_payload(member, expires_at, token, status_code=status_code)
        self._set_cookie(response, "session", token, self.config.session_absolute_seconds)
        self._clear_cookie(response, "oauth")
        self._clear_cookie(response, "notice")
        return response

    def _router(self):
        router = APIRouter(include_in_schema=False)

        @router.get("/auth/github/login")
        async def login(request: Request):
            self.ensure_available(request)
            if self.config.local_only:
                raise AuthError(403, "local_only", "此本地验收环境仅支持本地账号登录。")
            self._check_rate_limit("login", self._client_key(request))
            state, binding, verifier = (secrets.token_urlsafe(32) for _ in range(3))
            destination = request.query_params.get("return_to")
            if "return_to" not in request.query_params:
                next_path = request.query_params.get("next", "")
                if next_path.startswith("/#"):
                    destination = next_path
                elif (
                    next_path.startswith("/")
                    and not next_path.startswith("//")
                    and "#" not in next_path
                ):
                    destination = "/#" + next_path
            return_to = safe_return_to(destination, self.config.login_return_path)
            await asyncio.to_thread(
                self.store.begin_oauth,
                state,
                binding,
                verifier,
                return_to,
                self.config.oauth_seconds,
            )
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
                .decode("ascii")
                .rstrip("=")
            )
            response = RedirectResponse(
                self.github.authorization_url(state, challenge), status_code=302
            )
            self._set_cookie(response, "oauth", binding, self.config.oauth_seconds)
            self._clear_cookie(response, "notice")
            return response

        @router.get("/auth/github/callback")
        async def callback(request: Request):
            self.ensure_available(request)
            self._check_rate_limit("callback", self._client_key(request))
            return_to = self.config.login_return_path
            previous = cookie(request, self._name("session"))
            binding = cookie(request, self._name("oauth"))
            states = request.query_params.getlist("state")
            if not binding and previous:
                # An unsolicited navigation must not change an existing browser session.
                return RedirectResponse(
                    safe_return_to(return_to, self.config.login_return_path), status_code=303
                )
            if not binding or len(states) != 1 or not SECRET.fullmatch(states[0]):
                return await self._failure(request, "oauth_failed", return_to)
            try:
                verifier, return_to = await asyncio.to_thread(
                    self.store.consume_oauth, states[0], binding
                )
            except AuthError as error:
                return await self._failure(request, error.detail["code"], return_to)
            codes = request.query_params.getlist("code")
            if (
                request.query_params.getlist("error")
                or len(codes) != 1
                or not 1 <= len(codes[0]) <= 1024
                or not codes[0].isascii()
                or any(ord(c) < 33 or ord(c) > 126 for c in codes[0])
            ):
                return await self._failure(request, "oauth_failed", return_to)
            try:
                identity = await self.github.identity_from_code(codes[0], verifier)
                if not isinstance(identity, GitHubIdentity):
                    raise GitHubUnavailable()
            except GitHubUnavailable:
                return await self._failure(request, "github_unavailable", return_to)
            try:
                token = await asyncio.to_thread(
                    self.store.create_session,
                    identity,
                    self.config.session_absolute_seconds,
                    previous_token=previous,
                )
            except AuthError as error:
                return await self._failure(
                    request,
                    error.detail["code"],
                    return_to,
                    error.detail.get("github_login"),
                    clear_session=True,
                )
            response = RedirectResponse(return_to, status_code=303)
            self._set_cookie(response, "session", token, self.config.session_absolute_seconds)
            self._clear_cookie(response, "oauth")
            self._clear_cookie(response, "notice")
            return response

        @router.get("/auth/session")
        @router.get("/api/session")
        async def session(request: Request):
            self.ensure_available(request)
            notice = cookie(request, self._name("notice"))
            if notice:
                value = await asyncio.to_thread(self.store.consume_notice, notice)
                if value:
                    code, login = value
                    messages = {
                        "oauth_failed": (401, "本次登录未完成，请重新登录。"),
                        "github_unavailable": (503, "GitHub 登录暂不可用，请稍后重试。"),
                        "member_not_allowed": (403, "尚未开通研究权限，请联系管理员。"),
                        "member_disabled": (403, "账号已停用，请联系管理员。"),
                    }
                    status, message = messages[code]
                    detail = {"code": code, "message": message}
                    if login:
                        detail["github_login"] = login
                    response = JSONResponse({"detail": detail}, status_code=status)
                    self._clear_cookie(response, "notice")
                    return response
            member, expires_at, token = await asyncio.to_thread(self.authenticate_request, request)
            return self._session_payload(member, expires_at, token)

        @router.get("/auth/me")
        async def me(request: Request):
            member, expires_at, token = await asyncio.to_thread(
                self.authenticate_request, request, touch=False
            )
            return self._session_payload(member, expires_at, token)

        @router.post("/auth/local/register", status_code=201)
        async def register(request: Request):
            self._local_boundary(request)
            if self.config.local_only:
                raise AuthError(403, "registration_disabled", "本地验收账号由负责人创建。")
            await self._check_local_rate_limit("local_register", self._client_key(request))
            body = await _body(request, _LocalRegister, local=True)
            encoded = await asyncio.to_thread(passwords.hash_user_password, body.password)
            token = await asyncio.to_thread(
                self.store.register_local,
                body.username,
                encoded,
                display_name(body.displayName, body.username),
                self.config,
                previous_token=cookie(request, self._name("session")),
            )
            return await self._local_response(token, status_code=201)

        @router.post("/auth/local/login")
        async def local_login(request: Request):
            self._local_boundary(request)
            await self._check_local_rate_limit("local_login_ip", self._client_key(request))
            body = await _body(request, _LocalLogin, local=True)
            await self._check_local_rate_limit(
                "local_login_account", passwords.normalize_local_username(body.username)
            )
            credential = await asyncio.to_thread(self.store.local_credential, body.username)
            valid = await asyncio.to_thread(
                passwords.verify_password,
                body.password,
                credential[1] if credential else passwords.DUMMY_PASSWORD_HASH,
            )
            try:
                token = await asyncio.to_thread(
                    self.store.finish_local_login,
                    credential,
                    valid,
                    self.config,
                    previous_token=cookie(request, self._name("session")),
                )
            except AuthError as error:
                if error.detail["code"] != "member_disabled":
                    raise
                response = JSONResponse(
                    {"detail": error.detail}, status_code=error.status_code, headers=error.headers
                )
                self._clear_cookie(response, "session")
                return response
            return await self._local_response(token)

        @router.post("/api/session/logout", status_code=204)
        async def logout(request: Request, member: CurrentMember = Depends(require_member)):
            await asyncio.to_thread(self.store.revoke, cookie(request, self._name("session")))
            response = Response(status_code=204)
            self._clear_cookie(response, "session")
            return response

        @router.post("/api/session/logout-all", status_code=204)
        async def logout_all(request: Request, member: CurrentMember = Depends(require_member)):
            await asyncio.to_thread(
                self.store.revoke, cookie(request, self._name("session")), all_sessions=True
            )
            response = Response(status_code=204)
            self._clear_cookie(response, "session")
            return response

        @router.get("/api/admin/agent/metrics")
        def agent_metrics(member: CurrentMember = Depends(require_admin)):
            from ..agent_storage.control_schema import ControlPlaneStore

            with self.store.connection() as connection:
                exists = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='wb_runtime_meta'"
                ).fetchone()
                versions = (
                    connection.execute(
                        "SELECT value FROM wb_runtime_meta WHERE key='workbench_schema_version'"
                    ).fetchall()
                    if exists
                    else []
                )
            if not versions:
                return {"unconfigured": True}
            if versions != [("4",)]:
                raise AuthError(503, "auth_unavailable", "服务尚未配置完成，请联系管理员。")
            control = ControlPlaneStore(self.store.database_path, clock=self.store.clock)
            return control.get_admin_agent_metrics()

        @router.get("/api/admin/members")
        async def members(
            member: CurrentMember = Depends(require_admin),
            limit: int = Query(100, ge=1, le=100),
            offset: int = Query(0, ge=0, le=1000000),
        ):
            return await asyncio.to_thread(
                self.store.list_members, member.user_id, limit=limit, offset=offset
            )

        @router.post("/api/admin/members/resolve")
        async def resolve(request: Request, member: CurrentMember = Depends(require_admin)):
            self._check_rate_limit("resolve", member.user_id)
            body = await _body(request, _Resolve)
            try:
                identity = await self.github.resolve_identity(body.github_login)
                if not isinstance(identity, GitHubIdentity):
                    raise GitHubUnavailable()
            except GitHubUnavailable:
                raise AuthError(
                    503, "github_unavailable", "GitHub 身份查询失败，请稍后重试。"
                ) from None
            token = await asyncio.to_thread(
                self.store.invitation,
                member.user_id,
                identity,
                self.config.invitation_seconds,
                actor_authz_version=member.authz_version,
            )
            return {
                "identity": identity.public(),
                "confirmation_token": token,
                "expires_in": self.config.invitation_seconds,
            }

        @router.post("/api/admin/members")
        async def admit(request: Request, member: CurrentMember = Depends(require_admin)):
            body = await _body(request, _Confirm)
            return {
                "member": (
                    await asyncio.to_thread(
                        self.store.admit,
                        member.user_id,
                        body.confirmation_token,
                        self.config,
                        actor_authz_version=member.authz_version,
                    )
                ).public()
            }

        @router.patch("/api/admin/members/{user_id}")
        async def update(
            user_id: str, request: Request, member: CurrentMember = Depends(require_admin)
        ):
            body = await _body(request, _Membership)
            changes = body.model_dump(exclude_unset=True)
            if not changes:
                raise AuthError(422, "input_invalid", "请选择需要修改的资格或额度。")
            return {
                "member": (
                    await asyncio.to_thread(
                        self.store.update_member,
                        member.user_id,
                        user_id,
                        changes,
                        actor_authz_version=member.authz_version,
                    )
                ).public(include_local_file_limits=True)
            }

        return router
