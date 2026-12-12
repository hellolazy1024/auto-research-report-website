"""Bounded, explicitly resumed stages. No provider imports or implicit retries.

Executors are trusted async adapters. A billable adapter must also use the
existing metered provider lifecycle; this ledger is its durable stage identity,
not permission to make unmetered calls. The application leaves adapters disabled
until one is explicitly configured. Tests inject deterministic offline executors.
"""

import asyncio
from dataclasses import dataclass, field
from time import monotonic

from fastapi import HTTPException

from ..research_contracts import SkillArtifact
from .workflow_specs import StageSpec, workflow


@dataclass(frozen=True, slots=True)
class StageInput:
    runId: str
    workflowVersion: str
    stage: StageSpec
    attempt: int
    query: str = field(repr=False)
    materials: tuple[dict, ...] = field(repr=False)
    completedArtifacts: tuple[SkillArtifact, ...] = field(repr=False)
    skillKey: str = ""
    identity: object = field(default=None, repr=False)
    lease: object = field(default=None, repr=False)
    deadline: float | None = None


@dataclass(frozen=True, slots=True)
class StageResult:
    kind: str
    markdown: str = field(repr=False)
    cost_units: int = 0


class BillingUnknownError(Exception):
    """The provider may have received the request: reconciliation is required."""


class StageExecutionError(Exception):
    """Closed, content-free failure from a metered adapter."""

    def __init__(self, code, *, partial=False, cost_units=None, billing_unknown=False):
        self.code = code
        self.partial = partial
        self.cost_units = cost_units
        self.billing_unknown = billing_unknown
        super().__init__(code)


class WorkflowRunner:
    def __init__(
        self, store, executor=None, *, timeouts=None, lease_seconds=90, heartbeat_seconds=5
    ):
        if not 1 <= lease_seconds <= 3600 or not 0 < heartbeat_seconds < lease_seconds:
            raise ValueError("invalid lease/heartbeat interval")
        self.store, self.executor, self.timeouts = store, executor, timeouts
        self.lease_seconds, self.heartbeat_seconds = lease_seconds, heartbeat_seconds

    async def _heartbeat(self, identity, lease):
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            live = await asyncio.to_thread(
                self.store.record_heartbeat, identity, lease, seconds=self.lease_seconds
            )
            if not live:
                return

    @staticmethod
    def _observe(task):
        if not task.cancelled():
            task.exception()

    async def _stop(self, *args, **kwargs):
        try:
            return await asyncio.to_thread(self.store.stop_stage, *args, **kwargs)
        except HTTPException as error:
            if error.status_code not in {401, 403, 404, 409}:
                raise
            # Cancellation/revocation may have invalidated this lease while
            # the provider was closing. Its financial receipt is independent.
            return False

    async def execute(self, identity, run_id):
        if self.executor is None:
            raise ValueError("stage_executor_unavailable")
        # A duplicate dispatch is rejected before any adapter invocation.
        try:
            lease = await asyncio.to_thread(
                self.store.acquire_lease, identity, run_id, seconds=self.lease_seconds
            )
        except HTTPException as error:
            if error.status_code in {401, 403, 404, 409}:
                return
            raise
        heartbeat = asyncio.create_task(self._heartbeat(identity, lease))
        pending = None
        spec = None
        attempt = None
        billable = False
        result = None
        managed = bool(getattr(self.executor, "manages_admission", False))
        try:
            view = await asyncio.to_thread(self.store.get_run, identity, run_id)
            stages = workflow(view.skillKey, view.workflowVersion, timeouts=self.timeouts)
            for index, spec in enumerate(stages):
                if spec.stageKey in view.completedStages:
                    continue
                attempt = None
                result = None
                billable = bool(spec.billable and getattr(self.executor, "billable", False))
                deadline = monotonic() + spec.timeoutSeconds
                started = await asyncio.to_thread(
                    self.store.start_stage, identity, lease, spec, billable=billable
                )
                if started is None:
                    return
                attempt, query = started
                materials = await asyncio.to_thread(
                    self.store.read_materials,
                    identity,
                    lease,
                    spec,
                    record_consumption=not managed,
                )
                if materials is None:
                    return
                artifacts = tuple(
                    [
                        await asyncio.to_thread(self.store.get_artifact, identity, run_id, item.id)
                        for item in view.artifacts
                    ]
                )
                # The stage key is handed to the adapter for provider idempotency.
                stage_input = StageInput(
                    run_id,
                    view.workflowVersion,
                    spec,
                    attempt,
                    query,
                    tuple(materials),
                    artifacts,
                    view.skillKey,
                    identity,
                    lease,
                    deadline,
                )
                if billable and not managed:
                    await asyncio.to_thread(
                        self.store.mark_sent_unknown, identity, lease, spec, attempt
                    )
                pending = asyncio.create_task(self.executor(stage_input))
                done, _ = await asyncio.wait(
                    {pending, heartbeat},
                    timeout=max(0, deadline - monotonic()),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if heartbeat in done:
                    heartbeat.result()
                    return
                if pending not in done:
                    pending.cancel()
                    if managed:
                        await asyncio.gather(pending, return_exceptions=True)
                    pending.add_done_callback(self._observe)
                    await self._stop(
                        identity,
                        lease,
                        spec,
                        attempt,
                        state="partial",
                        error_code="stage_timeout",
                        billing_unknown=billable and not managed,
                    )
                    return
                result = pending.result()
                next_stage = stages[index + 1].stageKey if index + 1 < len(stages) else None
                if not isinstance(result, StageResult):
                    raise ValueError("stage_output_invalid")
                if not await asyncio.to_thread(
                    self.store.finish_stage, identity, lease, spec, attempt, result, next_stage
                ):
                    return
                view = await asyncio.to_thread(self.store.get_run, identity, run_id)
        except asyncio.CancelledError:
            if managed and pending is not None and not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            if spec is not None:
                await self._stop(
                    identity,
                    lease,
                    spec,
                    attempt,
                    state="partial",
                    error_code="worker_interrupted",
                    billing_unknown=billable and not managed,
                )
            raise
        except HTTPException as error:
            if error.status_code not in {401, 403, 404, 409}:
                raise
            if error.status_code == 409 and error.detail.get("code") == "stage_attempt_limit":
                await self._stop(
                    identity,
                    lease,
                    spec,
                    None,
                    state="failed",
                    error_code="stage_attempt_limit",
                )
        except Exception as error:
            if spec is not None:
                code = (
                    "billing_reconciliation_required"
                    if isinstance(error, BillingUnknownError)
                    else "stage_output_invalid"
                    if isinstance(error, ValueError)
                    else "stage_execution_failed"
                )
                if isinstance(error, StageExecutionError):
                    code = error.code
                await self._stop(
                    identity,
                    lease,
                    spec,
                    attempt,
                    state="partial"
                    if isinstance(error, StageExecutionError) and error.partial
                    else "failed",
                    error_code=code,
                    billing_unknown=(billable and not managed)
                    or isinstance(error, BillingUnknownError)
                    or isinstance(error, StageExecutionError)
                    and error.billing_unknown,
                    known_cost_units=error.cost_units
                    if isinstance(error, StageExecutionError)
                    else result.cost_units
                    if isinstance(result, StageResult)
                    and type(result.cost_units) is int
                    and 0 <= result.cost_units <= 9_223_372_036_854_775_807
                    else None,
                )
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
            if pending is not None and not pending.done():
                pending.cancel()
                if managed:
                    await asyncio.gather(pending, return_exceptions=True)
                pending.add_done_callback(self._observe)
