"""Explicit configuration for the same-origin private research service."""

import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .agent_runtime.answer_llm import AnswerLLMConfig
from .agent_runtime.memory_extraction import MemoryExtractionConfig
from .archive_contract import ARTIFACT_DIRECTORY, ONLINE_REPORT_DAYS
from .engine_protocol import EngineConfig
from .local_files.config import LocalFilesConfig
from .retrieval.systemone_client import (
    DEFAULT_SYSTEMONE_ENDPOINT,
    SystemOneConfig,
    SystemOneError,
)
from .retrieval.transport_security import (
    SecretValue,
    bounded_integer,
    flag,
    positive_seconds,
    validate_endpoint,
)
from .runner import read_private_file
from .site_budget import SiteBudgetConfig, usd_to_nusd


def absolute_path(value, label):
    if not value or not Path(value).is_absolute():
        raise ValueError(f"{label} requires an explicit absolute path")
    path = Path(value)
    if ".." in path.parts or any(item.is_symlink() for item in (path, *path.parents)):
        raise ValueError(f"{label} must not traverse symbolic links")
    if path == Path(path.anchor) or path == Path.home():
        raise ValueError(f"{label} must name a dedicated directory")
    return path.resolve()


def integer(value, label, minimum, maximum):
    try:
        result = int(value)
    except (ValueError, TypeError):
        raise ValueError(f"{label} must be an integer") from None
    if not minimum <= result <= maximum:
        raise ValueError(f"{label} is outside the supported range")
    return result


@dataclass(frozen=True)
class AgentConfig:
    enabled: bool = True
    heartbeat_seconds: float = 15.0
    disconnect_grace_seconds: float = 15.0
    outbox_poll_interval_seconds: float = 2.0
    outbox_max_retries: int = 5
    tree_cache_max_bytes: int = 512 * 1024 * 1024
    tree_cache_max_entries: int = 64
    seed_default_quotas: bool = True
    default_turn_limit: int = 100
    default_token_limit: int = 1_000_000
    default_usd_limit: str = "5"
    default_execution_limit: int = 1
    default_stream_limit: int = 2
    default_burst_60s_limit: int = 30

    def quota_defaults(self):
        from .agent_storage.control_schema import AgentQuotaDefaults

        return AgentQuotaDefaults(
            self.default_turn_limit,
            self.default_token_limit,
            usd_to_nusd(self.default_usd_limit),
            self.default_execution_limit,
            self.default_stream_limit,
            self.default_burst_60s_limit,
        )

    def __post_init__(self):
        usd_to_nusd(self.default_usd_limit)
        for name in (
            "default_turn_limit",
            "default_token_limit",
            "default_execution_limit",
            "default_stream_limit",
            "default_burst_60s_limit",
        ):
            minimum = 0 if name in {"default_turn_limit", "default_token_limit"} else 1
            object.__setattr__(self, name, bounded_integer(getattr(self, name), minimum, 10**15))
        for name in ("enabled", "seed_default_quotas"):
            if type(getattr(self, name)) is not bool:
                raise ValueError("invalid agent flag")
        for name in (
            "heartbeat_seconds",
            "disconnect_grace_seconds",
            "outbox_poll_interval_seconds",
        ):
            object.__setattr__(self, name, positive_seconds(getattr(self, name)))
        for name, lo, hi in (
            ("outbox_max_retries", 1, 100),
            ("tree_cache_max_bytes", 1024, 512 * 1024 * 1024),
            ("tree_cache_max_entries", 1, 10000),
        ):
            object.__setattr__(self, name, bounded_integer(getattr(self, name), lo, hi))


@dataclass(frozen=True)
class SystemOneSettings:
    api_key: SecretValue | str = field(default="", repr=False)
    endpoint: str = field(default=DEFAULT_SYSTEMONE_ENDPOINT, repr=False)
    model: str = field(default="jev-1.14", repr=False)
    proxy: str | None = field(default=None, repr=False)
    timeout_seconds: float = 20.0
    strict_zdr: bool = True
    enabled: bool = True

    def __post_init__(self):
        if type(self.enabled) is not bool:
            raise ValueError("invalid SystemOne flag")
        key = self.api_key if isinstance(self.api_key, SecretValue) else SecretValue(self.api_key)
        if key and (len(key.value) > 8192 or any(not 33 <= ord(c) <= 126 for c in key.value)):
            raise ValueError("invalid SystemOne credential")
        object.__setattr__(self, "api_key", key)
        object.__setattr__(self, "timeout_seconds", positive_seconds(self.timeout_seconds))
        try:
            self.client_config()
        except SystemOneError:
            raise ValueError("invalid SystemOne configuration") from None

    @property
    def configured(self):
        return self.enabled and bool(self.api_key)

    def client_config(self):
        return SystemOneConfig(
            endpoint=self.endpoint,
            model=self.model,
            proxy=self.proxy,
            timeout=self.timeout_seconds,
            total_timeout=self.timeout_seconds,
            strict_zdr=self.strict_zdr,
            allow_non_zdr_models=not self.strict_zdr,
        )


def read_notes_secrets(path):
    try:
        return parse_notes_secrets(read_private_file(path, max_bytes=262_144).decode("utf-8"))
    except (ValueError, UnicodeError):
        raise ValueError("invalid private notes secret file") from None


def parse_notes_secrets(value):
    # Track 3 EnvOrFileIntegrationSecretResolver._parse contract, with a flat
    # return shape for the pre-merge resolver. Never include credentials in errors.
    def identifier(item):
        return (
            isinstance(item, str)
            and 0 < len(item) <= 200
            and not any(c.isspace() or unicodedata.category(c).startswith("C") for c in item)
        )

    def pairs(items):
        result = {}
        for key, child in items:
            if key in result:
                raise ValueError
            result[key] = child
        return result

    def invalid_constant(_):
        raise ValueError

    try:
        if not isinstance(value, str):
            raise ValueError
        data = json.loads(value, object_pairs_hook=pairs, parse_constant=invalid_constant)
        if not isinstance(data, dict):
            raise ValueError
        if "integrations" in data:
            if set(data) != {"integrations"}:
                raise ValueError
            data = data["integrations"]
        if not isinstance(data, dict):
            raise ValueError
        normalized = {}
        for integration, entry in data.items():
            if not identifier(integration) or not isinstance(entry, dict) or not entry:
                raise ValueError
            structured = "keys" in entry
            if structured and (
                not entry.keys() <= {"keys", "active_key_id"} or not isinstance(entry["keys"], dict)
            ):
                raise ValueError
            keys = entry["keys"] if structured else entry
            for key, secret in keys.items():
                if (
                    not identifier(key)
                    or not isinstance(secret, str)
                    or len(secret.encode("utf-8")) < 16
                ):
                    raise ValueError
            if structured and "active_key_id" in entry and not identifier(entry["active_key_id"]):
                raise ValueError
            normalized[integration] = keys
        return normalized
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise ValueError("invalid notes secret configuration") from None


@dataclass(frozen=True)
class NotesConfig:
    secret_file: Path | str | None = field(default=None, repr=False)
    hmac_secrets: SecretValue | str = field(default="", repr=False)
    pull_enabled: bool = False
    pull_providers_json: str | None = field(default=None, repr=False)
    pull_base_url: str | None = field(default=None, repr=False)
    pull_source_app: str | None = field(default=None, repr=False)
    pull_interval_seconds: float = 300.0
    pull_timeout_seconds: float = 15.0
    pull_batch_limit: int = 100
    pull_key_id: str | None = field(default=None, repr=False)

    def __post_init__(self):
        if type(self.pull_enabled) is not bool:
            raise ValueError("invalid notes pull flag")
        secret = (
            self.hmac_secrets
            if isinstance(self.hmac_secrets, SecretValue)
            else SecretValue(self.hmac_secrets)
        )
        object.__setattr__(self, "hmac_secrets", secret)
        if secret:
            parse_notes_secrets(secret.value)
        if self.secret_file is not None:
            read_notes_secrets(self.secret_file)
            object.__setattr__(self, "secret_file", Path(self.secret_file))
        if self.pull_base_url is not None:
            validate_endpoint(self.pull_base_url)
        if self.pull_providers_json is not None:
            try:
                if (
                    not isinstance(self.pull_providers_json, str)
                    or len(self.pull_providers_json) > 8192
                ):
                    raise ValueError
                json.loads(self.pull_providers_json)
            except (ValueError, TypeError, RecursionError):
                raise ValueError("invalid notes pull provider configuration") from None
        for name in ("pull_source_app", "pull_key_id"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value)
            ):
                raise ValueError("invalid notes pull identity")
        for name in ("pull_interval_seconds", "pull_timeout_seconds"):
            object.__setattr__(self, name, positive_seconds(getattr(self, name)))
        object.__setattr__(self, "pull_batch_limit", bounded_integer(self.pull_batch_limit, 1, 100))
        if self.pull_timeout_seconds > 120.0:
            raise ValueError("invalid notes pull timeout")
        if self.pull_enabled and not (
            self.configured
            and (
                self.pull_providers_json
                or self.pull_base_url
                and self.pull_source_app
                and self.pull_key_id
            )
        ):
            raise ValueError("notes pull requires endpoint, source, key and secret configuration")

    @property
    def configured(self):
        return bool(self.secret_file or self.hmac_secrets)


@dataclass(frozen=True)
class ColdRetentionConfig:
    enabled: bool = True
    interval_seconds: float = 3600.0
    inactive_days: int = 180
    max_owners_per_tick: int = 64

    def __post_init__(self):
        if type(self.enabled) is not bool:
            raise ValueError("invalid cold retention flag")
        object.__setattr__(self, "interval_seconds", positive_seconds(self.interval_seconds))
        object.__setattr__(self, "inactive_days", bounded_integer(self.inactive_days, 1, 3650))
        object.__setattr__(
            self, "max_owners_per_tick", bounded_integer(self.max_owners_per_tick, 1, 10000)
        )


def _section(env, cls, prefix, *, flags=(), numbers=(), integers=(), aliases=None, names=None):
    values = {}
    for item in cls.__dataclass_fields__.values():
        if names is not None and item.name not in names:
            continue
        key = (aliases or {}).get(item.name, prefix + item.name.upper())
        if key not in env:
            continue
        value = env[key]
        if item.name in flags:
            value = flag(value)
        elif item.name in numbers:
            value = positive_seconds(value)
        elif item.name in integers:
            value = bounded_integer(value, 0, 2**63 - 1)
        elif value == "" and item.default is None:
            value = None
        values[item.name] = value
    return cls(**values)


@dataclass(frozen=True)
class FeedbackCycleConfig:
    enabled: bool = False
    reviewer_id: str = ""
    first_due: str = ""
    name: str = "feedback-preassessment"
    interval_days: int = 7
    poll_seconds: float = 300.0
    max_jobs: int = 3
    collect_limit: int = 50

    def __post_init__(self):
        if type(self.enabled) is not bool or not isinstance(self.reviewer_id, str):
            raise ValueError("Invalid feedback cycle identity")
        if type(self.interval_days) is not int or self.interval_days not in (7, 14):
            raise ValueError("Feedback cycles must be weekly or fortnightly")
        object.__setattr__(self, "poll_seconds", positive_seconds(self.poll_seconds))
        if not 30 <= self.poll_seconds <= 3600:
            raise ValueError("Feedback poll interval must be between 30 and 3600 seconds")
        for value, high in ((self.max_jobs, 20), (self.collect_limit, 100)):
            if type(value) is not int or not 1 <= value <= high:
                raise ValueError("Invalid feedback tick limit")
        if self.enabled:
            if not self.reviewer_id.strip() or self.reviewer_id != self.reviewer_id.strip():
                raise ValueError("An explicit feedback reviewer is required")
            self.schedule()

    def schedule(self):
        from datetime import datetime

        from .feedback_cycle import FeedbackSchedule

        return FeedbackSchedule(
            self.name, datetime.fromisoformat(self.first_due), self.interval_days
        )


@dataclass(frozen=True)
class WorkbenchConfig:
    origin: str
    data_dir: Path
    web_dir: Path | None = None
    revocation_dir: Path | None = None
    allow_loopback_http: bool = False
    report_days: int = ONLINE_REPORT_DAYS
    study_days: int = 180
    global_active_limit: int = 10
    minimum_free_bytes: int = 256 * 1024 * 1024
    maintenance: bool = False
    audit_days: int = 90
    engine: EngineConfig | None = None
    artifact_root: Path | None = None
    reports_dir: Path | None = None
    research_strict_artifact_verification: bool = False
    site_budget: SiteBudgetConfig = field(default_factory=SiteBudgetConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    systemone: SystemOneSettings = field(default_factory=SystemOneSettings)
    answer_llm: AnswerLLMConfig = field(default_factory=AnswerLLMConfig)
    memory_extraction: MemoryExtractionConfig = field(default_factory=MemoryExtractionConfig)
    notes: NotesConfig = field(default_factory=NotesConfig)
    local_files: LocalFilesConfig = field(default_factory=LocalFilesConfig)
    cold_retention: ColdRetentionConfig = field(default_factory=ColdRetentionConfig)
    chat_socket: Path | None = None
    feedback_reviewer_ids: frozenset[str] = frozenset()
    feedback_cycle: FeedbackCycleConfig = field(default_factory=FeedbackCycleConfig)

    def __post_init__(self):
        if self.feedback_cycle.enabled and (
            not self.agent.enabled
            or self.feedback_cycle.reviewer_id not in self.feedback_reviewer_ids
        ):
            raise ValueError("Feedback automation requires the agent and an authorized reviewer")
        if type(self.research_strict_artifact_verification) is not bool:
            raise ValueError("invalid artifact verification policy")
        parsed = urlsplit(self.origin)
        try:
            parsed.port
        except ValueError:
            raise ValueError("WORKBENCH_ORIGIN has an invalid port") from None
        local_http = (
            self.allow_loopback_http
            and parsed.scheme == "http"
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        )
        if (
            not parsed.hostname
            or parsed.scheme != "https"
            and not local_http
            or self.origin != f"{parsed.scheme}://{parsed.netloc}"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.hostname.endswith(".trycloudflare.com")
            or any(c.isspace() or c in "*;'<>\\" for c in self.origin)
        ):
            raise ValueError("WORKBENCH_ORIGIN must be one fixed HTTPS origin")
        object.__setattr__(self, "data_dir", absolute_path(self.data_dir, "WORKBENCH_DATA_DIR"))
        if self.chat_socket is not None:
            object.__setattr__(
                self, "chat_socket", absolute_path(self.chat_socket, "WORKBENCH_CHAT_SOCKET")
            )
        object.__setattr__(
            self,
            "revocation_dir",
            absolute_path(
                self.revocation_dir or self.data_dir / "revocations", "WORKBENCH_REVOCATION_DIR"
            ),
        )
        artifacts = absolute_path(
            self.artifact_root or self.data_dir / ARTIFACT_DIRECTORY, "WORKBENCH_ARTIFACT_ROOT"
        )
        if (
            artifacts == self.data_dir
            or self.data_dir.is_relative_to(artifacts)
            or artifacts.is_relative_to(self.revocation_dir)
            or self.revocation_dir.is_relative_to(artifacts)
        ):
            raise ValueError("report artifacts require a separate private directory")
        object.__setattr__(self, "artifact_root", artifacts)
        if self.web_dir is not None:
            website = absolute_path(self.web_dir, "WORKBENCH_WEB_DIR")
            if self.data_dir.is_relative_to(website) or self.revocation_dir.is_relative_to(website):
                raise ValueError("private data must be outside the static web directory")
            if artifacts.is_relative_to(website) or website.is_relative_to(artifacts):
                raise ValueError("private report artifacts must be outside the static website")
            object.__setattr__(self, "web_dir", website)
        if self.reports_dir is not None:
            reports = absolute_path(self.reports_dir, "WORKBENCH_REPORTS_DIR")
            for other in (self.data_dir, self.revocation_dir, self.artifact_root, self.web_dir):
                if other is not None and (
                    reports.is_relative_to(other) or other.is_relative_to(reports)
                ):
                    raise ValueError("live reports require a separate directory")
            object.__setattr__(self, "reports_dir", reports)
        for name, lo, hi in (
            ("report_days", 1, 3650),
            ("study_days", 1, 3650),
            ("global_active_limit", 1, 10000),
            ("minimum_free_bytes", 0, 10**15),
            ("audit_days", 1, 3650),
        ):
            object.__setattr__(self, name, integer(getattr(self, name), name, lo, hi))
        if self.report_days != ONLINE_REPORT_DAYS:
            raise ValueError("online report policy is fixed at thirty days")

    @property
    def database(self):
        return self.data_dir / "workbench.sqlite3"

    @property
    def host(self):
        return urlsplit(self.origin).netloc.lower()

    @classmethod
    def from_env(cls, environment=None):
        env = os.environ if environment is None else environment
        systemone_key = env.get("WORKBENCH_SYSTEMONE_API_KEY") or (
            env.get("OPENCODE_GO_API_KEY", "")
            if env.get("WORKBENCH_SYSTEMONE_ENABLED") != "0"
            else ""
        )
        flags = {}
        for key in ("WORKBENCH_ALLOW_LOOPBACK_HTTP", "WORKBENCH_MAINTENANCE"):
            value = env.get(key, "0")
            if value not in {"0", "1"}:
                raise ValueError(f"{key} must be 0 or 1")
            flags[key] = value == "1"
        return cls(
            memory_extraction=_section(
                env, MemoryExtractionConfig, "WORKBENCH_MEMORY_EXTRACTION_", flags=("enabled",)
            ),
            site_budget=_section(env, SiteBudgetConfig, "WORKBENCH_SITE_"),
            agent=_section(
                env, AgentConfig, "WORKBENCH_AGENT_", flags=("enabled", "seed_default_quotas")
            ),
            systemone=_section(
                dict(
                    env,
                    WORKBENCH_SYSTEMONE_API_KEY=systemone_key,
                    WORKBENCH_SYSTEMONE_ENABLED=env.get(
                        "WORKBENCH_SYSTEMONE_ENABLED", "1" if systemone_key else "0"
                    ),
                ),
                SystemOneSettings,
                "WORKBENCH_SYSTEMONE_",
                flags=("strict_zdr", "enabled"),
            ),
            answer_llm=_section(
                dict(
                    env,
                    WORKBENCH_ANSWER_LLM_API_KEY=env.get("WORKBENCH_ANSWER_LLM_API_KEY")
                    or env.get("OPENCODE_GO_API_KEY", ""),
                ),
                AnswerLLMConfig,
                "WORKBENCH_ANSWER_LLM_",
                flags=("strict_zdr", "allow_private_http"),
                names=(
                    "api_key",
                    "base_url",
                    "model",
                    "proxy",
                    "timeout_s",
                    "max_tokens",
                    "reasoning_effort",
                    "history_max_turns",
                    "history_max_tokens",
                    "context_window_tokens",
                    "max_request_bytes",
                    "strict_zdr",
                    "allow_private_http",
                ),
                aliases={"timeout_s": "WORKBENCH_ANSWER_LLM_TIMEOUT_SECONDS"},
            ),
            notes=_section(
                dict(
                    env,
                    WORKBENCH_NOTES_SECRET_FILE=env.get("WORKBENCH_NOTES_SECRETS_FILE")
                    or env.get("WORKBENCH_NOTES_SECRET_FILE", ""),
                    WORKBENCH_NOTES_HMAC_SECRETS=env.get("WORKBENCH_NOTES_SECRETS_JSON")
                    or env.get("WORKBENCH_NOTES_HMAC_SECRETS", ""),
                ),
                NotesConfig,
                "WORKBENCH_NOTES_",
                flags=("pull_enabled",),
            ),
            cold_retention=_section(
                env, ColdRetentionConfig, "WORKBENCH_COLD_RETENTION_", flags=("enabled",)
            ),
            research_strict_artifact_verification=flag(
                env.get("WORKBENCH_RESEARCH_STRICT_ARTIFACT_VERIFICATION", "0")
            ),
            local_files=LocalFilesConfig.from_env(env),
            origin=env.get("WORKBENCH_ORIGIN", ""),
            engine=EngineConfig.from_env(env),
            feedback_cycle=_section(
                env,
                FeedbackCycleConfig,
                "WORKBENCH_FEEDBACK_CYCLE_",
                flags=("enabled",),
                numbers=("poll_seconds",),
                integers=("interval_days", "max_jobs", "collect_limit"),
            ),
            feedback_reviewer_ids=frozenset(
                uid.strip()
                for uid in env.get("WORKBENCH_FEEDBACK_REVIEWER_IDS", "").split(",")
                if uid.strip()
            ),
            data_dir=env.get("WORKBENCH_DATA_DIR", ""),
            web_dir=env.get("WORKBENCH_WEB_DIR") or None,
            chat_socket=env.get("WORKBENCH_CHAT_SOCKET") or None,
            reports_dir=env.get("WORKBENCH_REPORTS_DIR") or None,
            revocation_dir=env.get("WORKBENCH_REVOCATION_DIR") or None,
            artifact_root=env.get("WORKBENCH_ARTIFACT_ROOT") or None,
            allow_loopback_http=flags["WORKBENCH_ALLOW_LOOPBACK_HTTP"],
            report_days=integer(env.get("WORKBENCH_REPORT_DAYS", "30"), "report_days", 1, 3650),
            study_days=integer(env.get("WORKBENCH_STUDY_DAYS", "180"), "study_days", 1, 3650),
            global_active_limit=integer(
                env.get("WORKBENCH_GLOBAL_ACTIVE_LIMIT", "10"), "global_active_limit", 1, 10000
            ),
            minimum_free_bytes=integer(
                env.get("WORKBENCH_MINIMUM_FREE_BYTES", str(256 * 1024 * 1024)),
                "minimum_free_bytes",
                0,
                10**15,
            ),
            maintenance=flags["WORKBENCH_MAINTENANCE"],
            audit_days=integer(env.get("WORKBENCH_AUDIT_DAYS", "90"), "audit_days", 1, 3650),
        )


def authentication_config(config, environment=None):
    """Map the deployment environment to the auth module's typed constructor."""
    from .auth import AuthConfig

    env = os.environ if environment is None else environment
    policy_path = config.data_dir / "read-only-users.json"
    policy = []
    if policy_path.exists() or policy_path.is_symlink():
        policy = json.loads(read_private_file(policy_path, max_bytes=65536))
        if not isinstance(policy, list) or any(not isinstance(v, str) for v in policy):
            raise ValueError("invalid read-only account policy")
    result = AuthConfig(
        workbench_origin=config.origin,
        local_only=flag(env.get("WORKBENCH_LOCAL_ONLY", "0")),
        read_only_user_ids=frozenset(policy)
        | frozenset(
            filter(
                None, (v.strip() for v in env.get("WORKBENCH_READ_ONLY_USER_IDS", "").split(","))
            )
        ),
        github_client_id=env.get("WORKBENCH_GITHUB_CLIENT_ID", ""),
        github_client_secret=env.get("WORKBENCH_GITHUB_CLIENT_SECRET", ""),
        bootstrap_github_id=None
        if flag(env.get("WORKBENCH_LOCAL_ONLY", "0"))
        else integer(env.get("WORKBENCH_BOOTSTRAP_GITHUB_ID"), "bootstrap_github_id", 1, 2**63 - 1),
        development_http=config.allow_loopback_http and config.origin.startswith("http://"),
        session_absolute_seconds=integer(
            env.get("WORKBENCH_SESSION_ABSOLUTE_SECONDS", str(7 * 86400)),
            "session_absolute_seconds",
            60,
            365 * 86400,
        ),
        session_idle_seconds=integer(
            env.get("WORKBENCH_SESSION_IDLE_SECONDS", "86400"),
            "session_idle_seconds",
            60,
            365 * 86400,
        ),
        default_daily_generation_limit=integer(
            env.get("WORKBENCH_DEFAULT_DAILY_LIMIT", "5"),
            "default_daily_generation_limit",
            0,
            100000,
        ),
        default_active_job_limit=integer(
            env.get("WORKBENCH_DEFAULT_ACTIVE_LIMIT", "1"), "default_active_job_limit", 1, 100
        ),
        login_return_path="/#/research",
        trusted_proxy_client_ip_header=env.get("WORKBENCH_TRUSTED_PROXY_CLIENT_IP_HEADER", ""),
        **{
            name: integer(env.get("WORKBENCH_" + name.upper(), str(default)), name, 1, 100000)
            for name, default in (
                ("local_register_rate_limit", 10),
                ("local_login_ip_rate_limit", 20),
                ("local_login_account_rate_limit", 10),
                ("local_login_max_failures", 5),
                ("local_login_lockout_seconds", 900),
            )
        },
    )
    if not result.configured:
        raise ValueError("fixed-origin OAuth and bootstrap identity must be configured")
    return result
