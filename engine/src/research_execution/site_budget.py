"""Meter every producer HTTP attempt without modifying the pinned producer.

Only content-free amounts reach the website. Provider traffic keeps its original
explicit proxy, redirects disabled and no implicit retries.
"""

import json
import math
from contextlib import ExitStack, contextmanager
from decimal import Decimal

import httpx

from .budget_recovery import BudgetClient

# Reviewed paid-Go routes only. Keep the existing conservative $10/M-token
# reservation ceiling; actual cost always comes from the definitive Go receipt.
RESERVATION_NUSD_PER_TOKEN = {
    "deepseek-v4.1-flash": 10_000,
    "kimi-k2.5": 10_000,
    "kimi-k3.1-pro": 10_000,
}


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
        allowed_models=None,
        deadline=None,
    ):
        if config.provider != "opencode-go" or config.model not in RESERVATION_NUSD_PER_TOKEN:
            raise ValueError("unreviewed model budget")
        if config.base_url.rstrip("/") not in {
            "https://opencode.ai/inference/go/openai/v1",
            "https://opencode.ai/inference/go/v1",
        }:
            raise ValueError("unreviewed provider budget")
        models = {config.model} if allowed_models is None else allowed_models
        if (
            not isinstance(models, (set, frozenset))
            or not models
            or not models <= RESERVATION_NUSD_PER_TOKEN.keys()
            or config.model not in models
        ):
            raise ValueError("unreviewed model budget")
        self.allowed_models = frozenset(models)
        if deadline is not None and (
            type(deadline) not in (int, float) or not math.isfinite(deadline) or deadline <= 0
        ):
            raise ValueError("invalid research deadline")
        self.deadline = deadline
        self.config, self.progress = config, progress
        self.journal, self.execution_id = journal, execution_id
        self.upstream = upstream or httpx.HTTPTransport(
            proxy=config.proxy, trust_env=False, retries=0
        )
        self.http = httpx.Client(transport=self.upstream, trust_env=False, follow_redirects=False)
        self.callback = BudgetClient(origin, token, transport=callback)

    @property
    def exhausted(self):
        return self.callback.exhausted

    def close(self):
        self.http.close()
        self.callback.close()

    @contextmanager
    def _response(self, request):
        if self.deadline is not None:
            # The outer LLM client sees a wallet wrapper, not HTTPTransport. Apply
            # the producer's socket/DNS deadline to the actual paid transport too.
            from .http_deadline import stream_before

            with stream_before(self.http, request, self.deadline) as response:
                yield response
        else:
            response = self.upstream.handle_request(request)
            try:
                yield response, response.iter_bytes()
            finally:
                response.close()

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
        model = payload.get("model")
        if (
            request.method != "POST"
            or str(request.url) != self.config.base_url.rstrip("/") + "/chat/completions"
            or not isinstance(model, str)
            or model not in self.allowed_models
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
        cost_nusd = tokens * RESERVATION_NUSD_PER_TOKEN[model]
        identity = self.journal.create(self.execution_id, tokens=tokens, cost_nusd=cost_nusd)
        try:
            self._budget("reserve", identity=identity, tokens=tokens, cost_nusd=cost_nusd)
            if self.progress:
                self.progress("processing")
            self._budget("sent", identity=identity)
            # Durable send fence, before entering the provider transport.
            self.journal.sent(identity)
            if self.progress:
                self.progress("processing")
        except BaseException:
            self._receipt(identity, tokens=0, cost_nusd=0, not_sent=True)
            raise
        with ExitStack() as stack:
            try:
                response, chunks = stack.enter_context(self._response(request))
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                self._receipt(identity, tokens=0, cost_nusd=0, not_sent=True)
                raise
            data = bytearray()
            for chunk in chunks:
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
                self._receipt(identity, tokens=inp + out, cost_nusd=int(cost), not_sent=False)
            headers = {
                key: value
                for key, value in response.headers.items()
                if key.lower() not in {"content-encoding", "content-length"}
            }
            return httpx.Response(response.status_code, headers=headers, content=bytes(data))
