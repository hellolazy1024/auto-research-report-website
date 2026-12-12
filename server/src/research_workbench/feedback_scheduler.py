"""Opt-in application lifecycle host for bounded feedback preassessment ticks."""

import asyncio
from contextlib import suppress
from datetime import datetime, timezone

from fastapi import HTTPException

from .archive_backup import RECOVERY_GENERATION_BLOCK
from .feedback_ai_cycle import run_due
from .feedback_store import FeedbackError


class FeedbackScheduler:
    def __init__(self, config, service, runtime, auth_config, *, clock, blocked=lambda: False):
        self.config, self.service, self.runtime = config, service, runtime
        self.auth_config, self.clock, self.blocked = auth_config, clock, blocked
        self.options = config.feedback_cycle
        self.schedule = self.options.schedule() if self.options.enabled else None
        self.task = None
        self.epoch = None
        self._lock = asyncio.Lock()
        self.last_tick = self.last_success = self.error = None
        self.failures = self.processed = 0

    def authorize(self):
        actor = self.options.reviewer_id
        if (
            self.config.maintenance
            or self.blocked()
            or (self.config.data_dir / RECOVERY_GENERATION_BLOCK).exists()
        ):
            raise FeedbackError(503, "maintenance")
        if (
            actor not in self.config.feedback_reviewer_ids
            or actor in self.auth_config.read_only_user_ids
        ):
            raise FeedbackError(403, "reviewer_required")
        try:
            member = self.runtime.ledger.authorize(actor, self.epoch, write=True)
        except HTTPException:
            raise FeedbackError(403, "reviewer_required") from None
        if member["role"] not in {"researcher", "maintainer", "admin"}:
            raise FeedbackError(403, "reviewer_required")
        # Role/authorization changes revoke this process's delegated identity.
        # Re-enabling requires an operator to review configuration and restart.
        if self.epoch is None:
            self.epoch = member["authz_version"]

    async def tick(self):
        if not self.options.enabled or self._lock.locked():
            return
        async with self._lock:
            self.last_tick = self.clock()
            try:
                result = await run_due(
                    self.service,
                    self.schedule,
                    actor=self.options.reviewer_id,
                    authorize=self.authorize,
                    max_jobs=self.options.max_jobs,
                    collect_limit=self.options.collect_limit,
                    clock=lambda: datetime.fromtimestamp(self.clock(), timezone.utc),
                )
                self.processed += sum(job["state"] == "evaluated" for job in result["jobs"])
                failed = [job for job in result["jobs"] if job["state"] in {"blocked", "queued"}]
                if failed:
                    self.error = (
                        "rate_limited"
                        if failed[0]["code"] == "site_budget_exhausted"
                        else "provider_unavailable"
                    )
                    self.failures += 1
                else:
                    self.last_success = self.clock()
                    self.failures, self.error = 0, None
            except FeedbackError as exc:
                self.error = "auth_failed" if exc.status == 403 else "unavailable"
                self.failures += 1
            except Exception:
                # No provider payloads, user feedback, file paths or credentials.
                self.error = "internal_error"
                self.failures += 1

    async def _run(self):
        while True:
            await self.tick()
            await asyncio.sleep(self.options.poll_seconds)

    def start(self):
        if self.options.enabled and (self.task is None or self.task.done()):
            self.task = asyncio.create_task(self._run())

    async def stop(self):
        if self.task is not None:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            self.task = None

    def health(self):
        pending = quarantined = 0
        health_error = None
        try:
            if self.options.enabled:
                with self.service.store.transaction() as db:
                    for row in db.execute(
                        "SELECT state,COUNT(*) FROM feedback_ai_jobs WHERE actor=? AND schedule=? GROUP BY state",
                        (self.options.reviewer_id, self.schedule.identity),
                    ):
                        if row[0] in {"queued", "running"}:
                            pending += row[1]
                        if row[0] == "blocked":
                            quarantined += row[1]
        except Exception:
            pending = quarantined = None
            health_error = "storage_unavailable"
        return dict(
            enabled=self.options.enabled,
            running=self.task is not None and not self.task.done(),
            last_tick_at=self.last_tick,
            last_success_at=self.last_success,
            interval_seconds=self.options.poll_seconds,
            consecutive_failures=self.failures,
            processed_total=self.processed,
            pending_count=pending,
            quarantined_count=quarantined,
            last_error_code=health_error or self.error or ("unavailable" if quarantined else None),
        )
