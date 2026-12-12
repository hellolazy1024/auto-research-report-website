"""Bounded background work and content-free lifecycle snapshots."""

import asyncio
import heapq
import importlib
import inspect
import logging
import math
import os
import stat
import threading
from contextlib import suppress
from time import time
from typing import Protocol

from ..agent_storage.cold_retention import archive_inactive_sessions
from ..agent_storage.user_kb_store import validate_strict_user_id
from ..archive_backup import RECOVERY_GENERATION_BLOCK

LOG = logging.getLogger(__name__)


async def drain_thread(function):
    task = asyncio.create_task(asyncio.to_thread(function))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await task
        except Exception:
            LOG.error("agent_worker_failed")
        raise


class UnstartedTurnReconciler:
    """Bounded, restart-safe cleanup without scheduling answers or exposing content."""

    def __init__(self, ledger, *, interval_seconds=15.0, batch_size=32):
        from ..retrieval.transport_security import positive_seconds

        if type(batch_size) is not int or not 1 <= batch_size <= 50:
            raise ValueError("batch size must be between 1 and 50")
        self.ledger, self.clock = ledger, ledger.clock
        self.interval_seconds = positive_seconds(interval_seconds)
        self.batch_size = batch_size
        self._task = None
        self._lock = threading.Lock()
        self._tick_lock = threading.Lock()
        self._health = dict(
            last_tick_at=None,
            last_success_at=None,
            last_error_code=None,
            consecutive_failures=0,
            processed_total=0,
            processed_last_tick=0,
            pending_backlog=0,
        )

    def run_once(self):
        with self._tick_lock:
            marker = self.ledger.control_store.database_path.parent / RECOVERY_GENERATION_BLOCK
            if marker.exists():
                return
            processed, failed = 0, False
            with self._lock:
                self._health.update(last_tick_at=self.clock(), processed_last_tick=0)
            try:
                candidates, backlog = self.ledger.expired_unstarted_batch(limit=self.batch_size)
                with self._lock:
                    self._health["pending_backlog"] = backlog
                for turn_id in candidates:
                    if marker.exists():
                        break
                    try:
                        processed += int(
                            self.ledger.release_if_unstarted(
                                turn_id,
                                orphaned_only=True,
                                expired_only=True,
                            )
                        )
                    except Exception:
                        failed = True
            except Exception:
                failed = True
            with self._lock:
                self._health["processed_total"] += processed
                self._health["processed_last_tick"] = processed
                self._health["pending_backlog"] = max(
                    0, self._health["pending_backlog"] - processed
                )
                if failed:
                    self._health["consecutive_failures"] += 1
                    self._health["last_error_code"] = "storage_unavailable"
                    LOG.error("unstarted_reconciliation_failed")
                else:
                    self._health.update(
                        last_success_at=self.clock(),
                        last_error_code=None,
                        consecutive_failures=0,
                    )

    def start(self):
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def _run(self):
        while True:
            await drain_thread(self.run_once)
            await asyncio.sleep(self.interval_seconds)

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def health(self):
        with self._lock:
            data = dict(self._health)
        last = data["last_success_at"]
        return dict(
            data,
            enabled=True,
            running=self._task is not None and not self._task.done(),
            interval_seconds=self.interval_seconds,
            lag_seconds=max(0.0, self.clock() - last - self.interval_seconds) if last else 0.0,
        )


class ColdRetentionScheduler:
    def __init__(self, config, kb_store, *, clock=time, interval_seconds=None):
        self.config, self.kb_store, self.clock = config, kb_store, clock
        self.interval_seconds = (
            interval_seconds
            if interval_seconds is not None
            else config.cold_retention.interval_seconds
        )
        from ..retrieval.transport_security import positive_seconds

        self.interval_seconds = positive_seconds(self.interval_seconds)
        self._cursor = ""
        self._task = None
        self._lock = threading.RLock()
        self._tick_lock = threading.Lock()
        self._health = dict(
            last_run_at=None,
            last_success_at=None,
            last_error_code=None,
            consecutive_failures=0,
            owners_scanned_total=0,
            sessions_archived_total=0,
        )

    def _owners(self):
        # Directory descriptors avoid following a swapped private-agents link.
        parent = root = None
        try:
            parent = os.open(self.config.data_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            root = os.open(
                "private-agents", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
            )

            def candidates():
                with os.scandir(root) as entries:
                    for entry in entries:
                        try:
                            owner = validate_strict_user_id(entry.name)
                        except ValueError:
                            continue
                        if owner <= self._cursor or not entry.is_dir(follow_symlinks=False):
                            continue
                        owner_fd = None
                        try:
                            owner_fd = os.open(
                                owner, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root
                            )
                            info = os.stat(
                                "agent_kb.sqlite3", dir_fd=owner_fd, follow_symlinks=False
                            )
                            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                                yield owner
                        except FileNotFoundError:
                            continue
                        finally:
                            if owner_fd is not None:
                                os.close(owner_fd)

            limit = self.config.cold_retention.max_owners_per_tick
            owners = heapq.nsmallest(limit, candidates())
            if not owners and self._cursor:
                self._cursor = ""
                owners = heapq.nsmallest(limit, candidates())
            if owners:
                self._cursor = owners[-1]
            return owners
        except FileNotFoundError:
            return []
        finally:
            if root is not None:
                os.close(root)
            if parent is not None:
                os.close(parent)

    def run_once(self):
        with self._tick_lock:
            if (self.config.data_dir / RECOVERY_GENERATION_BLOCK).exists():
                return
            with self._lock:
                self._health["last_run_at"] = self.clock()
            failed = False
            try:
                for owner in self._owners():
                    if (self.config.data_dir / RECOVERY_GENERATION_BLOCK).exists():
                        return
                    with self._lock:
                        self._health["owners_scanned_total"] += 1
                    try:
                        count = archive_inactive_sessions(
                            self.kb_store,
                            owner,
                            now=self.clock(),
                            inactive_seconds=self.config.cold_retention.inactive_days * 86400,
                        )
                        with self._lock:
                            self._health["sessions_archived_total"] += count
                    except Exception:
                        failed = True
            except Exception:
                failed = True
            with self._lock:
                if failed:
                    self._health["consecutive_failures"] += 1
                    self._health["last_error_code"] = "storage_unavailable"
                    LOG.error("cold_retention_failed")
                else:
                    self._health.update(
                        last_success_at=self.clock(), last_error_code=None, consecutive_failures=0
                    )

    def start(self):
        if not self.config.cold_retention.enabled or self._task is not None:
            return
        self._task = asyncio.create_task(self._run())

    async def _run(self):
        while True:
            await drain_thread(self.run_once)
            await asyncio.sleep(self.interval_seconds)

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task

    def health(self):
        with self._lock:
            data = dict(self._health)
        last = data["last_success_at"]
        return dict(
            data,
            enabled=self.config.cold_retention.enabled,
            running=self._task is not None and not self._task.done(),
            interval_seconds=self.interval_seconds,
            inactive_days=self.config.cold_retention.inactive_days,
            lag_seconds=max(0.0, self.clock() - last - self.interval_seconds)
            if last is not None
            else 0.0,
        )


class NotesPullSyncProtocol(Protocol):
    def start(self): ...
    def stop(self): ...
    def health(self) -> dict: ...


# Only finite numbers, booleans and fixed errors can cross the operator boundary.
HEALTH_FIELDS = frozenset(
    {
        "enabled",
        "running",
        "available",
        "last_tick_at",
        "last_run_at",
        "last_success_at",
        "interval_seconds",
        "inactive_days",
        "consecutive_failures",
        "processed_total",
        "processed_last_tick",
        "pending_backlog",
        "retried_total",
        "quarantined_total",
        "pending_count",
        "quarantined_count",
        "oldest_pending_age_seconds",
        "lag_seconds",
        "owners_scanned_total",
        "sessions_archived_total",
        "last_error_code",
        "heartbeat",
        "lag",
        "consecutiveFailures",
        "lastErrorCode",
        "lastTickAt",
        "lastSuccessAt",
        "synced_total",
        "failed_total",
        "batches_total",
        "events_applied_total",
        "requests_total",
    }
)
SAFE_WORKER_ERRORS = frozenset(
    {
        "internal_error",
        "storage_unavailable",
        "delivery_failed",
        "provider_unavailable",
        "rate_limited",
        "auth_failed",
        "timeout",
        "unavailable",
        "worker_stopped",
    }
)


def safe_health(data):
    if not isinstance(data, dict):
        return {"last_error_code": "internal_error"}
    result = {}
    for key in HEALTH_FIELDS & data.keys():
        value = data[key]
        if key in {"last_error_code", "lastErrorCode"}:
            result[key] = (
                value
                if value is None or isinstance(value, str) and value in SAFE_WORKER_ERRORS
                else "internal_error"
            )
        elif (
            value is None
            or type(value) is bool
            or type(value) in (int, float)
            and math.isfinite(value)
        ):
            result[key] = value
    return result


async def lifecycle_call(runner, method, *, threaded=False):
    function = getattr(runner, method)
    if inspect.iscoroutinefunction(function):
        return await function()
    result = await asyncio.to_thread(function) if threaded else function()
    if inspect.isawaitable(result):
        return await result
    return result


class NotesPullSupervisor:
    """Apply the recovery pause to optional Track 3 runners throughout lifespan."""

    def __init__(self, runner: NotesPullSyncProtocol, config, *, clock=time):
        self.runner, self.config, self.clock = runner, config, clock
        self._task = None
        self._started = False
        self._error = None
        self._failures = 0
        self._last_tick = None

    async def _tick(self):
        blocked = (self.config.data_dir / RECOVERY_GENERATION_BLOCK).exists()
        if blocked and self._started:
            await lifecycle_call(self.runner, "stop", threaded=True)
            self._started = False
        elif not blocked and not self._started:
            await lifecycle_call(self.runner, "start", threaded=True)
            self._started = True
        self._last_tick = self.clock()
        self._error, self._failures = None, 0

    async def start(self):
        await self._tick()
        self._task = asyncio.create_task(self._run())

    async def _run(self):
        while True:
            await asyncio.sleep(min(1.0, self.config.notes.pull_interval_seconds))
            try:
                await self._tick()
            except Exception:
                self._error = "internal_error"
                self._failures += 1
                LOG.error("notes_pull_failed")

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
        # Always stop, including a start() that failed partway through setup.
        await lifecycle_call(self.runner, "stop", threaded=True)
        self._started = False

    def health(self):
        data = safe_health(self.runner.health())
        data.update(enabled=True)
        data["running"] = self._started and bool(data.get("running", True))
        data.setdefault("last_tick_at", self._last_tick)
        if self._error:
            data.update(last_error_code=self._error, consecutive_failures=self._failures)
        return data


def optional_module(module_name):
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if not exc.name or not (exc.name == module_name or module_name.startswith(exc.name + ".")):
            raise
        return None


def _required_attribute(module, name):
    value = getattr(module, name)
    if not callable(value):
        raise ImportError("optional module contract is incomplete")
    return value


def optional_attribute(module_name, name, *, legacy_modules=()):
    module = optional_module(module_name)
    if module is not None:
        return _required_attribute(module, name)
    # Old package exports are considered only after the canonical submodule is absent.
    for legacy in legacy_modules:
        module = optional_module(legacy)
        if module is not None and name in vars(module):
            return _required_attribute(module, name)
    return None


def default_quota_seeder():
    # control_schema predates this hook. Only an absent Track 1 revocation module
    # permits its pre-merge schema to omit the new seeder.
    native = optional_module("research_workbench.agent_storage.revocation_log")
    schema = importlib.import_module("research_workbench.agent_storage.control_schema")
    if native is not None:
        return _required_attribute(schema, "seed_default_agent_quotas")
    for module in (schema, importlib.import_module("research_workbench.agent_storage")):
        if "seed_default_agent_quotas" in vars(module):
            return _required_attribute(module, "seed_default_agent_quotas")
    return None


def seed_default_quotas(control_store, *, defaults=None, clock=time):
    from ..agent_storage.control_schema import DEFAULT_AGENT_QUOTAS

    defaults = defaults or DEFAULT_AGENT_QUOTAS
    values = tuple(getattr(defaults, key) for key in defaults.__dataclass_fields__)
    with control_store.transaction() as db:
        db.execute(
            "INSERT INTO wb_agent_meta(owner_user_id,daily_turn_limit,daily_token_limit,daily_cost_nusd_limit,execution_limit,stream_limit,burst_60s_limit,state,updated_at) SELECT user_id,?,?,?,?,?,?,'ready',? FROM wb_auth_members WHERE status='active' ON CONFLICT(owner_user_id) DO NOTHING",
            (*values, clock()),
        )


def build_notes_secret_resolver(config):
    from ..config import parse_notes_secrets, read_notes_secrets

    factory = optional_attribute(
        "research_workbench.agent_notes.secret_resolver",
        "EnvOrFileIntegrationSecretResolver",
        legacy_modules=("research_workbench.agent_notes",),
    )
    if factory is not None:
        env = {"WORKBENCH_NOTES_SECRETS_JSON": config.hmac_secrets.value}
        if config.secret_file:
            env["WORKBENCH_NOTES_SECRETS_FILE"] = str(config.secret_file)
        return factory.from_env(env, secrets_file=config.secret_file)

    class PrivateResolver:
        def __call__(self, integration_id, key_id):
            # Reopen securely on each call to support atomic key rotation.
            data = read_notes_secrets(config.secret_file) if config.secret_file else {}
            if config.hmac_secrets:
                for integration, keys in parse_notes_secrets(config.hmac_secrets.value).items():
                    data.setdefault(integration, {}).update(keys)
            return data.get(integration_id, {}).get(key_id)

        def __repr__(self):
            return "PrivateIntegrationSecretResolver(<redacted>)"

    return PrivateResolver()


def build_notes_pull_runner(
    config, control_store, kb_store, resolver, *, notes_service=None, clock=time
):
    def attribute(name):
        return optional_attribute(
            "research_workbench.agent_notes.pull_sync",
            name,
            legacy_modules=("research_workbench.agent_notes",),
        )

    factory = attribute("NotesPullSyncRunner")
    if factory is None:
        return None
    if config.pull_providers_json:
        parse = attribute("parse_pull_sync_providers")
        if parse is None:
            return None
        providers = parse(config.pull_providers_json)
    else:
        provider_config = attribute("PullSyncProviderConfig")
        if provider_config is None:
            return None
        providers = (
            provider_config(
                integration_id=config.pull_source_app,
                base_url=config.pull_base_url,
                key_id=config.pull_key_id,
                page_limit=config.pull_batch_limit,
                timeout_seconds=config.pull_timeout_seconds,
            ),
        )
    return factory(
        control_store=control_store,
        kb_store=kb_store,
        notes_service=notes_service,
        secret_resolver=resolver,
        providers=providers,
        enabled=True,
        poll_interval_seconds=config.pull_interval_seconds,
        clock=clock,
    )


def writer_metrics_snapshot():
    function = optional_attribute(
        "research_workbench.agent_storage.writer_metrics",
        "get_writer_metrics_snapshot",
        legacy_modules=("research_workbench.agent_storage",),
    )
    if function is None:
        return {"available": False}
    try:
        result = function()
        # Fixed schema, never forward arbitrary provider diagnostics or labels.
        keys = {
            "count",
            "busy_count",
            "busy_rate",
            "wait_ms_p50",
            "wait_ms_p95",
            "wait_ms_max",
        }
        return {
            key: value
            for key, value in result.items()
            if key in keys
            and (type(value) is bool or type(value) in (int, float) and math.isfinite(value))
        }
    except Exception:
        return {"available": False}
