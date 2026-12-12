"""Metered Nature stages over the existing OpenCode Go transport; no retries.

Each attempt reserves a content-free Track 2 turn, without adding fake chat
messages. Member/site reservations and authoritative Go receipts use the same
ledger primitives as ordinary answers. All database work stays in worker threads.
"""

import asyncio
import hashlib
import json
from dataclasses import replace
from time import monotonic

from ..agent_runtime.answer_llm import (
    ZDR_BASE_URLS,
    ZDR_MODELS,
    AnswerLLMError,
    OpenAICompatibleAnswerLLMClient,
)
from ..agent_runtime.sse import AgentRuntimeError
from .nature_skill_prompts import build_prompt, validate_output
from .workflow_runner import BillingUnknownError, StageExecutionError, StageResult


class NatureSkillExecutor:
    billable = True
    manages_admission = True

    def __init__(self, store, config, *, client_factory=OpenAICompatibleAnswerLLMClient):
        self.store, self.config, self.client_factory = store, config, client_factory

    def _prepare(self, stage, encoded, config):
        store, ledger = self.store, self.store.ledger
        session = store.model_context(stage.identity, stage.lease, stage.stage, stage.attempt)
        key = store.model_call_key(
            stage.identity.owner,
            stage.runId,
            stage.workflowVersion,
            stage.stage.stageKey,
            stage.attempt,
        )
        turn = "nature-skill:" + key
        tokens = len(encoded) + 1024 + config.max_tokens
        cost = max(config.max_cost_nusd, tokens * 10_000)
        ledger.control_call(
            store.control.reserve_agent_turn,
            stage.identity.owner,
            session,
            turn_id=turn,
            idempotency_digest=key,
            request_digest=hashlib.sha256(encoded).hexdigest(),
            authz_version=stage.identity.epoch,
            reserved_tokens=tokens,
            reserved_cost_nusd=cost,
            price_version="opencode-go-list-cost-v1",
        )
        try:
            call = ledger.prepare_call(
                turn,
                1,
                provider="opencode",
                model_id=config.model,
                canonical_id="moonshotai/kimi-k2.5"
                if config.model == "kimi-k2.5"
                else "opencode/" + config.model,
                site_tokens=tokens,
                site_cost_nusd=cost,
            )
        except Exception:
            # No HTTP is possible before this method returns. Release only this
            # attempt's still-unstarted reservation; never an earlier paid call.
            ledger.control_call(store.control.release_unstarted_turn, turn)
            raise
        if not call["created"]:
            raise BillingUnknownError()
        return call

    def _settle(self, stage, call, receipt, *, not_sent, previous_receipts=()):
        ledger = self.store.ledger
        cost = None
        if call is not None:
            known = receipt is not None and all(
                getattr(receipt, name, None) is not None
                for name in ("input_tokens", "output_tokens", "cost_nusd")
            )
            if known:
                ledger.complete_call(
                    call["call_id"],
                    input_tokens=receipt.input_tokens,
                    output_tokens=receipt.output_tokens,
                    cached_tokens=receipt.cached_tokens,
                    cost_nusd=receipt.cost_nusd,
                )
                cost = receipt.cost_nusd
            elif not_sent:
                ledger.mark_call_provably_unsent(call["call_id"])
                cost = 0
            ledger.settle_turn_if_reconciled(call["turn_id"])
            # The HTTP producer is now closed. Release concurrency only; unknown
            # member/site financial reservations remain fully held for audit.
            with self.store.control.transaction() as db:
                db.execute(
                    "INSERT OR IGNORE INTO wb_runtime_meta(key,value) VALUES(?,'true')",
                    ("agent_execution_finished:" + call["turn_id"],),
                )
        elif not_sent:
            cost = 0
        self.store.record_model_billing(
            stage.identity,
            stage.lease,
            stage.stage,
            stage.attempt,
            cost=cost,
            not_sent=not_sent and cost == 0,
            previous_receipts=previous_receipts,
        )
        return cost

    async def __call__(self, stage):
        call, receipt, sent, send_error = None, None, False, None
        previous_receipts = ()
        if self.config.base_url not in ZDR_BASE_URLS or self.config.model not in ZDR_MODELS:
            raise StageExecutionError("stage_admission_denied", cost_units=0)
        context = build_prompt(stage)
        remaining = (stage.deadline - monotonic()) if stage.deadline else stage.stage.timeoutSeconds
        if remaining <= 0:
            raise StageExecutionError("stage_timeout", partial=True, cost_units=0)
        # Keep all credential, endpoint and strict-ZDR choices unchanged. Allow
        # time for ledger/output persistence inside the runner's absolute budget.
        config = replace(self.config, timeout_s=min(self.config.timeout_s, remaining * 0.9))
        client = self.client_factory(config)
        pieces, chars, oversized = [], 0, False

        async def worker(operation, *args):
            task = asyncio.create_task(asyncio.to_thread(operation, *args))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise

        async def prepare():
            nonlocal call, send_error, sent
            encoded = json.dumps(
                client.payload(context.messages), ensure_ascii=False, separators=(",", ":")
            ).encode()
            if len(encoded) + config.max_tokens + 1024 > config.context_window_tokens:
                raise AnswerLLMError("invalid_request", delivery_state="not_sent")
            # Shield the short, synchronous reservation: if cancelled while its
            # thread is running, obtain its identity before releasing it below.
            task = asyncio.create_task(asyncio.to_thread(self._prepare, stage, encoded, config))
            try:
                call = await asyncio.shield(task)
            except asyncio.CancelledError:
                call = await task
                raise
            except Exception as error:
                send_error = error
                raise
            try:
                await worker(self.store.ledger.mark_call_sent_unknown, call["call_id"])

                def admit():
                    nonlocal previous_receipts
                    previous_receipts = self.store.admit_model_request(
                        stage.identity,
                        stage.lease,
                        stage.stage,
                        stage.attempt,
                        call,
                        context.materials,
                    )

                await worker(admit)
                sent = True
            except Exception as error:
                send_error = error
                raise

        cost = None

        def settle(*, not_sent):
            return self._settle(
                stage, call, receipt, not_sent=not_sent, previous_receipts=previous_receipts
            )

        try:
            async with client:
                async for chunk in client.stream(
                    context.messages, before_send=prepare, call_id=None, turn_id=None
                ):
                    if chunk.done:
                        receipt = chunk
                    chars += len(chunk.text)
                    if chars <= stage.stage.maxOutputChars:
                        pieces.append(chunk.text)
                    else:
                        # Keep draining the bounded transport for authoritative
                        # usage; an invalid body can still be a paid response.
                        oversized = True
            cost = await asyncio.to_thread(settle, not_sent=False)
        except asyncio.CancelledError:
            await client.aclose()
            await asyncio.to_thread(settle, not_sent=not sent)
            raise
        except AnswerLLMError as error:
            receipt = error.usage or receipt
            # Before the callback returns there cannot be an HTTP dispatch.
            # The shared transport's generic deadline category is conservative;
            # this adapter also knows whether its own admission ever finished.
            not_sent = (error.delivery_state == "not_sent" or not sent) and not isinstance(
                send_error, BillingUnknownError
            )
            cost = await asyncio.to_thread(settle, not_sent=not_sent)
            if cost is None:
                if error.code == "timeout":
                    raise StageExecutionError(
                        "stage_timeout", partial=True, billing_unknown=True
                    ) from None
                raise BillingUnknownError() from None
            code = (
                "stage_timeout"
                if error.code == "timeout"
                else (
                    "quota_exceeded"
                    if isinstance(send_error, AgentRuntimeError)
                    and send_error.code in {"quota_exceeded", "site_budget_exhausted"}
                    else "stage_admission_denied"
                    if send_error
                    else "stage_execution_failed"
                )
            )
            raise StageExecutionError(
                code, partial=code == "stage_timeout", cost_units=cost
            ) from None
        except Exception:
            await client.aclose()
            await asyncio.to_thread(settle, not_sent=not sent)
            raise
        if cost is None:
            raise BillingUnknownError()
        markdown = "".join(pieces)
        if oversized or not validate_output(stage, markdown):
            raise StageExecutionError("stage_output_invalid", cost_units=cost)
        return StageResult(stage.stage.requiredOutputKind, markdown, cost)
