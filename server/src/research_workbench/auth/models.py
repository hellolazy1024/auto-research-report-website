"""Identity and policy values shared with the private research module."""

import re
from dataclasses import asdict, dataclass, field
from urllib.parse import unquote, urlsplit

from fastapi import HTTPException

LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\Z")
SECRET = re.compile(r"[A-Za-z0-9_-]{43}\Z")


class AuthError(HTTPException):
    """Only fixed, safe messages may cross the HTTP boundary."""

    def __init__(self, status_code, code, message, *, headers=None, **safe_fields):
        headers = {key.lower(): value for key, value in (headers or {}).items()}
        cache = headers.pop("cache-control", "")
        vary = headers.pop("vary", "")
        headers["Cache-Control"] = ", ".join(filter(None, (cache, "no-store")))
        headers["Vary"] = ", ".join(filter(None, (vary, "Cookie")))
        super().__init__(
            status_code,
            {"code": code, "message": message, **safe_fields},
            headers=headers,
        )


@dataclass(frozen=True)
class GitHubIdentity:
    github_id: int
    github_login: str

    def __post_init__(self):
        if type(self.github_id) is not int or not 0 < self.github_id < 2**63:
            raise ValueError("invalid GitHub identity")
        if not isinstance(self.github_login, str) or not LOGIN.fullmatch(self.github_login):
            raise ValueError("invalid GitHub identity")

    def public(self):
        return asdict(self)


@dataclass(frozen=True)
class CurrentMember:
    user_id: str
    github_id: int | None
    github_login: str | None
    is_admin: bool
    status: str
    daily_generation_limit: int
    active_job_limit: int
    auth_provider: str = "github"
    username: str = ""
    display_name: str = ""
    role: str = "researcher"
    authz_version: int = 1
    _authz_fields: bool = field(default=False, repr=False, compare=False, kw_only=True)
    local_file_bytes_limit: int = field(default=200 * 1048576, kw_only=True)
    local_file_count_limit: int = field(default=100, kw_only=True)

    def __post_init__(self):
        # Preserve positional legacy construction, including is_admin=True.
        if not self._authz_fields and self.is_admin and self.role == "researcher":
            object.__setattr__(self, "role", "admin")

    @property
    def auth_kind(self) -> str:
        return self.auth_provider

    def public(self, *, include_local_file_limits=False):
        result = asdict(self)
        if not include_local_file_limits:
            result.pop("local_file_bytes_limit")
            result.pop("local_file_count_limit")
        if not result.pop("_authz_fields"):
            # Legacy session/member responses have an exact, established key set.
            result.pop("role")
            result.pop("authz_version")
        result["auth_kind"] = self.auth_provider
        if self.auth_provider == "local":
            result.update(github_id=None, github_login=None)
        result["username"] = (
            (self.github_login or "") if self.auth_provider == "github" else self.username
        )
        result["display_name"] = (
            (self.github_login or "")
            if self.auth_provider == "github"
            else (self.display_name or result["username"])
        )
        return result


@dataclass(frozen=True)
class AuthConfig:
    workbench_origin: str
    github_client_id: str = ""
    github_client_secret: str = field(default="", repr=False)
    bootstrap_github_id: int | None = None
    development_http: bool = False
    session_absolute_seconds: int = 7 * 86400
    session_idle_seconds: int = 86400
    oauth_seconds: int = 600
    invitation_seconds: int = 300
    notice_seconds: int = 120
    default_daily_generation_limit: int = 5
    default_active_job_limit: int = 1
    login_return_path: str = "/research"

    session_touch_interval_seconds: int = 120
    rate_limit_window_seconds: int = 60
    rate_limit_max_keys: int = 4096
    oauth_login_rate_limit: int = 30
    oauth_callback_rate_limit: int = 60
    oauth_invalid_callback_rate_limit: int = 20
    admin_resolve_rate_limit: int = 30
    local_login_username_rate_limit: int = 5
    local_login_window_seconds: int = 300
    local_register_rate_limit: int = 10
    local_login_ip_rate_limit: int = 20
    local_login_account_rate_limit: int = 10
    local_login_max_failures: int = 5
    local_login_lockout_seconds: int = 300
    trusted_proxy_client_ip_header: str = ""
    local_only: bool = False
    read_only_user_ids: frozenset[str] = frozenset()

    def __post_init__(self):
        if type(self.local_only) is not bool or (self.local_only and not self.development_http):
            raise ValueError("local-only authentication requires loopback development HTTP")
        if not isinstance(self.read_only_user_ids, frozenset) or any(
            not isinstance(value, str)
            or not value
            or len(value) > 128
            or any(c.isspace() or ord(c) < 32 for c in value)
            for value in self.read_only_user_ids
        ):
            raise ValueError("invalid read-only user IDs")
        header = self.trusted_proxy_client_ip_header
        if not isinstance(header, str) or header.lower() not in {
            "",
            "cf-connecting-ip",
            "x-forwarded-for",
        }:
            raise ValueError("invalid trusted proxy client IP header")
        object.__setattr__(self, "trusted_proxy_client_ip_header", header.lower())
        if (
            type(self.session_touch_interval_seconds) is not int
            or self.session_touch_interval_seconds < 0
        ):
            raise ValueError("invalid session touch interval")
        for value in (
            self.rate_limit_window_seconds,
            self.rate_limit_max_keys,
            self.oauth_login_rate_limit,
            self.oauth_callback_rate_limit,
            self.oauth_invalid_callback_rate_limit,
            self.admin_resolve_rate_limit,
            self.local_login_username_rate_limit,
            self.local_login_window_seconds,
            self.local_register_rate_limit,
            self.local_login_ip_rate_limit,
            self.local_login_account_rate_limit,
            self.local_login_max_failures,
            self.local_login_lockout_seconds,
        ):
            if type(value) is not int or value <= 0:
                raise ValueError("rate limits must be positive integers")
        parsed = urlsplit(self.workbench_origin)
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or self.workbench_origin != f"{parsed.scheme}://{parsed.netloc}"
            or any(c.isspace() or c in "*;'<>\\" for c in self.workbench_origin)
        ):
            raise ValueError("workbench_origin must be one exact origin")
        # Parsing the port also rejects malformed authorities.
        _ = parsed.port
        if self.development_http:
            if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("development HTTP is restricted to loopback")
        elif parsed.scheme != "https":
            raise ValueError("HTTPS is required")
        for value in (
            self.session_absolute_seconds,
            self.session_idle_seconds,
            self.oauth_seconds,
            self.invitation_seconds,
            self.notice_seconds,
        ):
            if type(value) is not int or value <= 0:
                raise ValueError("authentication lifetimes must be positive seconds")
        if not 0 <= self.default_daily_generation_limit <= 100000:
            raise ValueError("invalid default daily generation limit")
        if not 1 <= self.default_active_job_limit <= 100:
            raise ValueError("invalid default active job limit")
        if self.bootstrap_github_id is not None and (
            type(self.bootstrap_github_id) is not int or not 0 < self.bootstrap_github_id < 2**63
        ):
            raise ValueError("bootstrap administrator must use a stable GitHub ID")
        if safe_return_to(self.login_return_path) != self.login_return_path:
            raise ValueError("login_return_path must be a safe local path")

    @property
    def configured(self):
        return self.local_only or bool(
            self.github_client_id and self.github_client_secret and self.bootstrap_github_id
        )

    @property
    def cookie_prefix(self):
        return "workbench_" if self.development_http else "__Host-workbench_"

    @property
    def callback_url(self):
        return self.workbench_origin + "/auth/github/callback"


def safe_return_to(value, default="/research"):
    if not isinstance(value, str) or len(value) > 2048:
        return default
    decoded = value
    for _ in range(3):
        decoded = unquote(decoded)
    try:
        parsed = urlsplit(decoded)
    except ValueError:
        return default
    if (
        not value.startswith("/")
        or not decoded.startswith("/")
        or decoded.startswith("//")
        or parsed.scheme
        or parsed.netloc
        or any(ord(c) < 33 or ord(c) == 127 or c == "\\" for c in decoded)
    ):
        return default
    return value


def github_login(value):
    if value.startswith("https://github.com/"):
        parsed = urlsplit(value)
        if parsed.query or parsed.fragment:
            raise ValueError("invalid GitHub login")
        value = parsed.path.strip("/")
    if not LOGIN.fullmatch(value):
        raise ValueError("invalid GitHub login")
    return value
