"""Strict, credential-safe codecs and pooled clients for OpenCode Go SystemOne.

No retry or model substitution is performed here: a failed delivery can already
have been billed, and only the caller can decide whether retrying is appropriate.
Injected transports are trusted test/egress adapters; their TLS behavior is the
adapter owner's responsibility. Built-in transports always verify TLS.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import threading
import time
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from .transport_security import no_cookie_jar, validate_proxy

DEFAULT_SYSTEMONE_ENDPOINT = "https://opencode.ai/inference/go/systemone/v1/systemone"
DEFAULT_SYSTEMONE_API_ENDPOINT = "https://api.systemone.ai/v1/decision"
ALLOWED_SYSTEMONE_ENDPOINTS = frozenset(
    {DEFAULT_SYSTEMONE_ENDPOINT, DEFAULT_SYSTEMONE_API_ENDPOINT}
)
DeliveryState = Literal["not_sent", "sent_unknown", "completed"]
_LOG = logging.getLogger(__name__)
_SAFE_ID = re.compile(r"[A-Za-z0-9_.:/-]{1,160}\Z")


_LOG_GUARD_LOCK = threading.RLock()
_TRANSPORT_LOGGERS = (logging.getLogger("httpx"), logging.getLogger("httpcore"))


def _transport_logger(name: str) -> bool:
    return (
        name == "httpx"
        or name.startswith("httpx.")
        or name == "httpcore"
        or name.startswith("httpcore.")
    )


class _TransportLogGuard(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Do not format the original message: it may contain raw headers/bodies.
        record.msg, record.args = "http_transport_event", ()
        record.exc_info = record.exc_text = record.stack_info = None
        return True


_TRANSPORT_LOG_GUARD = _TransportLogGuard()


@contextmanager
def _logging_registry_lock():
    lock = getattr(logging, "_lock", None)
    if callable(getattr(lock, "__enter__", None)) and callable(getattr(lock, "__exit__", None)):
        with lock:
            yield
        return
    acquire = getattr(logging, "_acquireLock", None)
    release = getattr(logging, "_releaseLock", None)
    if callable(acquire) and callable(release):
        acquire()
        try:
            yield
        finally:
            release()
        return
    # Alternative runtimes may expose neither private locking API. The factory
    # protects new records before we snapshot and filter existing loggers.
    yield


def _logging_registry_snapshot():
    registry = logging.Logger.manager.loggerDict
    for _ in range(3):
        try:
            return tuple(registry.values())
        except RuntimeError:
            # A concurrent logger registration can invalidate an unlocked view.
            pass
    # loggerDict is a dict; copy its storage without a Python-level iterator so
    # persistent churn cannot cause unbounded retries or skip existing loggers.
    return tuple(dict.copy(registry).values())


def _install_log_guard() -> None:
    """Protect emitting loggers and future sub-loggers before any handler runs.

    Parent logger filters do not apply to propagated records. The factory guard
    covers future httpcore/httpx loggers; emitting filters also cover records
    created before installation. Installation is idempotent across clients.
    """
    # Always take logging's lock first: logging callbacks may already hold it
    # when constructing a client. No path holds our lock while waiting for it.
    with _logging_registry_lock(), _LOG_GUARD_LOCK:
        factory = logging.getLogRecordFactory()
        if not getattr(factory, "_systemone_guard", False):

            def guarded_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
                record = factory(*args, **kwargs)
                if _transport_logger(record.name):
                    _TRANSPORT_LOG_GUARD.filter(record)
                return record

            guarded_factory._systemone_guard = True
            logging.setLogRecordFactory(guarded_factory)
        for logger in (*_TRANSPORT_LOGGERS, *_logging_registry_snapshot()):
            if isinstance(logger, logging.Logger) and _transport_logger(logger.name):
                # Avoid getLogger here: on older Python its implementation itself
                # requires the removed private APIs, including in fallback tests.
                logger.addFilter(_TRANSPORT_LOG_GUARD)


@dataclass(frozen=True, slots=True)
class SystemOneModel:
    model_id: str
    canonical_id: str
    zdr: bool
    training: bool
    limited_regions: bool
    context_limit: int
    input_limit: int
    input_price_nusd_per_token: int
    output_price_nusd_per_token: int = 0
    long_context_threshold: int | None = None
    long_context_input_price_nusd_per_token: int | None = None

    def estimate_cost_nusd(self, input_tokens: int, output_tokens: int = 0) -> int:
        if any(type(v) is not int or v < 0 for v in (input_tokens, output_tokens)):
            raise ValueError("token counts must be nonnegative integers")
        price = self.input_price_nusd_per_token
        if self.long_context_threshold is not None and input_tokens > self.long_context_threshold:
            price = self.long_context_input_price_nusd_per_token or price
        return input_tokens * price + output_tokens * self.output_price_nusd_per_token


SYSTEMONE_MODELS: Mapping[str, SystemOneModel] = MappingProxyType(
    {
        "jev-1.14": SystemOneModel(
            "jev-1.14", "typesafe/jev-1.14.0", True, False, True, 64_000, 64_000, 42
        ),
        "gpt-6-luna-decision": SystemOneModel(
            "gpt-6-luna-decision",
            "openai/gpt-6-luna",
            False,
            False,
            False,
            1_050_000,
            922_000,
            100,
            long_context_threshold=272_000,
            long_context_input_price_nusd_per_token=200,
        ),
        "gemini-decision-1": SystemOneModel(
            "gemini-decision-1",
            "google/gemini-decision-1",
            False,
            False,
            False,
            262_144,
            262_144,
            100,
        ),
    }
)


class SystemOneError(Exception):
    """Only safe metadata is retained; never attach an HTTP request/response."""

    def __init__(
        self,
        code: str = "systemone_error",
        *,
        http_status: int | None = None,
        request_id: str | None = None,
        model: str | None = None,
        delivery_state: DeliveryState = "not_sent",
        retryable: bool = False,
        region_restricted: bool = False,
    ) -> None:
        self.code = code if re.fullmatch(r"[a-z_]{1,64}", code) else "systemone_error"
        self.http_status = http_status
        self.request_id = request_id if request_id and _SAFE_ID.fullmatch(request_id) else None
        self.model = model if isinstance(model, str) and model in SYSTEMONE_MODELS else None
        self.delivery_state = (
            delivery_state
            if delivery_state in {"not_sent", "sent_unknown", "completed"}
            else "not_sent"
        )
        self.retryable = False if self.delivery_state == "sent_unknown" else retryable
        self.region_restricted = region_restricted
        super().__init__(f"SystemOne request failed ({self.code})")


class ZdrPolicyViolationError(SystemOneError):
    """A model has not been verified for the configured retention policy."""


class SystemOneConfigError(SystemOneError):
    """Invalid local configuration; nothing was sent."""


class SystemOneValidationError(SystemOneError):
    """Request or provider response failed the frozen wire contract."""


class SystemOneTransportError(SystemOneError):
    """A connection, timeout, or transport failure with uncertain delivery."""


class SystemOneHTTPError(SystemOneError):
    """Non-success HTTP status, without the provider's raw error message."""


def validate_model(
    model: str,
    *,
    strict_zdr: bool = True,
    allow_non_zdr_models: bool = False,
) -> SystemOneModel:
    spec = SYSTEMONE_MODELS.get(model) if isinstance(model, str) else None
    if (strict_zdr or not allow_non_zdr_models) and (spec is None or not spec.zdr):
        raise ZdrPolicyViolationError("zdr_policy_violation", model=model)
    if spec is None:
        raise SystemOneConfigError("unknown_model")
    return spec


@dataclass(frozen=True, slots=True)
class SystemOneConfig:
    model: str = "jev-1.14"
    strict_zdr: bool = True
    allow_non_zdr_models: bool = False
    endpoint: str = field(default=DEFAULT_SYSTEMONE_ENDPOINT, repr=False)
    timeout: float | httpx.Timeout = 30.0
    total_timeout: float = 30.0
    proxy: str | None = field(default=None, repr=False)
    uds: str | None = field(default=None, repr=False)
    max_connections: int = 20
    max_keepalive_connections: int = 10
    max_response_bytes: int = 4 * 1024 * 1024

    def __post_init__(self) -> None:
        validate_model(
            self.model, strict_zdr=self.strict_zdr, allow_non_zdr_models=self.allow_non_zdr_models
        )
        valid = False
        try:
            url = urlsplit(self.endpoint)
            valid = (
                self.endpoint in ALLOWED_SYSTEMONE_ENDPOINTS
                and url.scheme == "https"
                and not url.query
                and not url.fragment
                and not url.username
                and not url.password
            )
        except (TypeError, ValueError):
            pass
        if not valid:
            raise SystemOneConfigError("invalid_endpoint")
        try:
            validate_proxy(self.proxy)
        except ValueError:
            raise SystemOneConfigError("invalid_proxy") from None
        if self.uds and self.proxy:
            raise SystemOneConfigError("conflicting_transport_options")
        if (
            type(self.strict_zdr) is not bool
            or type(self.allow_non_zdr_models) is not bool
            or type(self.max_connections) is not int
            or self.max_connections < 1
            or type(self.max_keepalive_connections) is not int
            or not 0 <= self.max_keepalive_connections <= self.max_connections
            or type(self.max_response_bytes) is not int
            or self.max_response_bytes < 1
        ):
            raise SystemOneConfigError("invalid_configuration")
        values = (
            [self.timeout.connect, self.timeout.read, self.timeout.write, self.timeout.pool]
            if isinstance(self.timeout, httpx.Timeout)
            else [self.timeout]
        )
        if any(
            type(v) not in (int, float) or not math.isfinite(v) or v <= 0
            for v in [*values, self.total_timeout]
        ):
            raise SystemOneConfigError("invalid_timeout")


@dataclass(frozen=True, slots=True)
class SystemOneUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_nusd: int = 0
    list_cost_usd: float | None = None
    allowance: float | None = None
    provider_cost_usd: float | None = None


@dataclass(frozen=True, slots=True)
class NoulResult:
    model: str
    scores: Mapping[str, float]
    usage: SystemOneUsage
    request_id: str | None = None
    elapsed_ms: float = 0.0

    @property
    def answers(self) -> Mapping[str, float]:
        return self.scores


@dataclass(frozen=True, slots=True)
class ChoiceResult:
    model: str
    question_id: str
    choice: str
    confidence: float
    probabilities: Mapping[str, float]
    usage: SystemOneUsage
    request_id: str | None = None
    elapsed_ms: float = 0.0


class _Secret:
    __slots__ = ("value",)

    def __init__(self, value: str) -> None:
        self.value = value

    def __repr__(self) -> str:
        return "<redacted>"

    __str__ = __repr__


def _probability(value: Any) -> float:
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise ValueError
    return float(value)


def _money(value: Any) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or value < 0 or not math.isfinite(value):
        raise ValueError
    return float(value)


def _usage(data: Any, spec: SystemOneModel) -> SystemOneUsage:
    if not isinstance(data, dict):
        raise ValueError
    inp, out = data.get("input_tokens"), data.get("output_tokens")
    if type(inp) is not int or type(out) is not int or inp < 0 or out < 0:
        raise ValueError
    opencode = data.get("opencode", {})
    if not isinstance(opencode, dict):
        raise ValueError
    return SystemOneUsage(
        inp,
        out,
        spec.estimate_cost_nusd(inp, out),
        _money(opencode.get("list_cost")),
        _money(opencode.get("allowance")),
        _money(data.get("cost")),
    )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError


class _Codec:
    def __init__(self, api_key: str, config: SystemOneConfig) -> None:
        if (
            not isinstance(api_key, str)
            or not api_key
            or any(ord(c) < 33 or ord(c) > 126 for c in api_key)
        ):
            raise SystemOneConfigError("invalid_api_key")
        _install_log_guard()
        self._secret = _Secret(api_key)
        self.config = config

    @property
    def model(self) -> str:
        return self.config.model

    @property
    def model_spec(self) -> SystemOneModel:
        return self._model(None)

    def __repr__(self) -> str:
        return f"{type(self).__name__}(model={self.model!r})"

    def _model(self, model: str | None) -> SystemOneModel:
        return validate_model(
            self.config.model if model is None else model,
            strict_zdr=self.config.strict_zdr,
            allow_non_zdr_models=self.config.allow_non_zdr_models,
        )

    def _payload(
        self,
        state: str,
        questions: Mapping[str, Any],
        model: str | None,
    ) -> tuple[dict[str, Any], SystemOneModel]:
        spec = self._model(model)  # Must run even for invalid/empty questions.
        if not isinstance(state, str) or not isinstance(questions, Mapping) or not questions:
            raise SystemOneValidationError("invalid_request", model=spec.model_id)
        checked: dict[str, Any] = {}
        for qid, question in questions.items():
            if (
                not isinstance(qid, str)
                or not qid
                or not isinstance(question, Mapping)
                or not isinstance(question.get("instructions"), str)
                or not question["instructions"].strip()
            ):
                raise SystemOneValidationError("invalid_question", model=spec.model_id)
            q = dict(question)
            if q.get("type") == "noul" and set(q) == {"type", "instructions"}:
                checked[qid] = q
            elif q.get("type") == "choice" and set(q) == {"type", "instructions", "criteria"}:
                criteria = q["criteria"]
                if (
                    not isinstance(criteria, Mapping)
                    or len(criteria) < 2
                    or any(
                        not isinstance(k, str) or not k or not isinstance(v, str) or not v.strip()
                        for k, v in criteria.items()
                    )
                ):
                    raise SystemOneValidationError("invalid_criteria", model=spec.model_id)
                q["criteria"] = dict(criteria)
                checked[qid] = q
            else:
                raise SystemOneValidationError("invalid_question", model=spec.model_id)
        if len(checked) > 1 and any(q["type"] != "noul" for q in checked.values()):
            raise SystemOneValidationError("mixed_question_types", model=spec.model_id)
        payload = {"model": spec.model_id, "state": state, "questions": checked}
        # A conservative UTF-8 byte ceiling is also a safe bound on tokenizer
        # input, including JSON framing. Reserve space for provider framing.
        encoded_size = None
        try:
            encoded_size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        except (ValueError, UnicodeError, TypeError):
            pass
        if encoded_size is None:
            raise SystemOneValidationError("invalid_request", model=spec.model_id)
        if encoded_size >= spec.input_limit - 512:
            raise SystemOneValidationError("input_limit_exceeded", model=spec.model_id)
        return payload, spec

    def _response_headers(self, response: httpx.Response, spec: SystemOneModel) -> None:
        encoding = response.headers.get("content-encoding", "").strip().lower()
        if encoding not in {"", "identity"}:
            raise SystemOneValidationError(
                "unsupported_content_encoding",
                model=spec.model_id,
                http_status=response.status_code,
                delivery_state="completed",
            )

    def _append_raw(
        self,
        body: bytearray,
        chunk: bytes,
        spec: SystemOneModel,
        status: int,
        request_id: str | None,
    ) -> None:
        if len(chunk) > self.config.max_response_bytes - len(body):
            raise SystemOneValidationError(
                "response_too_large",
                model=spec.model_id,
                http_status=status,
                request_id=request_id,
                delivery_state="completed",
            )
        body.extend(chunk)

    def _timeout(self) -> httpx.Timeout:
        timeout = httpx.Timeout(self.config.timeout)
        return httpx.Timeout(
            **{
                key: min(value, self.config.total_timeout)
                for key, value in timeout.as_dict().items()
            }
        )

    def _request_id(self, headers: httpx.Headers) -> str | None:
        for name in ("x-request-id", "cf-ray"):
            value = headers.get(name)
            if value and _SAFE_ID.fullmatch(value) and self._secret.value not in value:
                return value
        return None

    def _decode(
        self,
        body: bytes,
        status: int,
        request_id: str | None,
        payload: dict[str, Any],
        spec: SystemOneModel,
        elapsed_ms: float,
    ) -> NoulResult | ChoiceResult:
        meta = dict(
            model=spec.model_id,
            http_status=status,
            request_id=request_id,
            delivery_state="completed",
        )
        data = None
        try:
            data = json.loads(
                body, object_pairs_hook=_unique_object, parse_constant=_reject_constant
            )
        except (ValueError, UnicodeError, RecursionError):
            pass
        if not 200 <= status < 300:
            # Examine the error locally, but never retain or echo it.
            signal = json.dumps(data, ensure_ascii=True).lower() if data is not None else ""
            region = status in (403, 451) and any(
                word in signal for word in ("region", "country", "countries", "geograph")
            )
            code = (
                "region_restricted"
                if region
                else "auth_failed"
                if status in (401, 403)
                else "rate_limited"
                if status == 429
                else "http_error"
            )
            raise SystemOneHTTPError(
                code,
                **meta,
                region_restricted=region,
                retryable=not region and (status in (408, 429) or status >= 500),
            )
        result = None
        try:
            if not isinstance(data, dict) or data.get("model") != spec.model_id:
                raise ValueError
            answers = data.get("answers")
            questions = payload["questions"]
            if not isinstance(answers, dict) or set(answers) != set(questions):
                raise ValueError
            usage = _usage(data.get("usage"), spec)
            first = next(iter(questions))
            if questions[first]["type"] == "noul":
                scores = {}
                for qid, answer in answers.items():
                    if not isinstance(answer, dict) or answer.get("type") != "noul":
                        raise ValueError
                    scores[qid] = _probability(answer.get("noul"))
                result = NoulResult(
                    spec.model_id, MappingProxyType(scores), usage, request_id, elapsed_ms
                )
            else:
                answer = answers[first]
                if not isinstance(answer, dict) or answer.get("type") != "choice":
                    raise ValueError
                criteria = questions[first]["criteria"]
                choice = answer.get("choice")
                if not isinstance(choice, str) or choice not in criteria:
                    raise ValueError
                confidence = _probability(answer.get("confidence"))
                raw = answer.get("probabilities")
                if not isinstance(raw, dict) or set(raw) != set(criteria):
                    raise ValueError
                probabilities = {key: _probability(value) for key, value in raw.items()}
                if abs(math.fsum(probabilities.values()) - 1.0) > 0.05:
                    raise ValueError
                result = ChoiceResult(
                    spec.model_id,
                    first,
                    choice,
                    confidence,
                    MappingProxyType(probabilities),
                    usage,
                    request_id,
                    elapsed_ms,
                )
        except (ValueError, TypeError, KeyError, OverflowError):
            pass
        if result is None:
            raise SystemOneValidationError("invalid_response", **meta)
        return result

    def _log(
        self,
        payload: dict[str, Any],
        elapsed: float,
        error: SystemOneError | None,
        request_id: str | None = None,
        status: int | None = None,
    ) -> None:
        _LOG.info(
            "systemone_request",
            extra={
                "event": "systemone_request",
                "model": payload["model"],
                "question_count": len(payload["questions"]),
                "elapsed_ms": elapsed,
                "http_status": error.http_status if error else status,
                "error_code": error.code if error else None,
                "request_id": error.request_id if error else request_id,
            },
        )


def _transport_error(exc: Exception, model: str) -> SystemOneTransportError:
    not_sent = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
    return SystemOneTransportError(
        "timeout" if isinstance(exc, (httpx.TimeoutException, TimeoutError)) else "transport_error",
        model=model,
        delivery_state="not_sent" if not_sent else "sent_unknown",
        retryable=not_sent,
    )


def _noul_questions(questions: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(questions, Mapping):
        return questions
    return {
        key: {"type": "noul", "instructions": value} if isinstance(value, str) else value
        for key, value in questions.items()
    }


class AsyncSystemOneDecisionClient(_Codec):
    """Pooled asynchronous client. Close with ``async with`` or ``aclose()``.

    ``cancel_event`` is an asyncio.Event. Cancellation propagates as
    asyncio.CancelledError and never becomes a retry or lexical fallback.
    """

    def __init__(
        self,
        api_key: str,
        *,
        config: SystemOneConfig | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        **options: Any,
    ) -> None:
        if config is not None and options:
            raise SystemOneConfigError("conflicting_configuration")
        super().__init__(api_key, config or SystemOneConfig(**options))
        c = self.config
        if transport is not None and (c.proxy or c.uds):
            raise SystemOneConfigError("conflicting_transport_options")
        limits = httpx.Limits(
            max_connections=c.max_connections, max_keepalive_connections=c.max_keepalive_connections
        )
        error = None
        try:
            adapter = transport or httpx.AsyncHTTPTransport(
                verify=True,
                trust_env=False,
                limits=limits,
                proxy=None,
                uds=c.uds,
                retries=0,
            )
            self._http = httpx.AsyncClient(
                transport=adapter,
                cookies=no_cookie_jar(),
                **({"proxy": c.proxy} if c.proxy else {}),
                timeout=self._timeout(),
                limits=limits,
                verify=True,
                follow_redirects=False,
                trust_env=False,
            )
        except Exception:
            error = SystemOneConfigError("invalid_transport_configuration")
        if error:
            raise error

    async def __aenter__(self) -> AsyncSystemOneDecisionClient:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def noul(
        self,
        state: str,
        questions: Mapping[str, Any],
        *,
        model: str | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> NoulResult:
        payload, spec = self._payload(state, _noul_questions(questions), model)
        if any(q["type"] != "noul" for q in payload["questions"].values()):
            raise SystemOneValidationError("invalid_question", model=spec.model_id)
        return await self._request(payload, spec, cancel_event)

    async def choice(
        self,
        state: str,
        criteria: Mapping[str, str],
        *,
        instructions: str = "Choose the best evidence for the query.",
        question_id: str = "best_evidence",
        model: str | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> ChoiceResult:
        payload, spec = self._payload(
            state,
            {
                question_id: {
                    "type": "choice",
                    "instructions": instructions,
                    "criteria": criteria,
                }
            },
            model,
        )
        return await self._request(payload, spec, cancel_event)

    async def _request(
        self, payload: dict[str, Any], spec: SystemOneModel, cancel_event: asyncio.Event | None
    ) -> Any:
        if cancel_event is None:
            return await self._send(payload, spec)
        if cancel_event.is_set():
            raise asyncio.CancelledError
        request = asyncio.create_task(self._send(payload, spec, cancel_event))
        cancellation = asyncio.create_task(cancel_event.wait())
        try:
            await asyncio.wait((request, cancellation), return_when=asyncio.FIRST_COMPLETED)
            if cancel_event.is_set():
                raise asyncio.CancelledError
            return await request
        finally:
            for task in (request, cancellation):
                if not task.done():
                    task.cancel()
            await asyncio.gather(request, cancellation, return_exceptions=True)

    async def _send(
        self,
        payload: dict[str, Any],
        spec: SystemOneModel,
        cancel_event: asyncio.Event | None = None,
    ) -> Any:
        try:
            async with asyncio.timeout(self.config.total_timeout):
                return await self._send_with_deadline(payload, spec, cancel_event)
        except TimeoutError:
            raise SystemOneTransportError(
                "total_timeout", model=spec.model_id, delivery_state="sent_unknown"
            ) from None

    async def _send_with_deadline(
        self, payload: dict[str, Any], spec: SystemOneModel, cancel_event: asyncio.Event | None
    ) -> Any:
        start = time.monotonic()
        error = None
        result = None
        status = None
        request_id = None
        try:
            async with self._http.stream(
                "POST",
                self.config.endpoint,
                json=payload,
                headers={
                    "Authorization": f"Bearer {self._secret.value}",
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
            ) as response:
                status, request_id = response.status_code, self._request_id(response.headers)
                self._response_headers(response, spec)
                body = bytearray()
                # No chunk aggregator: check each wire read, including slow drips.
                async for chunk in response.aiter_raw():
                    if cancel_event is not None and cancel_event.is_set():
                        raise asyncio.CancelledError
                    if time.monotonic() - start >= self.config.total_timeout:
                        raise SystemOneTransportError(
                            "total_timeout", model=spec.model_id, delivery_state="sent_unknown"
                        )
                    self._append_raw(body, chunk, spec, status, request_id)
                result = self._decode(
                    bytes(body),
                    status,
                    request_id,
                    payload,
                    spec,
                    (time.monotonic() - start) * 1000,
                )
        except SystemOneError as exc:
            error = exc
        except Exception as exc:
            error = _transport_error(exc, spec.model_id)
        self._log(payload, (time.monotonic() - start) * 1000, error, request_id, status)
        if error:
            raise error from None
        return result


class SystemOneDecisionClient(_Codec):
    """Synchronous pooled client, sharing the asynchronous client's codecs.

    A threading.Event (or compatible is_set object) can cancel before sending
    and between response chunks. A blocking socket read is bounded by timeout;
    use the asynchronous client for immediate cancellation during I/O.
    """

    def __init__(
        self,
        api_key: str,
        *,
        config: SystemOneConfig | None = None,
        transport: httpx.BaseTransport | None = None,
        **options: Any,
    ) -> None:
        if config is not None and options:
            raise SystemOneConfigError("conflicting_configuration")
        super().__init__(api_key, config or SystemOneConfig(**options))
        c = self.config
        if transport is not None and (c.proxy or c.uds):
            raise SystemOneConfigError("conflicting_transport_options")
        limits = httpx.Limits(
            max_connections=c.max_connections, max_keepalive_connections=c.max_keepalive_connections
        )
        error = None
        try:
            adapter = transport or httpx.HTTPTransport(
                verify=True,
                trust_env=False,
                limits=limits,
                proxy=None,
                uds=c.uds,
                retries=0,
            )
            self._http = httpx.Client(
                transport=adapter,
                cookies=no_cookie_jar(),
                **({"proxy": c.proxy} if c.proxy else {}),
                timeout=self._timeout(),
                limits=limits,
                verify=True,
                follow_redirects=False,
                trust_env=False,
            )
        except Exception:
            error = SystemOneConfigError("invalid_transport_configuration")
        if error:
            raise error

    def __enter__(self) -> SystemOneDecisionClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def noul(
        self,
        state: str,
        questions: Mapping[str, Any],
        *,
        model: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> NoulResult:
        payload, spec = self._payload(state, _noul_questions(questions), model)
        if any(q["type"] != "noul" for q in payload["questions"].values()):
            raise SystemOneValidationError("invalid_question", model=spec.model_id)
        return self._send(payload, spec, cancel_event)

    def choice(
        self,
        state: str,
        criteria: Mapping[str, str],
        *,
        instructions: str = "Choose the best evidence for the query.",
        question_id: str = "best_evidence",
        model: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ChoiceResult:
        payload, spec = self._payload(
            state,
            {
                question_id: {
                    "type": "choice",
                    "instructions": instructions,
                    "criteria": criteria,
                }
            },
            model,
        )
        return self._send(payload, spec, cancel_event)

    def _send(
        self, payload: dict[str, Any], spec: SystemOneModel, cancel_event: threading.Event | None
    ) -> Any:
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError
        # A sync transport cannot be interrupted portably while inside socket I/O.
        # Bound the caller's entire wait; the worker stops at its next wire read,
        # closes the response, and never retries. Per-I/O timeouts are also capped.
        done, stop = threading.Event(), threading.Event()
        outcome: list[Any] = []

        def run() -> None:
            try:
                outcome.append(self._send_with_deadline(payload, spec, cancel_event, stop))
            except BaseException as exc:
                outcome.append(exc)
            finally:
                done.set()

        worker = threading.Thread(target=run, name="systemone-request", daemon=True)
        worker.start()
        if not done.wait(self.config.total_timeout):
            stop.set()
            raise SystemOneTransportError(
                "total_timeout", model=spec.model_id, delivery_state="sent_unknown"
            )
        result = outcome[0]
        if isinstance(result, BaseException):
            raise result from None
        return result

    def _send_with_deadline(
        self,
        payload: dict[str, Any],
        spec: SystemOneModel,
        cancel_event: threading.Event | None,
        stop: threading.Event,
    ) -> Any:
        start = time.monotonic()
        error = None
        result = None
        status = None
        request_id = None
        try:
            with self._http.stream(
                "POST",
                self.config.endpoint,
                json=payload,
                headers={
                    "Authorization": f"Bearer {self._secret.value}",
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
            ) as response:
                status, request_id = response.status_code, self._request_id(response.headers)
                self._response_headers(response, spec)
                body = bytearray()
                for chunk in response.iter_raw():
                    if stop.is_set() or (cancel_event is not None and cancel_event.is_set()):
                        raise asyncio.CancelledError
                    if time.monotonic() - start >= self.config.total_timeout:
                        raise SystemOneTransportError(
                            "total_timeout", model=spec.model_id, delivery_state="sent_unknown"
                        )
                    self._append_raw(body, chunk, spec, status, request_id)
                result = self._decode(
                    bytes(body),
                    status,
                    request_id,
                    payload,
                    spec,
                    (time.monotonic() - start) * 1000,
                )
        except SystemOneError as exc:
            error = exc
        except Exception as exc:
            error = _transport_error(exc, spec.model_id)
        if cancel_event is not None and cancel_event.is_set():
            raise asyncio.CancelledError
        self._log(payload, (time.monotonic() - start) * 1000, error, request_id, status)
        if error:
            raise error from None
        return result
