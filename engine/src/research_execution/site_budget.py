"""Meter every producer HTTP attempt without modifying the pinned producer.

Only content-free amounts reach the website. Provider traffic keeps its original
explicit proxy, redirects disabled and no implicit retries.
"""

import json
from decimal import Decimal

import httpx

from .budget_recovery import BudgetClient


class BudgetTransport(httpx.BaseTransport):
    def __init__(
        self,
        config,
        *,
        origin,
        token,
        progress,
        journal,
        execution_id,
        upstream=None,
        callback=None,
    ):
        if config.provider != "opencode-go" or config.model not in {
            "deepseek-v4.1-flash",
            "kimi-k2.5",
        }:
            raise ValueError("unreviewed model budget")
        if config.base_url.rstrip("/") not in {
            "https://opencode.ai/inference/go/openai/v1",
            "https://opencode.ai/inference/go/v1",
        }:
            raise ValueError("unreviewed provider budget")
        self.config, self.progress = config, progress
        self.journal, self.execution_id = journal, execution_id
        self.upstream = upstream or httpx.HTTPTransport(
            proxy=config.proxy, trust_env=False, retries=0
        )
        self.callback = BudgetClient(origin, token, transport=callback)

    @property
    def exhausted(self):
        return self.callback.exhausted

    def close(self):
        self.upstream.close()
        self.callback.close()

    def _budget(self, action, **value):
        self.callback.send(action, **value)

    def _receipt(self, identity, *, tokens, cost_nusd, not_sent):
        # Save authoritative amounts before attempting an unreliable callback.
        self.journal.receipt(identity, tokens=tokens, cost_nusd=cost_nusd, not_sent=not_sent)
        self.callback.replay(self.journal, identity)

    def handle_request(self, request):
        if self.progress:
            self.progress("processing")
        encoded = request.read()
        payload = json.loads(encoded)
        output = payload.get("max_tokens")
        if (
            request.method != "POST"
            or str(request.url) != self.config.base_url.rstrip("/") + "/chat/completions"
            or payload.get("model") != self.config.model
            or payload.get("stream") is not False
            or len(encoded) > 128 * 1024
            or type(output) is not int
            or not 1 <= output <= 16384
        ):
            raise ValueError("unbounded model request")
        # UTF-8 bytes plus framing bounds text tokens; no image/audio tools accepted.
        if any(not isinstance(m.get("content"), str) for m in payload.get("messages", [])):
            raise ValueError("text-only model budget required")
        tokens = len(encoded) + 1024 + output
        identity = self.journal.create(self.execution_id, tokens=tokens, cost_nusd=tokens * 10_000)
        try:
            self._budget("reserve", identity=identity, tokens=tokens, cost_nusd=tokens * 10_000)
            if self.progress:
                self.progress("processing")
            self._budget("sent", identity=identity)
            # Durable send fence, before entering the provider transport.
            self.journal.sent(identity)
        except BaseException:
            self._receipt(identity, tokens=0, cost_nusd=0, not_sent=True)
            raise
        try:
            response = self.upstream.handle_request(request)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            self._receipt(identity, tokens=0, cost_nusd=0, not_sent=True)
            raise
        try:
            data = bytearray()
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > 2 * 1024 * 1024:
                    raise ValueError("model response too large")
            if response.status_code == 200:
                usage = json.loads(data).get("usage", {})
                inp, out = usage.get("prompt_tokens"), usage.get("completion_tokens")
                billing = usage.get("opencode", {})
                if any(type(n) is not int or n < 0 for n in (inp, out)) or billing.get(
                    "billing_source"
                ) not in {"go", "go-plus", "go-teams"}:
                    raise ValueError("definitive model usage required")
                cost = Decimal(str(billing.get("list_cost"))) * 1_000_000_000
                if not cost.is_finite() or cost < 0 or cost != cost.to_integral_value():
                    raise ValueError("definitive model cost required")
                self._receipt(
                    identity,
                    tokens=inp + out,
                    cost_nusd=int(cost),
                    not_sent=False,
                )
            headers = {
                key: value
                for key, value in response.headers.items()
                if key.lower() not in {"content-encoding", "content-length"}
            }
            return httpx.Response(response.status_code, headers=headers, content=bytes(data))
        finally:
            response.close()
