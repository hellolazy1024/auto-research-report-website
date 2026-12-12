"""Start the private same-origin workbench with an explicit private configuration."""

import argparse
import json
import logging.config
import os
import stat
import sys
from pathlib import Path

CONFIG_KEYS = {
    "WORKBENCH_LOCAL_ONLY",
    "WORKBENCH_READ_ONLY_USER_IDS",
    "WORKBENCH_FEEDBACK_REVIEWER_IDS",
    "WORKBENCH_FEEDBACK_CYCLE_ENABLED",
    "WORKBENCH_FEEDBACK_CYCLE_REVIEWER_ID",
    "WORKBENCH_FEEDBACK_CYCLE_FIRST_DUE",
    "WORKBENCH_FEEDBACK_CYCLE_NAME",
    "WORKBENCH_FEEDBACK_CYCLE_INTERVAL_DAYS",
    "WORKBENCH_FEEDBACK_CYCLE_POLL_SECONDS",
    "WORKBENCH_FEEDBACK_CYCLE_MAX_JOBS",
    "WORKBENCH_FEEDBACK_CYCLE_COLLECT_LIMIT",
    "WORKBENCH_LOCAL_FILES_CONCURRENCY",
    "WORKBENCH_LOCAL_FILES_TIMEOUT_SECONDS",
    "WORKBENCH_LOCAL_FILES_OCR_COMMAND",
    "WORKBENCH_LOCAL_FILES_OCR_LANGUAGES",
    "WORKBENCH_LOCAL_FILES_VISION_URL",
    "WORKBENCH_LOCAL_FILES_VISION_MODEL",
    "WORKBENCH_LOCAL_FILES_VISION_KEY",
    "WORKBENCH_LOCAL_FILES_VISION_REMOTE_APPROVED",
    "WORKBENCH_SITE_DAILY_USD_LIMIT",
    "WORKBENCH_SITE_DAILY_TOKEN_LIMIT",
    "WORKBENCH_AGENT_DEFAULT_TURN_LIMIT",
    "WORKBENCH_AGENT_DEFAULT_TOKEN_LIMIT",
    "WORKBENCH_AGENT_DEFAULT_USD_LIMIT",
    "WORKBENCH_AGENT_DEFAULT_EXECUTION_LIMIT",
    "WORKBENCH_AGENT_DEFAULT_STREAM_LIMIT",
    "WORKBENCH_AGENT_DEFAULT_BURST_60S_LIMIT",
    "WORKBENCH_ENGINE_TIMEOUT_SECONDS",
    "WORKBENCH_ENGINE_STREAM_TIMEOUT_SECONDS",
    "WORKBENCH_RESEARCH_STRICT_ARTIFACT_VERIFICATION",
    "WORKBENCH_AGENT_ENABLED",
    "WORKBENCH_AGENT_HEARTBEAT_SECONDS",
    "WORKBENCH_AGENT_DISCONNECT_GRACE_SECONDS",
    "WORKBENCH_AGENT_OUTBOX_POLL_INTERVAL_SECONDS",
    "WORKBENCH_AGENT_OUTBOX_MAX_RETRIES",
    "WORKBENCH_AGENT_TREE_CACHE_MAX_BYTES",
    "WORKBENCH_AGENT_TREE_CACHE_MAX_ENTRIES",
    "WORKBENCH_AGENT_SEED_DEFAULT_QUOTAS",
    "WORKBENCH_SYSTEMONE_API_KEY",
    "WORKBENCH_SYSTEMONE_ENABLED",
    "WORKBENCH_SYSTEMONE_ENDPOINT",
    "WORKBENCH_SYSTEMONE_MODEL",
    "WORKBENCH_SYSTEMONE_PROXY",
    "WORKBENCH_SYSTEMONE_TIMEOUT_SECONDS",
    "WORKBENCH_SYSTEMONE_STRICT_ZDR",
    "WORKBENCH_ANSWER_LLM_API_KEY",
    "WORKBENCH_MEMORY_EXTRACTION_ENABLED",
    "WORKBENCH_MEMORY_EXTRACTION_MAX_ITEMS",
    "WORKBENCH_MEMORY_EXTRACTION_TIMEOUT_SECONDS",
    "WORKBENCH_MEMORY_EXTRACTION_MAX_INPUT_TOKENS",
    "WORKBENCH_MEMORY_EXTRACTION_MAX_OUTPUT_TOKENS",
    "OPENCODE_GO_API_KEY",
    "WORKBENCH_ANSWER_LLM_BASE_URL",
    "WORKBENCH_ANSWER_LLM_MODEL",
    "WORKBENCH_ANSWER_LLM_PROXY",
    "WORKBENCH_ANSWER_LLM_TIMEOUT_SECONDS",
    "WORKBENCH_ANSWER_LLM_MAX_TOKENS",
    "WORKBENCH_ANSWER_LLM_REASONING_EFFORT",
    "WORKBENCH_ANSWER_LLM_HISTORY_MAX_TURNS",
    "WORKBENCH_ANSWER_LLM_HISTORY_MAX_TOKENS",
    "WORKBENCH_ANSWER_LLM_CONTEXT_WINDOW_TOKENS",
    "WORKBENCH_ANSWER_LLM_MAX_REQUEST_BYTES",
    "WORKBENCH_ANSWER_LLM_STRICT_ZDR",
    "WORKBENCH_ANSWER_LLM_ALLOW_PRIVATE_HTTP",
    "WORKBENCH_NOTES_SECRET_FILE",
    "WORKBENCH_NOTES_SECRETS_FILE",
    "WORKBENCH_NOTES_SECRETS_JSON",
    "WORKBENCH_NOTES_HMAC_SECRETS",
    "WORKBENCH_NOTES_PULL_ENABLED",
    "WORKBENCH_NOTES_PULL_PROVIDERS_JSON",
    "WORKBENCH_NOTES_PULL_BASE_URL",
    "WORKBENCH_NOTES_PULL_SOURCE_APP",
    "WORKBENCH_NOTES_PULL_INTERVAL_SECONDS",
    "WORKBENCH_NOTES_PULL_TIMEOUT_SECONDS",
    "WORKBENCH_NOTES_PULL_BATCH_LIMIT",
    "WORKBENCH_NOTES_PULL_KEY_ID",
    "WORKBENCH_COLD_RETENTION_ENABLED",
    "WORKBENCH_COLD_RETENTION_INTERVAL_SECONDS",
    "WORKBENCH_COLD_RETENTION_INACTIVE_DAYS",
    "WORKBENCH_COLD_RETENTION_MAX_OWNERS_PER_TICK",
    "WORKBENCH_ENGINE_ORIGIN",
    "WORKBENCH_ENGINE_TOKEN",
    "WORKBENCH_ENGINE_GENERATION_CONFIG",
    "WORKBENCH_ENGINE_ALLOW_PRIVATE_HTTP",
    "HTTPS_PROXY",
    "NO_PROXY",
    "WORKBENCH_ORIGIN",
    "WORKBENCH_DATA_DIR",
    "WORKBENCH_WEB_DIR",
    "WORKBENCH_CHAT_SOCKET",
    "WORKBENCH_REPORTS_DIR",
    "WORKBENCH_REVOCATION_DIR",
    "WORKBENCH_ARTIFACT_ROOT",
    "WORKBENCH_ALLOW_LOOPBACK_HTTP",
    "WORKBENCH_MAINTENANCE",
    "WORKBENCH_REPORT_DAYS",
    "WORKBENCH_STUDY_DAYS",
    "WORKBENCH_AUDIT_DAYS",
    "WORKBENCH_GLOBAL_ACTIVE_LIMIT",
    "WORKBENCH_MINIMUM_FREE_BYTES",
    "WORKBENCH_GITHUB_CLIENT_ID",
    "WORKBENCH_GITHUB_CLIENT_SECRET",
    "WORKBENCH_BOOTSTRAP_GITHUB_ID",
    "WORKBENCH_SESSION_ABSOLUTE_SECONDS",
    "WORKBENCH_SESSION_IDLE_SECONDS",
    "WORKBENCH_DEFAULT_DAILY_LIMIT",
    "WORKBENCH_DEFAULT_ACTIVE_LIMIT",
    "WORKBENCH_LOCAL_REGISTER_RATE_LIMIT",
    "WORKBENCH_LOCAL_LOGIN_IP_RATE_LIMIT",
    "WORKBENCH_LOCAL_LOGIN_ACCOUNT_RATE_LIMIT",
    "WORKBENCH_LOCAL_LOGIN_MAX_FAILURES",
    "WORKBENCH_LOCAL_LOGIN_LOCKOUT_SECONDS",
    "WORKBENCH_TRUSTED_PROXY_CLIENT_IP_HEADER",
}


def read_private_file(path, *, max_bytes, exact_mode=True):
    """Read through anchored directory descriptors; never follow a swapped symlink."""
    candidate = Path(path)
    if not candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError("private file requires an absolute non-symlink path")
    directory = descriptor = None
    try:
        dir_flags = (
            getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        )
        directory = os.open(candidate.anchor, dir_flags)
        for part in candidate.parts[1:-1]:
            child = os.open(part, dir_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        descriptor = os.open(
            candidate.name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            dir_fd=directory,
        )
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or (stat.S_IMODE(info.st_mode) != 0o600 if exact_mode else info.st_mode & 0o077)
            or info.st_nlink != 1
            or info.st_size > max_bytes
        ):
            raise ValueError
        encoded = os.read(descriptor, max_bytes + 1)
        if len(encoded) > max_bytes:
            raise ValueError
        return encoded
    except (OSError, ValueError, UnicodeError):
        raise ValueError("invalid private configuration file") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        if directory is not None:
            os.close(directory)


def load_configuration(path):
    config = json.loads(
        read_private_file(path, max_bytes=1024 * 1024, exact_mode=False).decode("utf-8")
    )
    if (
        not isinstance(config, dict)
        or set(config) - CONFIG_KEYS
        or any(
            not isinstance(v, str) or any(ord(c) < 32 or ord(c) == 127 for c in v) or len(v) > 8192
            for v in config.values()
        )
    ):
        raise ValueError("unsupported configuration")
    if not config.get("WORKBENCH_WEB_DIR"):
        raise ValueError("an explicit reviewed workbench web artifact is required")
    return config


def runtime_environment(settings):
    """Preserve reviewed explicit proxy settings; never inherit ambient proxies."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR"}
    }
    environment.update(settings)
    environment["PYTHONUNBUFFERED"] = "1"
    return environment


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument(
        "--check", action="store_true", help="Validate without database writes or listening"
    )
    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535:
        parser.error("port must be between 1024 and 65535")
    try:
        settings = load_configuration(args.config)
        chat_socket_file = args.config.with_name("assistant-chat-socket")
        if os.path.lexists(chat_socket_file) and "WORKBENCH_CHAT_SOCKET" not in settings:
            settings["WORKBENCH_CHAT_SOCKET"] = (
                read_private_file(chat_socket_file, max_bytes=256).decode("utf-8").strip()
            )
        environment = runtime_environment(settings)
        os.environ.clear()
        os.environ.update(environment)
        from research_workbench.config import WorkbenchConfig, authentication_config
        from research_workbench.report_release import validate_reports_dir_preflight
        from research_workbench.web import WorkbenchStaticFiles

        config = WorkbenchConfig.from_env()
        auth = authentication_config(config)
        WorkbenchStaticFiles(config.web_dir)
        if config.reports_dir is not None:
            validate_reports_dir_preflight(config.reports_dir)
        from research_workbench.archive_contract import (
            ARCHIVE_MIGRATION_PENDING,
            require_archive_schema,
        )

        if (config.data_dir / ARCHIVE_MIGRATION_PENDING).exists():
            raise ValueError("archive migration validation remains pending")
        from research_workbench.research.config import ResearchConfig

        ResearchConfig.from_env()
        if not args.check:
            require_archive_schema(config.database, website=True)
    except (ValueError, OSError, ImportError):
        parser.exit(
            2,
            "Startup refused: verify private configuration, fixed origin, OAuth, engine and web artifact.\n",
        )
    if args.check:
        print("Configuration validated; database unchanged; no listener started.")
        return
    os.umask(0o077)
    if sys.platform == "linux":
        import ctypes
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if ctypes.CDLL(None, use_errno=True).prctl(38, 1, 0, 0, 0) != 0:
            parser.exit(2, "Startup refused: process privilege restriction failed.\n")
    from research_workbench.logging import log_configuration

    logging.config.dictConfig(log_configuration())
    logging.captureWarnings(True)
    try:
        import uvicorn

        from research_workbench.app import create_app

        uvicorn.run(
            create_app(config=config, auth_config=auth),
            host="127.0.0.1",
            port=args.port,
            workers=1,
            proxy_headers=False,
            access_log=False,
            log_config=log_configuration(),
            limit_concurrency=64,
            timeout_keep_alive=5,
            timeout_graceful_shutdown=240,
        )
    except Exception:
        parser.exit(2, "Workbench stopped; inspect safe event metadata and readiness checks.\n")


if __name__ == "__main__":
    main()
