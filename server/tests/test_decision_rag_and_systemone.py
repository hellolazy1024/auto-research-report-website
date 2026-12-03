"""Offline contracts for SystemOne, deterministic trees, and local DecisionRAG.

All HTTP uses MockTransport or an in-memory httpcore network backend. Socket/DNS guards fail closed, clocks are
injected, and concurrency is coordinated with events rather than elapsed time.
Async scenarios use asyncio.run so no optional pytest plugin is required.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import math
import re
import socket
import sqlite3
import threading
import time
import tracemalloc
from collections import Counter
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import httpcore
import httpx
import pytest

from research_workbench.retrieval import decision_rag, systemone_client
from research_workbench.retrieval.decision_rag import (
    CircuitBreaker,
    ConversationalNotepad,
    DecisionRAGConfig,
    DecisionRAGEngine,
    LocalFTS5Index,
    SourceAccessPolicy,
    build_safe_fts5_query,
    partition_candidates_into_batches,
)
from research_workbench.retrieval.systemone_client import (
    ALLOWED_SYSTEMONE_ENDPOINTS,
    DEFAULT_SYSTEMONE_API_ENDPOINT,
    DEFAULT_SYSTEMONE_ENDPOINT,
    SYSTEMONE_MODELS,
    AsyncSystemOneDecisionClient,
    ChoiceResult,
    NoulResult,
    SystemOneConfig,
    SystemOneConfigError,
    SystemOneDecisionClient,
    SystemOneError,
    SystemOneHTTPError,
    SystemOneTransportError,
    SystemOneValidationError,
    ZdrPolicyViolationError,
    validate_model,
)
from research_workbench.retrieval.tree_builder import (
    MAX_INPUT_BYTES,
    MAX_JSON_DEPTH,
    MAX_TREE_NODES,
    TOKENIZER_VERSION,
    KBTree,
    _json_value,
    build_notes_tree,
    build_report_tree,
    build_routing_summary,
    build_search_text,
    build_session_tree,
    estimate_tokens,
    merge_trees,
)

ROOT = Path(__file__).resolve().parents[2]
API_KEY = "sk-test-never-leak-999999"
PRIVATE_STATE = "PRIVATE state: unpublished accelerator measurements 83971"
PRIVATE_INSTRUCTIONS = "PRIVATE instructions: compare proprietary experiment 24689"
PRIVATE_ERROR = "PRIVATE raw provider error: confidential diagnostic 71829"
SECRETS = (API_KEY, PRIVATE_STATE, PRIVATE_INSTRUCTIONS, PRIVATE_ERROR)
RAY = "a6301faa0cfe184d-NRT"

# Frozen provider envelope, including billing metadata that is not a score.
# List price is 389 input tokens * 42 nano-USD; allowance covers provider cost.
FROZEN_USAGE = {
    "input_tokens": 389,
    "output_tokens": 0,
    "cost": 0,
    "opencode": {
        "billing_source": "allowance",
        "list_cost": 0.000016338,
        "allowance": 0.000016338,
        "tokens": {
            "input": 389,
            "output": 0,
            "reasoning": 0,
            "cache_read": 0,
            "cache_write_5m": 0,
            "cache_write_1h": 0,
        },
    },
}
FROZEN_NOUL = {
    "model": "jev-1.14",
    "answers": {"q": {"type": "noul", "noul": 0.875}},
    "usage": FROZEN_USAGE,
}
FROZEN_CHOICE = {
    "model": "jev-1.14",
    "answers": {
        "best_evidence": {
            "type": "choice",
            "choice": "a",
            "confidence": 0.9,
            "probabilities": {"a": 0.75, "b": 0.25},
        }
    },
    "usage": FROZEN_USAGE,
}
REPORT_PATHS = (
    "public/word-reports/topic-reports/aclgraph/"
    "6dd5554a521e6faeb3477353dd6258a54089733402109dec9c3555eb67ba1d66/report.json",
    "public/word-reports/2026-11-26/"
    "c26613d67c825470d65ba07a533739ccf5e75ba3d347a43a05eb715d854b5605/report.json",
    "public/data/normal/report.json",
    "src/pages/aclgraph-dynamic-report.json",
)


class FakeClock:
    def __init__(self, now=1_800_000_000.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


@pytest.fixture(autouse=True)
def offline_and_fixed_timing(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Live network/DNS access is forbidden in this suite")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)
    # Replace module references, never the process-wide clock used by asyncio.
    timing = SimpleNamespace(monotonic=lambda: 1234.0)
    monkeypatch.setattr(systemone_client, "time", timing)
    monkeypatch.setattr(decision_rag, "time", timing)


@pytest.fixture(params=("sync", "async"))
def client_kind(request):
    return request.param


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def index():
    with LocalFTS5Index() as local:
        yield local


def wire_response(body=None, *, status=200, headers=None, raw=None):
    if raw is None:
        raw = json.dumps(FROZEN_NOUL if body is None else body, ensure_ascii=False).encode()
    return httpx.Response(
        status,
        stream=httpx.ByteStream(raw),
        headers={"content-type": "application/json", **(headers or {})},
    )


def invoke_client(
    kind,
    handler,
    *,
    method="noul",
    state=PRIVATE_STATE,
    arguments=None,
    options=None,
    representations=None,
    **kwargs,
):
    if arguments is None:
        arguments = {"q": PRIVATE_INSTRUCTIONS} if method == "noul" else {"a": "One", "b": "Two"}
    options = options or {}

    def observe(client):
        if representations is not None:
            representations.extend((str(client), repr(client)))

    if kind == "sync":
        with SystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(handler), **options
        ) as c:
            observe(c)
            return getattr(c, method)(state, arguments, **kwargs)

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(handler), **options
        ) as c:
            observe(c)
            return await getattr(c, method)(state, arguments, **kwargs)

    return asyncio.run(run())


class DecisionOracle:
    """A wire-level deterministic provider, not a replacement for engine logic."""

    def __init__(self, *, scores=None, score=None, choice=None):
        self.payloads = []
        self.scores = scores or {}
        self.score = score
        self.choice = choice

    def __call__(self, request):
        assert request.method == "POST"
        assert str(request.url) == DEFAULT_SYSTEMONE_ENDPOINT
        assert request.headers["authorization"] == f"Bearer {API_KEY}"
        payload = json.loads(request.content)
        assert payload["model"] == "jev-1.14"
        self.payloads.append(payload)
        state = json.loads(payload["state"])
        questions = payload["questions"]
        answers = {}
        for qid, question in questions.items():
            if question["type"] == "noul":
                value = self.score(state, qid) if self.score else self.scores.get(qid, 0.9)
                answers[qid] = {"type": "noul", "noul": value}
            else:
                keys = tuple(question["criteria"])
                probabilities = (
                    self.choice(state, keys)
                    if self.choice
                    else dict.fromkeys(keys, 1.0 / len(keys))
                )
                winner = max(keys, key=probabilities.__getitem__)
                answers[qid] = {
                    "type": "choice",
                    "choice": winner,
                    "confidence": probabilities[winner],
                    "probabilities": probabilities,
                }
        return wire_response(
            {"model": payload["model"], "answers": answers, "usage": FROZEN_USAGE},
            headers={"x-request-id": f"offline-{len(self.payloads)}"},
        )


def make_tree(pages=None, *, report_id="fixture", study_id="study-a", **kwargs):
    pages = pages if pages is not None else [("Page", ["needle evidence"])]
    return build_report_tree(
        {
            "title": f"Document {report_id}",
            "version": "v1",
            "sections": [
                {"id": f"page-{i}", "title": title, "paragraphs": paragraphs}
                for i, (title, paragraphs) in enumerate(pages)
            ],
        },
        report_id=report_id,
        study_id=study_id,
        **kwargs,
    )


def make_engine(tree, client, clock, **kwargs):
    kwargs.setdefault("policy", SourceAccessPolicy(clock=clock))
    kwargs.setdefault("notepad", ConversationalNotepad(clock=clock))
    kwargs.setdefault("circuit_breaker", CircuitBreaker(clock=clock))
    return DecisionRAGEngine(tree, client, **kwargs)


def resolve_pointer(document, pointer):
    value = document
    if pointer:
        assert pointer.startswith("/")
        for part in pointer[1:].split("/"):
            assert not re.search(r"~(?![01])", part), pointer
            key = part.replace("~1", "/").replace("~0", "~")
            value = value[int(key)] if isinstance(value, list) else value[key]
    return value


def assert_no_leak(*values):
    for value in values:
        for secret in SECRETS:
            assert secret not in str(value)


def test_noul_exact_payload_and_frozen_jev_usage(client_kind):
    requests = []
    body = deepcopy(FROZEN_NOUL)
    body["answers"] = {
        "zero": {"type": "noul", "noul": 0},
        "one": {"type": "noul", "noul": 1},
        "fraction": {"type": "noul", "noul": 0.875},
    }

    def handler(request):
        requests.append(request)
        return wire_response(body, headers={"x-request-id": "frozen-jev-389"})

    result = invoke_client(
        client_kind,
        handler,
        arguments={
            "zero": PRIVATE_INSTRUCTIONS,
            "one": {"type": "noul", "instructions": "Is this relevant?"},
            "fraction": "Assess evidence.",
        },
    )
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == DEFAULT_SYSTEMONE_ENDPOINT
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    assert request.headers["accept"] == "application/json"
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {
        "model": "jev-1.14",
        "state": PRIVATE_STATE,
        "questions": {
            "zero": {"type": "noul", "instructions": PRIVATE_INSTRUCTIONS},
            "one": {"type": "noul", "instructions": "Is this relevant?"},
            "fraction": {"type": "noul", "instructions": "Assess evidence."},
        },
    }
    assert isinstance(result, NoulResult)
    assert result.model == "jev-1.14"
    assert result.scores == {"zero": 0.0, "one": 1.0, "fraction": 0.875}
    assert all(type(value) is float for value in result.scores.values())
    assert result.answers is result.scores
    assert result.request_id == "frozen-jev-389"
    assert result.elapsed_ms == 0.0
    usage = result.usage
    assert (usage.input_tokens, usage.output_tokens) == (389, 0)
    assert type(usage.estimated_cost_nusd) is int
    assert usage.estimated_cost_nusd == 389 * 42 == 16_338
    assert usage.list_cost_usd == 0.000016338
    assert usage.allowance == 0.000016338
    assert usage.provider_cost_usd == 0.0
    with pytest.raises(TypeError):
        result.scores["zero"] = 1.0


def test_choice_exact_payload_and_frozen_response(client_kind):
    requests = []
    body = deepcopy(FROZEN_CHOICE)
    body["answers"]["rank"] = body["answers"].pop("best_evidence")

    def handler(request):
        requests.append(json.loads(request.content))
        return wire_response(body)

    result = invoke_client(
        client_kind,
        handler,
        method="choice",
        arguments={"a": "Primary source", "b": "Secondary source"},
        instructions=PRIVATE_INSTRUCTIONS,
        question_id="rank",
    )
    assert requests == [
        {
            "model": "jev-1.14",
            "state": PRIVATE_STATE,
            "questions": {
                "rank": {
                    "type": "choice",
                    "instructions": PRIVATE_INSTRUCTIONS,
                    "criteria": {"a": "Primary source", "b": "Secondary source"},
                }
            },
        }
    ]
    assert isinstance(result, ChoiceResult)
    assert (result.model, result.question_id, result.choice) == ("jev-1.14", "rank", "a")
    assert result.confidence == 0.9
    assert result.probabilities == {"a": 0.75, "b": 0.25}
    assert result.usage.estimated_cost_nusd == 16_338
    with pytest.raises(TypeError):
        result.probabilities["a"] = 0.0


@pytest.mark.parametrize("value", (0, 1, 0.0, 1.0, 0.375))
@pytest.mark.parametrize("field", ("noul", "confidence", "probabilities"))
def test_json_numeric_probabilities_accept_ints_and_floats(client_kind, field, value):
    body = deepcopy(FROZEN_NOUL if field == "noul" else FROZEN_CHOICE)
    answer = next(iter(body["answers"].values()))
    if field == "probabilities":
        answer[field] = {"a": value, "b": 1 - value}
    else:
        answer[field] = value
    result = invoke_client(
        client_kind,
        lambda request: wire_response(body),
        method="noul" if field == "noul" else "choice",
    )
    actual = (
        result.scores["q"]
        if field == "noul"
        else result.confidence
        if field == "confidence"
        else result.probabilities["a"]
    )
    assert actual == value
    assert type(actual) is float


@pytest.mark.parametrize(
    "value", (True, False, float("nan"), float("inf"), -float("inf"), -0.001, 1.001, None, "0.5")
)
@pytest.mark.parametrize("field", ("noul", "confidence", "probabilities"))
def test_json_probabilities_reject_bool_nonfinite_and_out_of_range(client_kind, field, value):
    body = deepcopy(FROZEN_NOUL if field == "noul" else FROZEN_CHOICE)
    answer = next(iter(body["answers"].values()))
    if field == "probabilities":
        answer[field]["a"] = value
    else:
        answer[field] = value
    with pytest.raises(SystemOneValidationError) as caught:
        invoke_client(
            client_kind,
            lambda request: wire_response(body),
            method="noul" if field == "noul" else "choice",
        )
    assert caught.value.code == "invalid_response"
    assert caught.value.delivery_state == "completed"


@pytest.mark.parametrize(
    "mutation",
    ("missing_id", "extra_id", "wrong_type", "missing_score", "wrong_model", "not_an_answer"),
)
@pytest.mark.parametrize("method", ("noul", "choice"))
def test_response_question_ids_types_and_models_are_exact(client_kind, method, mutation):
    body = deepcopy(FROZEN_NOUL if method == "noul" else FROZEN_CHOICE)
    qid = "q" if method == "noul" else "best_evidence"
    if mutation == "missing_id":
        body["answers"] = {}
    elif mutation == "extra_id":
        body["answers"]["unexpected"] = deepcopy(body["answers"][qid])
    elif mutation == "wrong_type":
        body["answers"][qid]["type"] = "choice" if method == "noul" else "noul"
    elif mutation == "missing_score":
        body["answers"][qid].pop("noul" if method == "noul" else "confidence")
    elif mutation == "wrong_model":
        body["model"] = "gpt-6-luna-decision"
    else:
        body["answers"][qid] = []
    with pytest.raises(SystemOneValidationError, match="invalid_response"):
        invoke_client(client_kind, lambda request: wire_response(body), method=method)


@pytest.mark.parametrize(
    "mutation",
    ("invalid_key", "bool_key", "missing_probability", "extra_probability", "low_sum", "high_sum"),
)
def test_choice_rejects_invalid_choices_and_probability_sets(client_kind, mutation):
    body = deepcopy(FROZEN_CHOICE)
    answer = body["answers"]["best_evidence"]
    if mutation == "invalid_key":
        answer["choice"] = "not-a-criterion"
    elif mutation == "bool_key":
        answer["choice"] = True
    elif mutation == "missing_probability":
        del answer["probabilities"]["b"]
    elif mutation == "extra_probability":
        answer["probabilities"]["c"] = 0
    else:
        answer["probabilities"] = {"a": 0.5, "b": 0.449 if mutation == "low_sum" else 0.551}
    with pytest.raises(SystemOneValidationError, match="invalid_response"):
        invoke_client(client_kind, lambda request: wire_response(body), method="choice")


@pytest.mark.parametrize("total", (0.96, 1.0, 1.04))
def test_choice_accepts_probability_sums_within_tolerance(client_kind, total):
    body = deepcopy(FROZEN_CHOICE)
    body["answers"]["best_evidence"]["probabilities"] = {"a": 0.5, "b": total - 0.5}
    result = invoke_client(client_kind, lambda request: wire_response(body), method="choice")
    assert math.fsum(result.probabilities.values()) == pytest.approx(total)


@pytest.mark.parametrize(
    ("headers", "expected"),
    (
        ({"x-request-id": "preferred-123", "cf-ray": RAY}, "preferred-123"),
        ({"cf-ray": RAY}, RAY),
        ({"x-request-id": "unsafe value", "cf-ray": RAY}, RAY),
        ({"x-request-id": API_KEY, "cf-ray": RAY}, RAY),
        ({"x-request-id": "x" * 161, "cf-ray": "unsafe value"}, None),
        ({}, None),
    ),
)
def test_request_id_extraction_precedence_and_cf_ray_fallback(client_kind, headers, expected):
    result = invoke_client(client_kind, lambda request: wire_response(headers=headers))
    assert result.request_id == expected


@pytest.mark.parametrize(
    "endpoint",
    (
        "https://example.invalid/systemone",
        "https://127.0.0.1/systemone",
        "http://169.254.169.254/latest/meta-data/",
        DEFAULT_SYSTEMONE_ENDPOINT.replace("https://", "http://"),
        DEFAULT_SYSTEMONE_ENDPOINT + "?secret=value",
        DEFAULT_SYSTEMONE_ENDPOINT + "#fragment",
        DEFAULT_SYSTEMONE_ENDPOINT.replace("https://", "https://user:password@"),
        DEFAULT_SYSTEMONE_ENDPOINT + "/",
        DEFAULT_SYSTEMONE_ENDPOINT.replace("opencode.ai", "opencode.ai.evil.invalid"),
        "//opencode.ai/inference/go/systemone/v1/systemone",
        "https://[invalid",
    ),
)
def test_endpoint_allowlist_rejects_ssrf_before_sending(client_kind, endpoint):
    calls = []
    with pytest.raises(SystemOneConfigError) as caught:
        invoke_client(
            client_kind,
            lambda request: calls.append(request),
            options={"endpoint": endpoint},
        )
    assert ALLOWED_SYSTEMONE_ENDPOINTS == frozenset(
        {DEFAULT_SYSTEMONE_ENDPOINT, DEFAULT_SYSTEMONE_API_ENDPOINT}
    )
    assert caught.value.code == "invalid_endpoint"
    assert caught.value.delivery_state == "not_sent"
    assert calls == []


@pytest.mark.parametrize("location", ("https://evil.invalid/steal", DEFAULT_SYSTEMONE_ENDPOINT))
def test_redirects_are_never_followed(client_kind, location):
    calls = []

    def handler(request):
        calls.append(request)
        return wire_response(status=302, headers={"location": location})

    with pytest.raises(SystemOneHTTPError) as caught:
        invoke_client(client_kind, handler)
    assert len(calls) == 1
    assert caught.value.http_status == 302
    assert caught.value.delivery_state == "completed"


@pytest.mark.parametrize("model", ("gpt-6-luna-decision", "gemini-decision-1", "unverified-model"))
@pytest.mark.parametrize("where", ("configuration", "noul_override", "choice_override"))
def test_default_strict_zdr_rejects_models_before_any_http_call(client_kind, model, where):
    calls = []
    with pytest.raises(ZdrPolicyViolationError) as caught:
        invoke_client(
            client_kind,
            lambda request: calls.append(request),
            method="choice" if where == "choice_override" else "noul",
            # An invalid request still must encounter the model policy first.
            arguments={},
            options={"model": model} if where == "configuration" else {},
            **({} if where == "configuration" else {"model": model}),
        )
    assert caught.value.code == "zdr_policy_violation"
    assert caught.value.delivery_state == "not_sent"
    assert calls == []


@pytest.mark.parametrize("strict,allow", ((True, True), (True, False), (False, False)))
def test_non_zdr_requires_both_explicit_opt_in_flags(strict, allow):
    with pytest.raises(ZdrPolicyViolationError):
        validate_model("gpt-6-luna-decision", strict_zdr=strict, allow_non_zdr_models=allow)
    assert validate_model("jev-1.14", strict_zdr=strict, allow_non_zdr_models=allow).zdr
    with pytest.raises(SystemOneConfigError, match="unknown_model"):
        validate_model("unknown", strict_zdr=False, allow_non_zdr_models=True)


@pytest.mark.parametrize(
    "tokens,price", ((0, 100), (389, 100), (272_000, 100), (272_001, 200), (922_000, 200))
)
def test_explicit_non_zdr_opt_in_and_tiered_integer_pricing(client_kind, tokens, price):
    calls = []
    body = deepcopy(FROZEN_NOUL)
    body["model"] = "gpt-6-luna-decision"
    body["usage"].update(input_tokens=tokens, output_tokens=17)

    def handler(request):
        calls.append(json.loads(request.content))
        return wire_response(body)

    result = invoke_client(
        client_kind,
        handler,
        options={"model": "gpt-6-luna-decision", "strict_zdr": False, "allow_non_zdr_models": True},
    )
    assert len(calls) == 1
    assert calls[0]["model"] == "gpt-6-luna-decision"
    assert result.usage.estimated_cost_nusd == tokens * price
    assert type(result.usage.estimated_cost_nusd) is int
    assert SYSTEMONE_MODELS["gpt-6-luna-decision"].estimate_cost_nusd(tokens, 17) == tokens * price


def test_model_registry_records_retention_context_and_exact_jev_price():
    jev = validate_model("jev-1.14")
    assert jev.canonical_id == "typesafe/jev-1.14.0"
    assert (jev.zdr, jev.training, jev.limited_regions) == (True, False, True)
    assert (jev.context_limit, jev.input_limit) == (64_000, 64_000)
    assert jev.estimate_cost_nusd(389, 99) == 16_338
    with pytest.raises(TypeError):
        SYSTEMONE_MODELS["unknown"] = jev


@pytest.mark.parametrize(
    "status,region,code,retryable",
    (
        (403, True, "region_restricted", False),
        (451, True, "region_restricted", False),
        (429, False, "rate_limited", True),
        (500, False, "http_error", True),
        (503, False, "http_error", True),
        (408, False, "http_error", True),
        (401, False, "auth_failed", False),
        (403, False, "auth_failed", False),
        (400, False, "http_error", False),
    ),
)
def test_http_failures_are_single_delivery_without_model_fallback(
    client_kind, status, region, code, retryable
):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return wire_response(
            {
                "error": {
                    "code": "limited_regions" if region else "failure",
                    "message": PRIVATE_ERROR,
                }
            },
            status=status,
            headers={"cf-ray": RAY},
        )

    with pytest.raises(SystemOneHTTPError) as caught:
        invoke_client(client_kind, handler)
    error = caught.value
    assert (error.code, error.http_status, error.request_id) == (code, status, RAY)
    assert error.region_restricted is region
    assert error.retryable is retryable
    assert error.delivery_state == "completed"
    assert [payload["model"] for payload in calls] == ["jev-1.14"]


@pytest.mark.parametrize(
    "error_type,delivery,code",
    (
        (httpx.ConnectError, "not_sent", "transport_error"),
        (httpx.ConnectTimeout, "not_sent", "timeout"),
        (httpx.PoolTimeout, "not_sent", "timeout"),
        (httpx.ReadTimeout, "sent_unknown", "timeout"),
        (httpx.WriteTimeout, "sent_unknown", "timeout"),
        (httpx.ReadError, "sent_unknown", "transport_error"),
        (httpx.WriteError, "sent_unknown", "transport_error"),
        (httpx.RemoteProtocolError, "sent_unknown", "transport_error"),
    ),
)
def test_transport_delivery_taxonomy_and_no_automatic_retry(
    client_kind, error_type, delivery, code
):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        raise error_type(" ".join(SECRETS), request=request)

    with pytest.raises(SystemOneTransportError) as caught:
        invoke_client(client_kind, handler)
    assert caught.value.code == code
    assert caught.value.delivery_state == delivery
    assert caught.value.retryable is (delivery == "not_sent")
    assert caught.value.http_status is None
    assert [payload["model"] for payload in calls] == ["jev-1.14"]


@pytest.mark.parametrize("failure", ("success", "http", "read", "connect", "validation"))
def test_client_exceptions_and_all_log_metadata_never_leak_secrets(client_kind, failure, caplog):
    representations = []
    caplog.set_level(logging.INFO)

    def handler(request):
        if failure in {"read", "connect"}:
            error_type = httpx.ReadTimeout if failure == "read" else httpx.ConnectError
            raise error_type(" ".join(SECRETS), request=request)
        if failure == "http":
            return wire_response({"error": " ".join(SECRETS)}, status=503)
        if failure == "validation":
            return wire_response(raw=" ".join(SECRETS).encode())
        return wire_response()

    if failure == "success":
        invoke_client(client_kind, handler, representations=representations)
    else:
        with pytest.raises(SystemOneError) as caught:
            invoke_client(client_kind, handler, representations=representations)
        representations.extend((str(caught.value), repr(caught.value)))
        assert not hasattr(caught.value, "request")
        assert not hasattr(caught.value, "response")
    assert_no_leak(
        *representations, caplog.text, *(repr(record.__dict__) for record in caplog.records)
    )
    events = [r for r in caplog.records if getattr(r, "event", None) == "systemone_request"]
    assert len(events) == 1
    assert events[0].model == "jev-1.14"
    assert events[0].question_count == 1


def test_error_metadata_sanitization():
    error = SystemOneError(
        PRIVATE_ERROR,
        request_id="unsafe\n" + API_KEY,
        model=PRIVATE_STATE,
        delivery_state=PRIVATE_INSTRUCTIONS,
    )
    assert (error.code, error.request_id, error.model, error.delivery_state) == (
        "systemone_error",
        None,
        None,
        "not_sent",
    )
    assert_no_leak(str(error), repr(error), repr(error.__dict__))


@pytest.mark.parametrize(
    "state,questions,code",
    (
        (None, {"q": "Evaluate"}, "invalid_request"),
        (PRIVATE_STATE, [], "invalid_request"),
        (PRIVATE_STATE, {}, "invalid_request"),
        (PRIVATE_STATE, {"": "Evaluate"}, "invalid_question"),
        (PRIVATE_STATE, {1: "Evaluate"}, "invalid_question"),
        (PRIVATE_STATE, {"q": "   "}, "invalid_question"),
        (PRIVATE_STATE, {"q": {"type": "noul"}}, "invalid_question"),
        (PRIVATE_STATE, {"q": {"type": "noul", "instructions": 1}}, "invalid_question"),
        (
            PRIVATE_STATE,
            {"q": {"type": "noul", "instructions": "Evaluate", "extra": True}},
            "invalid_question",
        ),
        (PRIVATE_STATE, {"q": {"type": "unknown", "instructions": "Evaluate"}}, "invalid_question"),
        (
            PRIVATE_STATE,
            {"q": {"type": "choice", "instructions": "Evaluate", "criteria": {"a": "A", "b": "B"}}},
            "invalid_question",
        ),
        (
            PRIVATE_STATE,
            {
                "q": "Evaluate",
                "other": {
                    "type": "choice",
                    "instructions": "Pick",
                    "criteria": {"a": "A", "b": "B"},
                },
            },
            "mixed_question_types",
        ),
        ("x" * 64_000, {"q": "Evaluate"}, "input_limit_exceeded"),
        ("\ud800", {"q": "Evaluate"}, "invalid_request"),
    ),
)
def test_local_request_validation_never_sends(client_kind, state, questions, code):
    calls = []
    with pytest.raises(SystemOneValidationError) as caught:
        invoke_client(
            client_kind,
            lambda request: calls.append(request),
            state=state,
            arguments=questions,
        )
    assert caught.value.code == code
    assert caught.value.delivery_state == "not_sent"
    assert calls == []


@pytest.mark.parametrize(
    "criteria",
    ({}, {"a": "A"}, {"a": "A", "b": " "}, {"": "A", "b": "B"}, {"a": 1, "b": "B"}, ["a", "b"]),
)
def test_choice_criteria_are_validated_before_delivery(client_kind, criteria):
    calls = []
    with pytest.raises(SystemOneValidationError, match="invalid_criteria") as caught:
        invoke_client(
            client_kind,
            lambda request: calls.append(request),
            method="choice",
            arguments=criteria,
        )
    assert caught.value.delivery_state == "not_sent"
    assert not calls


@pytest.mark.parametrize(
    "raw",
    (
        b"not JSON",
        b"\xff\xfe",
        b"[]",
        b"null",
        b'{"model":"jev-1.14","model":"jev-1.14"}',
        b'{"model":"jev-1.14","answers":{"q":{"type":"noul","noul":0,"noul":1}}}',
    ),
)
def test_invalid_json_and_duplicate_keys_are_rejected(client_kind, raw):
    with pytest.raises(SystemOneValidationError, match="invalid_response") as caught:
        invoke_client(client_kind, lambda request: wire_response(raw=raw))
    assert caught.value.delivery_state == "completed"


@pytest.mark.parametrize(
    "field,value",
    (
        ("input_tokens", True),
        ("input_tokens", -1),
        ("input_tokens", 1.5),
        ("output_tokens", None),
        ("output_tokens", False),
        ("cost", -0.1),
        ("cost", True),
        ("cost", float("inf")),
        ("opencode", []),
        ("list_cost", -0.1),
        ("list_cost", "0.2"),
        ("allowance", True),
        ("allowance", float("nan")),
    ),
)
def test_usage_token_and_money_fields_are_strict(client_kind, field, value):
    body = deepcopy(FROZEN_NOUL)
    target = body["usage"]["opencode"] if field in {"list_cost", "allowance"} else body["usage"]
    target[field] = value
    with pytest.raises(SystemOneValidationError, match="invalid_response"):
        invoke_client(client_kind, lambda request: wire_response(body))


def test_optional_usage_money_metadata_can_be_absent(client_kind):
    body = deepcopy(FROZEN_NOUL)
    body["usage"] = {"input_tokens": 389, "output_tokens": 0}
    result = invoke_client(client_kind, lambda request: wire_response(body))
    assert result.usage.estimated_cost_nusd == 16_338
    assert result.usage.list_cost_usd is None
    assert result.usage.allowance is None
    assert result.usage.provider_cost_usd is None


def test_response_size_ceiling_reports_completed_delivery(client_kind):
    calls = []

    def handler(request):
        calls.append(request)
        return wire_response(headers={"cf-ray": RAY})

    with pytest.raises(SystemOneValidationError) as caught:
        invoke_client(client_kind, handler, options={"max_response_bytes": 16})
    assert caught.value.code == "response_too_large"
    assert caught.value.delivery_state == "completed"
    assert (caught.value.http_status, caught.value.request_id) == (200, RAY)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "options,code",
    (
        ({"strict_zdr": 1}, "invalid_configuration"),
        ({"allow_non_zdr_models": 0}, "invalid_configuration"),
        ({"max_connections": 0}, "invalid_configuration"),
        ({"max_connections": True}, "invalid_configuration"),
        ({"max_keepalive_connections": -1}, "invalid_configuration"),
        ({"max_connections": 1, "max_keepalive_connections": 2}, "invalid_configuration"),
        ({"max_response_bytes": 0}, "invalid_configuration"),
        ({"timeout": 0}, "invalid_timeout"),
        ({"timeout": -1}, "invalid_timeout"),
        ({"timeout": True}, "invalid_timeout"),
        ({"timeout": float("nan")}, "invalid_timeout"),
        ({"timeout": float("inf")}, "invalid_timeout"),
        ({"timeout": httpx.Timeout(None)}, "invalid_timeout"),
        (
            {"uds": "/tmp/offline.sock", "proxy": "http://proxy.invalid"},
            "conflicting_transport_options",
        ),
    ),
)
def test_configuration_rejects_invalid_limits_timeouts_and_uds_conflicts(options, code):
    with pytest.raises(SystemOneConfigError) as caught:
        SystemOneConfig(**options)
    assert caught.value.code == code
    assert caught.value.delivery_state == "not_sent"


@pytest.mark.parametrize("key", ("", "key with spaces", "key\nheader", "key\x00", "密钥", None))
def test_invalid_api_keys_are_rejected_locally(client_kind, key):
    cls = SystemOneDecisionClient if client_kind == "sync" else AsyncSystemOneDecisionClient
    with pytest.raises(SystemOneConfigError, match="invalid_api_key"):
        cls(key, transport=httpx.MockTransport(lambda request: pytest.fail("Unexpected HTTP")))


@pytest.mark.parametrize("option", ("uds", "proxy"))
def test_injected_transport_cannot_be_combined_with_uds_or_proxy(client_kind, option):
    calls = []
    value = "/tmp/offline.sock" if option == "uds" else "http://proxy.invalid"
    with pytest.raises(SystemOneConfigError, match="conflicting_transport_options"):
        invoke_client(client_kind, lambda request: calls.append(request), options={option: value})
    assert not calls


def test_builtin_uds_transport_uses_tls_no_environment_no_retries(client_kind, monkeypatch):
    captured = []
    name = "HTTPTransport" if client_kind == "sync" else "AsyncHTTPTransport"

    def factory(**options):
        captured.append(options)
        return httpx.MockTransport(lambda request: wire_response())

    monkeypatch.setattr(httpx, name, factory)
    if client_kind == "sync":
        with SystemOneDecisionClient(API_KEY, uds="/tmp/offline-systemone.sock") as client:
            assert client._http.follow_redirects is False
            assert client.model_spec.zdr is True
            assert client.noul(PRIVATE_STATE, {"q": PRIVATE_INSTRUCTIONS}).scores["q"] == 0.875
    else:

        async def run():
            async with AsyncSystemOneDecisionClient(
                API_KEY, uds="/tmp/offline-systemone.sock"
            ) as client:
                assert client._http.follow_redirects is False
                assert client.model_spec.zdr is True
                assert (await client.noul(PRIVATE_STATE, {"q": PRIVATE_INSTRUCTIONS})).scores[
                    "q"
                ] == 0.875

        asyncio.run(run())
    assert len(captured) == 1
    options = captured[0]
    assert options["uds"] == "/tmp/offline-systemone.sock"
    assert options["proxy"] is None
    assert (options["verify"], options["trust_env"], options["retries"]) == (True, False, 0)
    assert options["limits"].max_connections == 20
    assert options["limits"].max_keepalive_connections == 10


def test_invalid_transport_configuration_is_sanitized(client_kind, monkeypatch):
    name = "HTTPTransport" if client_kind == "sync" else "AsyncHTTPTransport"

    def invalid(**kwargs):
        raise ValueError(" ".join(SECRETS))

    monkeypatch.setattr(httpx, name, invalid)
    cls = SystemOneDecisionClient if client_kind == "sync" else AsyncSystemOneDecisionClient
    with pytest.raises(SystemOneConfigError) as caught:
        cls(API_KEY, uds="/tmp/offline.sock")
    assert caught.value.code == "invalid_transport_configuration"
    assert_no_leak(str(caught.value), repr(caught.value))


def test_config_object_and_individual_options_cannot_be_mixed(client_kind):
    with pytest.raises(SystemOneConfigError, match="conflicting_configuration"):
        invoke_client(
            client_kind,
            lambda request: pytest.fail("Unexpected HTTP"),
            options={"config": SystemOneConfig(), "timeout": 10},
        )


@pytest.mark.parametrize("method", ("noul", "choice"))
def test_async_pre_cancelled_request_sends_nothing(method):
    calls = []

    async def run():
        event = asyncio.Event()
        event.set()
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(lambda request: calls.append(request))
        ) as client:
            arguments = {"q": "Evaluate"} if method == "noul" else {"a": "A", "b": "B"}
            with pytest.raises(asyncio.CancelledError):
                await getattr(client, method)(PRIVATE_STATE, arguments, cancel_event=event)

    asyncio.run(run())
    assert not calls


@pytest.mark.parametrize("cancel_via", ("event", "task"))
def test_async_inflight_cancellation_propagates_and_drains_child_tasks(cancel_via):
    async def run():
        started, cancelled, never_release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        cancel_event = asyncio.Event()
        calls = []

        async def handler(request):
            calls.append(json.loads(request.content))
            started.set()
            try:
                await never_release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            pytest.fail("Cancelled HTTP handler must not finish normally")

        baseline = asyncio.all_tasks()
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(handler)
        ) as client:
            task = asyncio.create_task(
                client.noul(PRIVATE_STATE, {"q": PRIVATE_INSTRUCTIONS}, cancel_event=cancel_event)
            )
            try:
                await asyncio.wait_for(started.wait(), 5)
                if cancel_via == "event":
                    cancel_event.set()
                else:
                    task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
                assert cancelled.is_set()
                assert [payload["model"] for payload in calls] == ["jev-1.14"]
                assert asyncio.all_tasks() == baseline
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_sync_cancellation_before_send_and_during_response_stream():
    calls = []
    event = threading.Event()
    event.set()
    with pytest.raises(asyncio.CancelledError):
        invoke_client("sync", lambda request: calls.append(request), cancel_event=event)
    assert not calls
    event.clear()
    closed = []

    class CancellingStream(httpx.SyncByteStream):
        def __iter__(self):
            event.set()
            yield b"{}"

        def close(self):
            closed.append(True)

    def handler(request):
        calls.append(request)
        return httpx.Response(200, stream=CancellingStream())

    with pytest.raises(asyncio.CancelledError):
        invoke_client("sync", handler, cancel_event=event)
    assert len(calls) == 1
    assert closed == [True]


@pytest.fixture
def full_report():
    return {
        "title": "Deep research: 图检索 and systems",
        "version": "fixture-v7",
        "abstract": {"text": "A grounded overview.", "sourceIds": ["paper:alpha"]},
        "researchQuestions": [
            {"question": "How can routing improve recall?", "sourceIds": ["opaque/source~id"]}
        ],
        "sections": [
            {
                "id": "section/one~id",
                "title": "Routing evidence",
                "sourceIds": ["paper:alpha", "opaque/source~id", "unresolved:404"],
                "a/b~c": "Escaped JSON Pointer content.",
                "paragraphs": [
                    {
                        "text": "Verbatim identifiers; citation [999] is only text.",
                        "sourceIds": ["github:org/repo#42"],
                    },
                    [
                        {"text": "A linked "},
                        {"text": "label", "url": "https://reference.invalid/only-a-label"},
                    ],
                ],
            },
            {"title": "Oversized evidence", "body": "token " * 1000 + "中文" * 200 + "z" * 1000},
        ],
        "taxonomy": {
            "a/b~c": {
                "title": "Graph category",
                "description": "Hierarchical retrieval.",
                "sourceIds": ["paper:alpha"],
            }
        },
        "gaps": [
            {
                "title": "An unproven idea",
                "status": "hypothesis",
                "description": "Needs measurement.",
                "sourceIds": ["unresolved:404"],
            },
            {"title": "Missing experiment", "status": "open", "description": "No benchmark yet."},
        ],
        "prProgress": [
            {
                "title": "Implementation",
                "description": "Reviewed change.",
                "sourceIds": ["github:org/repo#42"],
            }
        ],
        "papers": [
            {
                "id": "paper:alpha",
                "title": "Original paper",
                "abstract": "Primary evidence.",
                "authors": ["Yue Huang", "Another Author"],
                "triage": {
                    "relevance": "high",
                    "reason": "Measures hierarchical routing recall.",
                    "targetSections": ["must-never-index-triage-routing"],
                },
            }
        ],
        "pullRequests": {
            "entry/42~main": {
                "id": "github:org/repo#42",
                "title": "Pull request",
                "body": "Concrete implementation.",
            }
        },
        "limitations": ["Synthetic fixture limitations."],
        "coverage": {"included": 2, "omitted": 1},
        "review": {
            "status": "reviewed",
            "privateComment": "Metadata only; never an evidence leaf.",
        },
        "incorporatedEvidence": {
            "github:org/repo#42": {
                "archiveVersion": "a" * 64,
                "fingerprint": "b" * 64,
                "sourceId": "github:org/repo#42",
            }
        },
    }


@pytest.mark.parametrize("relative_path", REPORT_PATHS, ids=("topic", "daily", "normal", "dynamic"))
def test_real_repository_reports_are_deterministic_and_source_addressable(relative_path):
    document = json.loads((ROOT / relative_path).read_text(encoding="utf-8"))
    original = deepcopy(document)
    options = {
        "report_id": relative_path,
        "study_id": "repository-fixtures",
        "max_leaf_tokens": 96,
        "max_routing_tokens": 24,
    }
    first = build_report_tree(document, **options)
    second = build_report_tree(deepcopy(document), **options)
    assert first == second
    assert document == original
    assert {node.level for node in first.nodes} == {0, 1, 2, 3}
    assert len(first.by_id) == len(first.nodes)
    assert first.root.node_kind == "knowledge_space"
    assert first.metadata["tokenizer_version"] == TOKENIZER_VERSION
    for field, title in (
        ("taxonomy", "Taxonomy"),
        ("gaps", "Research Gaps"),
        ("prProgress", "PR Progress"),
        ("papers", "Papers"),
        ("pullRequests", "Pull Requests"),
        ("references", "References"),
        ("evidenceDetails", "Evidence Details"),
        ("pendingEvidence", "Pending Evidence"),
    ):
        if not document.get(field):
            continue
        groups = [node for node in first.at_level(2) if node.metadata["report_field"] == field]
        assert len(groups) == 1
        assert groups[0].title == title
        assert groups[0].source_path == f"/{field}"
        if isinstance(document[field], list):
            assert {node.source_path for node in first.children(groups[0].node_id)} == {
                f"/{field}/{i}" for i in range(len(document[field]))
            }
    if "incorporatedEvidence" in document:
        assert (
            _json_value(first.at_level(1)[0].metadata["incorporatedEvidence"])
            == document["incorporatedEvidence"]
        )
    assert not any(node.source_path.startswith("/incorporatedEvidence") for node in first.nodes)
    for node in first.nodes:
        resolved = resolve_pointer(document, node.source_path)
        assert resolved is not None
        assert estimate_tokens(node.routing_summary) <= 24
        if node.level:
            assert first.by_id[node.parent_id].level == node.level - 1
            assert node.source_id == relative_path
        if node.level == 3:
            assert not isinstance(resolved, bool)
            assert node.estimated_tokens == estimate_tokens(node.body) <= 96
            assert node.anchor == f"{node.source_path}#chunk={node.metadata['chunk_index']}"
            if isinstance(resolved, str):
                rendered = resolved.strip()
                assert (
                    rendered[node.metadata["char_start"] : node.metadata["char_end"]].strip()
                    == node.body
                )


def test_full_deep_research_schema_preserves_sources_gaps_metadata_and_budgets(full_report):
    before = deepcopy(full_report)
    tree = build_report_tree(
        full_report, report_id="deep", max_routing_tokens=12, max_leaf_tokens=64
    )
    assert full_report == before
    assert tree == build_report_tree(
        full_report, report_id="deep", max_routing_tokens=12, max_leaf_tokens=64
    )
    assert tree.metadata["unresolved_source_ids"] == ("opaque/source~id", "unresolved:404")
    document = tree.at_level(1)[0]
    assert document.metadata["coverage"] == full_report["coverage"]
    assert document.metadata["review"] == full_report["review"]
    assert (
        _json_value(document.metadata["incorporatedEvidence"])
        == full_report["incorporatedEvidence"]
    )
    assert document.metadata["unresolved_source_ids"] == tree.metadata["unresolved_source_ids"]
    fields = {node.metadata["report_field"] for node in tree.at_level(2)}
    assert fields == {
        "abstract",
        "researchQuestions",
        "sections",
        "taxonomy",
        "gaps",
        "prProgress",
        "papers",
        "pullRequests",
        "limitations",
    }
    leaves = tree.at_level(3)
    cited = next(node for node in leaves if "citation [999]" in node.body)
    assert cited.source_ids == (
        "paper:alpha",
        "opaque/source~id",
        "unresolved:404",
        "github:org/repo#42",
    )
    assert {source for node in tree.nodes for source in node.source_ids} == {
        "paper:alpha",
        "opaque/source~id",
        "unresolved:404",
        "github:org/repo#42",
    }
    escaped = next(node for node in leaves if node.body == "Escaped JSON Pointer content.")
    assert escaped.source_path == "/sections/0/a~1b~0c"
    assert resolve_pointer(full_report, escaped.source_path) == escaped.body
    assert any(node.source_path == "/taxonomy/a~1b~0c" for node in leaves)
    assert any(node.source_path == "/pullRequests/entry~142~0main" for node in leaves)
    rich = next(node for node in leaves if node.body == "A linked label")
    assert rich.source_path == "/sections/0/paragraphs/1"
    assert rich.metadata["links"] == ("https://reference.invalid/only-a-label",)
    gaps = [node for node in tree.at_level(2) if node.node_kind == "gap"]
    assert len(gaps) == 1
    assert gaps[0].source_path == "/gaps"
    assert gaps[0].metadata["is_hypothesis"] is True
    gap_items = tree.children(gaps[0].node_id)
    assert [node.metadata["evidence_kind"] for node in gap_items] == ["hypothesis", "gap"]
    assert all(node.metadata["is_hypothesis"] is True for node in gap_items)
    assert all(node.node_kind == "gap_item" for node in gap_items)
    paper = [node for node in leaves if node.source_path == "/papers/0"]
    assert len(paper) == 1
    assert "Original paper" in paper[0].body
    assert "Primary evidence." in paper[0].body
    assert "authors: Yue Huang, Another Author" in paper[0].body
    assert "relevance: high" in paper[0].body
    assert "Measures hierarchical routing recall." in paper[0].body
    assert not any(node.source_path.startswith("/papers/0/") for node in leaves)
    assert not any(node.source_path.startswith("/incorporatedEvidence") for node in tree.nodes)
    assert all(
        unwanted not in node.body and unwanted not in node.search_text
        for node in tree.nodes
        for unwanted in ("must-never-index-triage-routing", "a" * 64, "b" * 64)
    )
    oversized = [node for node in leaves if node.source_path == "/sections/1/body"]
    assert len(oversized) > 10
    assert [node.metadata["chunk_index"] for node in oversized] == list(range(len(oversized)))
    assert all(node.metadata["chunk_count"] == len(oversized) for node in oversized)
    for node in tree.nodes:
        resolve_pointer(full_report, node.source_path)
        assert estimate_tokens(node.routing_summary) <= 12
        if node.level == 3:
            assert estimate_tokens(node.body) == node.estimated_tokens <= 64
            assert not node.source_path.startswith(("/coverage", "/review"))
        else:
            assert node.body == ""
            assert node.retention_class == "metadata"


@pytest.mark.parametrize(
    "field,title",
    (
        ("taxonomy", "Taxonomy"),
        ("gaps", "Research Gaps"),
        ("prProgress", "PR Progress"),
        ("papers", "Papers"),
        ("pullRequests", "Pull Requests"),
        ("references", "References"),
        ("evidenceDetails", "Evidence Details"),
        ("pendingEvidence", "Pending Evidence"),
    ),
)
def test_report_collections_keep_items_cohesive_and_sources_separate(field, title):
    items = [
        {
            "title": f"Item {i}",
            "description": f"Evidence for item {i}.",
            "sourceIds": [f"source:{i}"],
            "status": "hypothesis" if i == 0 else "open",
            "details": {"text": f"Nested explanation {i}."},
        }
        for i in range(3)
    ]
    document = {field: items}
    tree = build_report_tree(document, report_id=field)
    assert len(tree.at_level(2)) == 1
    group = tree.at_level(2)[0]
    assert group.title == title
    assert group.source_path == f"/{field}"
    assert group.source_ids == ("source:0", "source:1", "source:2")
    leaves = tree.children(group.node_id)
    assert len(leaves) == len(items)
    for i, leaf in enumerate(leaves):
        assert leaf.source_path == f"/{field}/{i}"
        assert resolve_pointer(document, leaf.source_path) == items[i]
        assert leaf.source_ids == (f"source:{i}",)
        assert f"Evidence for item {i}." in leaf.body
        assert f"Nested explanation {i}." in leaf.body
        if field == "gaps":
            assert leaf.node_kind == "gap_item"
            assert leaf.metadata["is_hypothesis"] is True
            assert leaf.metadata["evidence_kind"] == ("hypothesis" if i == 0 else "gap")


def test_paper_item_chunks_include_authors_and_triage_without_routing_metadata(full_report):
    paper = deepcopy(full_report["papers"][0])
    paper["abstract"] = "Long primary evidence. " * 100
    document = {"papers": [paper]}
    rendered_tree = build_report_tree(document, report_id="paper", max_leaf_tokens=10000)
    rendered = rendered_tree.at_level(3)[0].body
    assert "authors: Yue Huang, Another Author" in rendered
    assert "relevance: high" in rendered
    assert "Measures hierarchical routing recall." in rendered
    tree = build_report_tree(document, report_id="paper", max_leaf_tokens=32)
    assert len(tree.at_level(2)) == 1
    leaves = tree.at_level(3)
    assert len(leaves) > 10
    assert "".join("".join(node.body.split()) for node in leaves) == "".join(rendered.split())
    for i, leaf in enumerate(leaves):
        assert leaf.source_path == "/papers/0"
        assert resolve_pointer(document, leaf.source_path) == paper
        assert leaf.source_ids == ("paper:alpha",)
        assert leaf.metadata["chunk_index"] == i
        assert leaf.metadata["chunk_count"] == len(leaves)
        assert estimate_tokens(leaf.body) <= 32
        assert (
            rendered[leaf.metadata["char_start"] : leaf.metadata["char_end"]].strip() == leaf.body
        )
    assert "must-never-index-triage-routing" not in rendered


def test_daily_word_report_omits_ui_flags_and_duplicate_chapter_introductions():
    document = json.loads((ROOT / REPORT_PATHS[1]).read_text(encoding="utf-8"))
    tree = build_report_tree(document, report_id="daily")
    leaves = tree.at_level(3)
    for node in leaves:
        resolve_pointer(document, node.source_path)
        assert node.body not in ("True", "False")
        assert not re.search(
            r"(?m)^(?:chapterIntro|needsReview|provisionalLocation|titlePending|brief|kind|number):",
            node.body,
        )
    for i, section in enumerate(document["sections"]):
        if "intro" in section:
            assert sum(node.body == section["intro"] for node in leaves) == 1
            assert any(
                node.source_path == f"/sections/{i}/intro" and node.body == section["intro"]
                for node in leaves
            )
        for j, block in enumerate(section["blocks"]):
            if block["kind"] == "entry":
                entry_leaves = [
                    node
                    for node in leaves
                    if node.source_path.startswith(f"/sections/{i}/blocks/{j}/paragraphs/")
                ]
                assert entry_leaves
                assert all(block["workId"] in node.source_ids for node in entry_leaves)
                assert all(node.metadata["number"] == block["number"] for node in entry_leaves)


@pytest.mark.parametrize("budget", (1, 2, 7, 31))
def test_oversized_leaves_split_without_losing_characters_or_exceeding_budget(budget):
    text = (
        "中文检索 " * 15
        + "superlongidentifier" * 20
        + " https://example.invalid/a-b " * 4
        + "evidence!"
    )
    tree = make_tree([("Long", [text])], max_leaf_tokens=budget)
    leaves = tree.at_level(3)
    assert len(leaves) > 1
    assert "".join("".join(node.body.split()) for node in leaves) == "".join(text.split())
    for node in leaves:
        assert estimate_tokens(node.body) <= budget
        assert text[node.metadata["char_start"] : node.metadata["char_end"]].strip() == node.body


def test_sessions_preserve_turns_roles_memories_and_retention_classes():
    session = {
        "session_id": "session-1",
        "studyId": "study-1",
        "revision": 3,
        "title": "Conversation",
        "turns": [
            {
                "title": "First turn",
                "messages": [
                    {"role": "user", "content": "Private question", "sourceIds": ["opaque:session"]}
                ],
                "memories": [{"text": "User-approved summary"}],
            },
            {
                "messages": [
                    {
                        "role": "assistant",
                        "content": "Retained annotation",
                        "retention_class": "user_note",
                    }
                ]
            },
        ],
        "messages": [{"role": "assistant", "content": "Top-level response"}],
        "memories": [{"text": "Top-level memory"}],
    }
    tree = build_session_tree(session)
    assert tree == build_session_tree(deepcopy(session))
    assert len(tree.at_level(2)) == 4
    assert all(
        node.source_type == "session" and node.source_version == "3" and node.study_id == "study-1"
        for node in tree.nodes
        if node.level
    )
    leaves = {node.body: node for node in tree.at_level(3)}
    assert leaves["Private question"].retention_class == "source_excerpt"
    assert leaves["Private question"].metadata["role"] == "user"
    assert leaves["Private question"].source_ids == ("opaque:session",)
    assert leaves["User-approved summary"].retention_class == "user_summary"
    assert leaves["Retained annotation"].retention_class == "user_note"
    assert leaves["Top-level memory"].node_kind == "memory_atom"
    assert leaves["Top-level memory"].retention_class == "user_summary"
    for node in tree.nodes:
        resolve_pointer(session, node.source_path)


def test_notes_retain_user_content_and_report_section_target_anchors():
    notes = [
        {
            "id": "n1",
            "title": "Observation",
            "text": "User annotation",
            "sourceIds": ["verbatim/id~1"],
            "report_id": "report-1",
            "section_id": "section-2",
            "anchor": "#section-2",
            "owner": "must-never-index-owner",
            "permissions": ["must-never-index-permission"],
        },
        {
            "id": "n2",
            "topic": "Follow-up",
            "body": "Second note",
            "target": {"reportId": "report-2", "sectionId": "section-3", "anchor": "#section-3"},
        },
    ]
    tree = build_notes_tree(notes, study_id="study-a", collection_id="my-notes")
    assert tree == build_notes_tree(deepcopy(notes), study_id="study-a", collection_id="my-notes")
    assert [node.anchor for node in tree.at_level(2)] == ["#section-2", "#section-3"]
    assert [node.body for node in tree.at_level(3)] == ["User annotation", "Second note"]
    for i, node in enumerate(tree.at_level(3), start=1):
        assert node.retention_class == "user_note"
        assert node.node_kind == "highlight_note"
        assert node.metadata["target_report_id"] == f"report-{i}"
        assert node.metadata["target_section_id"] == f"section-{i + 1}"
        assert node.metadata["target_anchor"] == f"#section-{i + 1}"
        resolve_pointer(notes, node.source_path)
    assert tree.at_level(3)[0].source_ids == ("verbatim/id~1",)
    assert "must-never-index" not in " ".join(node.search_text for node in tree.nodes)


@pytest.mark.parametrize(
    ("highlight_field", "markdown_field", "identity"),
    (
        (
            "highlight_text",
            "note_markdown",
            {
                "note_id": "note-1",
                "external_note_id": "external-1",
                "source_app": "reader",
                "study_id": "study-a",
                "project_id": "project-1",
                "report_id": "report-1",
                "section_id": "section-2",
            },
        ),
        (
            "highlightText",
            "noteMarkdown",
            {
                "id": "note-1",
                "externalNoteId": "external-1",
                "sourceApp": "reader",
                "studyId": "study-a",
                "projectId": "project-1",
                "reportId": "report-1",
                "sectionId": "section-2",
            },
        ),
    ),
    ids=("sqlite_snake_case", "openapi_camel_case"),
)
@pytest.mark.parametrize(
    ("highlight", "markdown"),
    (
        ("needle highlighted passage", ""),
        ("", "needle **user annotation**"),
        ("needle highlighted passage", "needle **user annotation**"),
        (" \n", "\t"),
    ),
    ids=("highlight_only", "markdown_only", "both", "empty"),
)
def test_note_field_aliases_preserve_field_retention_and_metadata(
    highlight_field, markdown_field, identity, highlight, markdown
):
    notes = [
        {
            **identity,
            highlight_field: highlight,
            markdown_field: markdown,
            "target": {"anchor": "#section-2"},
            "tags": ["must-never-index-tag"],
            "owner": "must-never-index-owner",
            "retention_class": "source_excerpt",
        }
    ]
    tree = build_notes_tree(notes, study_id="study-a", collection_id="highlight-notes")
    leaves = tree.at_level(3)
    assert [node.body for node in leaves] == [
        value.strip() for value in (highlight, markdown) if value.strip()
    ]
    assert tree.at_level(2)[0].anchor == "#section-2"
    expected_metadata = {
        "note_id": "note-1",
        "external_note_id": "external-1",
        "source_app": "reader",
        "study_id": "study-a",
        "project_id": "project-1",
        "target_report_id": "report-1",
        "target_section_id": "section-2",
        "target_anchor": "#section-2",
    }
    for node in leaves:
        assert node.node_kind == "highlight_note"
        assert node.retention_class == (
            "source_excerpt" if node.source_path == f"/0/{highlight_field}" else "user_note"
        )
        assert node.source_key == "notes:highlight-notes"
        assert node.study_id == "study-a"
        assert all(node.metadata[key] == value for key, value in expected_metadata.items())
        assert resolve_pointer(notes, node.source_path).strip() == node.body
    assert "must-never-index" not in " ".join(node.search_text for node in tree.nodes)


@pytest.mark.parametrize("report_id", ("report-1", None, "", 7))
@pytest.mark.parametrize("nested", (False, True))
def test_note_field_retention_depends_on_report_target_and_ignores_overrides(report_id, nested):
    excerpt_fields = ("highlight", "quote", "highlight_text", "highlightText")
    user_fields = (
        "note_markdown",
        "noteMarkdown",
        "comment",
        "note",
        "text",
        "body",
        "content",
        "summary",
    )
    note = {
        "report_id": report_id,
        **{
            key: (
                {"text": f"needle {key}", "retention_class": "user_summary"}
                if nested
                else f"needle {key}"
            )
            for key in (*excerpt_fields, *user_fields)
        },
    }
    if report_id is not None and (not isinstance(report_id, str) or not report_id):
        with pytest.raises(ValueError):
            build_notes_tree([note])
        return
    tree = build_notes_tree([note])
    leaves = tree.at_level(3)
    assert len(leaves) == len(excerpt_fields) + len(user_fields)
    for node in leaves:
        field = node.source_path.split("/")[2]
        expected = (
            "source_excerpt" if report_id == "report-1" and field in excerpt_fields else "user_note"
        )
        assert node.retention_class == expected


def test_sqlite_highlight_notes_rows_preserve_serialized_target_and_stable_ids():
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("""
            CREATE TABLE highlight_notes (
                note_id TEXT, external_note_id TEXT, source_app TEXT, study_id TEXT,
                report_id TEXT, highlight_text TEXT, note_markdown TEXT, tags TEXT, target TEXT
            )
        """)
        connection.execute(
            "INSERT INTO highlight_notes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "sqlite-note",
                "external-note",
                "reader",
                "study-a",
                "report-1",
                "needle SQLite annotation",
                "",
                '["must-never-index-tag"]',
                json.dumps({"sectionId": "section-2", "anchor": "#section-2"}),
            ),
        )
        tree = build_notes_tree(
            connection.execute("SELECT * FROM highlight_notes").fetchall(), study_id="study-a"
        )
        assert tree == build_notes_tree(
            connection.execute("SELECT * FROM highlight_notes").fetchall(), study_id="study-a"
        )
    (leaf,) = tree.at_level(3)
    assert leaf.body == "needle SQLite annotation"
    assert leaf.retention_class == "source_excerpt"
    assert leaf.node_kind == "highlight_note"
    assert leaf.metadata["note_id"] == "sqlite-note"
    assert leaf.metadata["target_report_id"] == "report-1"
    assert leaf.metadata["target_section_id"] == "section-2"
    assert leaf.metadata["target_anchor"] == "#section-2"
    assert tree.at_level(2)[0].anchor == "#section-2"
    assert "must-never-index" not in " ".join(node.search_text for node in tree.nodes)


@pytest.mark.parametrize("expiry", ("summary_only", "readable_until"))
def test_expired_report_hides_note_highlight_and_keeps_user_markdown(index, clock, expiry):
    report = make_tree(report_id="expired-30d")
    notes = build_notes_tree(
        [
            {
                "note_id": "retained-note",
                "external_note_id": "external-note",
                "source_app": "reader",
                "study_id": "study-a",
                "report_id": "expired-30d",
                "highlight_text": "needle report excerpt",
                "note_markdown": "needle retained user note",
                "tags": [],
                "target": {"sectionId": "page-0", "anchor": "#page-0"},
            }
        ],
        study_id="study-a",
        collection_id="retained-notes",
    )
    tree = merge_trees([report, notes], space_id="retention", space_title="Retention")
    index.index_tree(tree)
    assert len(index.search("needle")) == 3
    highlight, markdown = notes.at_level(3)
    assert highlight.retention_class == "source_excerpt"
    assert markdown.retention_class == "user_note"
    cutoff = datetime(2026, 11, 1, tzinfo=timezone.utc) + timedelta(days=30)
    clock.now = cutoff.timestamp()
    policy = SourceAccessPolicy(
        lifecycle={"report:expired-30d": "summary_only"} if expiry == "summary_only" else {},
        readable_until={"report:expired-30d": cutoff} if expiry == "readable_until" else {},
        authorized_study_ids=frozenset({"study-a"}),
        clock=clock,
    )
    hits = [tree.by_id[candidate.node_id] for candidate in index.search("needle", policy=policy)]
    assert sum(node.retention_class == "source_excerpt" for node in hits) == 0
    assert sum(node.retention_class == "user_note" for node in hits) == 1
    assert hits == [markdown]
    if expiry == "readable_until":
        assert policy.allows(highlight, now=cutoff.timestamp() - 1)
        assert not policy.allows(highlight, now=cutoff)
    assert hits[0].metadata["target_report_id"] == "expired-30d"
    assert hits[0].metadata["target_section_id"] == "page-0"
    assert hits[0].metadata["target_anchor"] == "#page-0"


@pytest.mark.parametrize("backend", ("decision_rag", "fts5_fallback"))
@pytest.mark.parametrize("revocation", ("source_tombstone", "report_tuple", "deleted", "blocked"))
def test_report_deletion_blocks_linked_notes_but_preserves_external_notes(
    clock, backend, revocation
):
    notes = build_notes_tree(
        [
            {
                "id": "linked",
                "report_id": "r1",
                "highlight_text": "needle private report quotation",
                "note_markdown": "needle private report commentary",
            },
            {
                "id": "external",
                "highlight_text": "needle external quotation",
                "note_markdown": "needle external commentary",
                "target": {"url": "https://example.org/article"},
            },
        ],
        study_id="study-a",
    )
    tree = notes  # Linked notes must be denied even when the report is absent from the index.
    external = {n.node_id for n in notes.at_level(3) if n.metadata["note_id"] == "external"}
    linked = [n for n in notes.nodes if n.metadata.get("target_report_id") == "r1"]
    policy = SourceAccessPolicy(
        tombstones=frozenset(
            {"report:r1"} if revocation == "source_tombstone" else {("report", "r1")}
        )
        if revocation in {"source_tombstone", "report_tuple"}
        else frozenset(),
        lifecycle={"report:r1": revocation} if revocation in {"deleted", "blocked"} else {},
        clock=clock,
    )
    oracle = DecisionOracle()

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(oracle)
        ) as client:
            async with make_engine(
                tree, client if backend == "decision_rag" else None, clock, choice_top_m=0
            ) as engine:
                warm = await engine.retrieve("needle")
                assert {hit.node_id for hit in warm.hits} == {n.node_id for n in tree.at_level(3)}
                assert engine.notepad.pages
                engine.policy = policy
                before = len(oracle.payloads)
                result = await engine.retrieve("needle")
                assert {hit.node_id for hit in result.hits} == external
                assert result.mode == backend
                assert {c.node_id for c in engine.index.search("needle", policy=policy)} == external
                assert all(not policy.allows(node) for node in linked)
                assert all(engine.index.get_node(node.node_id) == node for node in linked)
                outbound = json.dumps(oracle.payloads[before:])
                assert "private report quotation" not in outbound
                assert "private report commentary" not in outbound

    asyncio.run(run())


def test_merge_multiple_documents_studies_and_source_types_has_no_id_collisions():
    trees = [
        make_tree(report_id="one"),
        make_tree(report_id="two"),
        make_tree(report_id="one", study_id="study-b"),
        build_session_tree({"id": "one", "messages": [{"content": "Conversation"}]}),
        build_notes_tree([{"text": "Annotation"}], collection_id="one"),
    ]
    expected = [node.node_id for tree in trees for node in tree.nodes if node.level]
    assert len(expected) == len(set(expected))
    merged = merge_trees([*trees, trees[0]], space_id="all", space_title="All documents")
    assert len(merged.nodes) == 1 + len(expected)
    assert set(merged.by_id) == {merged.root_id, *expected}
    assert all(node.parent_id == merged.root_id for node in merged.at_level(1))
    assert merged == merge_trees([*trees, trees[0]], space_id="all", space_title="All documents")
    empty = merge_trees([], space_id="empty", space_title="Empty")
    assert empty.nodes == (empty.root,)


def test_merge_preserves_unresolved_ids_and_rejects_conflicting_snapshots(full_report):
    tree = build_report_tree(full_report, report_id="deep")
    merged = merge_trees([tree, tree], space_id="merged", space_title="Merged")
    assert merged.metadata["unresolved_source_ids"] == tree.metadata["unresolved_source_ids"]
    leaf = tree.at_level(3)[0]
    conflicting = KBTree(
        tree.root_id, tuple(replace(n, body="Changed") if n == leaf else n for n in tree.nodes)
    )
    with pytest.raises(ValueError, match="conflicting tree snapshots"):
        merge_trees([tree, conflicting], space_id="merged", space_title="Merged")


@pytest.mark.parametrize(
    "text,expected",
    (
        ("", 0),
        ("API", 1),
        ("hello", 2),
        ("abcdefghi", 3),
        ("中文", 2),
        ("abc 中文", 3),
        ("!", 1),
        ("é", 1),
        ("foo_bar", 2),
        ("L0→L3", 3),
    ),
)
def test_token_estimates_for_cjk_ascii_and_punctuation(text, expected):
    assert estimate_tokens(text) == expected


def test_search_text_emits_cjk_bigrams_and_preserves_ascii_technical_terms():
    assert build_search_text("中文检索") == "中文 文检 检索 中 文 检 索"
    assert (
        build_search_text("PyTorch v1.14 foo_bar C++ HTTP/2")
        == "pytorch v1.14 v1 14 foo_bar foo bar c http/2 http 2"
    )
    assert build_search_text("ＡＰＩ KV-cache") == "api kv-cache kv cache"
    assert build_search_text("中") == "中"
    assert build_search_text(" ") == ""
    with pytest.raises(ValueError, match="unsupported tokenizer"):
        build_search_text("text", tokenizer_version="future")


@pytest.mark.parametrize("budget", (0, 1, 3, 6, 12))
def test_routing_summary_normalizes_whitespace_and_keeps_whole_units(budget):
    text = "  alpha   中文检索\n beta longidentifier  "
    summary = build_routing_summary(text, budget)
    assert estimate_tokens(summary) <= budget
    assert " ".join(text.split()).startswith(summary)
    assert not summary or summary[-1] != " "
    if budget == 1:
        assert summary == ""  # alpha costs two tokens; never truncate its word.


@pytest.mark.parametrize("budget", (-1, True, 1.5))
def test_invalid_routing_and_leaf_budgets_are_rejected(budget):
    with pytest.raises(ValueError):
        build_routing_summary("text", budget)
    with pytest.raises(ValueError):
        make_tree(max_leaf_tokens=budget)
    with pytest.raises(ValueError):
        make_tree(max_routing_tokens=budget)


@pytest.mark.parametrize(
    "mutation",
    (
        "level",
        "path",
        "retention",
        "negative_tokens",
        "duplicate_id",
        "missing_parent",
        "bad_parent_level",
        "bad_root",
    ),
)
def test_tree_structure_rejects_invalid_nodes_and_relationships(mutation):
    tree = make_tree()
    leaf = tree.at_level(3)[0]
    with pytest.raises(ValueError):
        if mutation in {"level", "path", "retention", "negative_tokens"}:
            changes = {
                "level": {"level": 4},
                "path": {"source_path": "not/a/pointer"},
                "retention": {"retention_class": "forever"},
                "negative_tokens": {"estimated_tokens": -1},
            }[mutation]
            replace(leaf, **changes)
        elif mutation == "duplicate_id":
            KBTree(tree.root_id, (*tree.nodes, leaf))
        elif mutation == "bad_root":
            KBTree(leaf.node_id, tree.nodes)
        else:
            parent_id = "missing" if mutation == "missing_parent" else tree.root_id
            KBTree(
                tree.root_id,
                tuple(replace(n, parent_id=parent_id) if n == leaf else n for n in tree.nodes),
            )


@pytest.mark.parametrize("query", ("向量检索", "中文", "GraphRAG", "PyTorch", "KV-cache", "HTTP/2"))
def test_sqlite_fts5_recalls_chinese_and_english_technical_terms(index, query):
    tree = make_tree(
        [("Evidence", ["中文向量检索 GraphRAG PyTorch KV-cache HTTP/2", "Unrelated astronomy"])]
    )
    index.index_tree(tree)
    assert sqlite3.sqlite_version_info >= (3, 42, 0)
    hits = index.search(query)
    assert [hit.node_id for hit in hits] == [tree.at_level(3)[0].node_id]
    assert hits[0].rank == 1
    assert math.isfinite(hits[0].bm25_score)
    assert index.get_node(hits[0].node_id) == tree.at_level(3)[0]


def test_fts5_query_quotes_every_generated_term_and_neutralizes_injection(index):
    attack = '"foo" OR NOT * title:bar NEAR/2 ()'
    assert (
        build_safe_fts5_query(attack)
        == '"foo" OR "or" OR "not" OR "title:bar" OR "title" OR "bar" OR "near/2" OR "near" OR "2"'
    )
    tree = make_tree([("First", ["foo evidence"]), ("Second", ["unrelated astronomy"])])
    index.index_tree(tree)
    assert [hit.node_id for hit in index.search(attack)] == [tree.at_level(3)[0].node_id]
    assert index.search("'; DROP TABLE retrieval_nodes; --") == ()
    assert index.get_node(tree.at_level(3)[0].node_id) is not None
    assert index.search("foo")
    expression = build_safe_fts5_query(" ".join(f"term{i}" for i in range(300)))
    assert len(expression.split(" OR ")) == 128
    assert build_safe_fts5_query("foo foo FOO") == '"foo"'
    assert build_safe_fts5_query('  () * " ') == ""


def test_fts5_source_removal_cleans_rows_postings_and_all_studies(index):
    first = make_tree(report_id="remove", study_id="study-a")
    second = make_tree(report_id="remove", study_id="study-b")
    retained = make_tree(report_id="keep", study_id="study-a")
    merged = merge_trees([first, second, retained], space_id="shared", space_title="Shared")
    index.index_tree(merged)
    assert len(index.search("needle")) == 3
    index.remove_source("report:remove")
    index.remove_source("report:remove")  # Deletion is idempotent.
    assert [hit.node_id for hit in index.search("needle")] == [retained.at_level(3)[0].node_id]
    assert all(
        index.get_node(n.node_id) is None for tree in (first, second) for n in tree.nodes if n.level
    )
    assert (
        index._connection.execute(
            "SELECT COUNT(*) FROM retrieval_nodes WHERE source_key = ?", ("report:remove",)
        ).fetchone()[0]
        == 0
    )
    index.remove_source("report:keep")
    assert index.search("needle") == ()
    assert index._connection.execute("SELECT COUNT(*) FROM retrieval_nodes").fetchone()[0] == 0
    assert (
        index._connection.execute(
            "SELECT COUNT(*) FROM retrieval_fts WHERE retrieval_fts MATCH ?", ('"needle"',)
        ).fetchone()[0]
        == 0
    )


def test_fts5_source_removal_purges_shadow_blocks_and_passes_integrity_check(tmp_path):
    path = tmp_path / "retrieval.sqlite"
    deleted = make_tree([("Deleted", ["ghostpurgesentinel"])], report_id="remove")
    retained = make_tree([("Retained", ["survivingsearchterm"])], report_id="keep")
    tree = merge_trees([deleted, retained], space_id="shared", space_title="Shared")
    with LocalFTS5Index(path) as index:
        index.index_tree(tree)
        assert index.search("ghostpurgesentinel")
        assert any(
            b"ghostpurgesentinel" in row[0]
            for row in index._connection.execute("SELECT block FROM retrieval_fts_data")
        )
        index.remove_source("report:remove")
        assert index.search("ghostpurgesentinel") == ()
        assert all(
            b"ghostpurgesentinel" not in row[0]
            for row in index._connection.execute("SELECT block FROM retrieval_fts_data")
        )
        with index._connection:
            index._connection.execute(
                "INSERT INTO retrieval_fts(retrieval_fts) VALUES('integrity-check')"
            )
            index._connection.execute(
                "INSERT INTO retrieval_fts(retrieval_fts, rank) VALUES('integrity-check', 1)"
            )
        assert [c.node_id for c in index.search("survivingsearchterm")] == [
            retained.at_level(3)[0].node_id
        ]
    with LocalFTS5Index(path) as reopened:
        assert reopened.search("ghostpurgesentinel") == ()
        assert all(
            b"ghostpurgesentinel" not in row[0]
            for row in reopened._connection.execute("SELECT block FROM retrieval_fts_data")
        )
        assert reopened.search("survivingsearchterm")


def test_fts5_replacement_removes_stale_versions_without_affecting_other_studies(index):
    old = make_tree([("Page", ["obsoleteword"])], report_id="same")
    other = make_tree([("Page", ["otherstudyword"])], report_id="other", study_id="study-b")
    new = build_report_tree(
        {"version": "v2", "sections": [{"paragraphs": ["replacementword"]}]},
        report_id="same",
        study_id="study-a",
    )
    index.index_tree(old)
    index.index_tree(other)
    index.index_tree(new)
    index.index_tree(new)
    assert index.search("obsoleteword") == ()
    assert [hit.node_id for hit in index.search("replacementword")] == [new.at_level(3)[0].node_id]
    assert [hit.node_id for hit in index.search("otherstudyword")] == [other.at_level(3)[0].node_id]
    assert all(index.get_node(node.node_id) is None for node in old.nodes if node.level)


def test_fts5_authorization_precedes_limit_and_explicit_node_filter(index, clock):
    denied = make_tree([("Page", ["needle " * 50])], report_id="denied", study_id="secret")
    allowed = make_tree(report_id="allowed", study_id="public")
    tree = merge_trees([denied, allowed], space_id="shared", space_title="Shared")
    index.index_tree(tree)
    policy = SourceAccessPolicy(
        authorized_study_ids=frozenset({"public"}),
        authorized_source_keys=frozenset({"report:allowed"}),
        clock=clock,
    )
    assert [hit.node_id for hit in index.search("needle", policy=policy, limit=1)] == [
        allowed.at_level(3)[0].node_id
    ]
    assert index.search("needle", node_ids=frozenset()) == ()
    assert (
        index.search("needle", node_ids=frozenset({allowed.at_level(3)[0].node_id}))[0].node_id
        == allowed.at_level(3)[0].node_id
    )
    assert index.search("needle", limit=0) == ()
    assert index.search("()") == ()
    for invalid in (-1, True, 1.5):
        with pytest.raises(ValueError):
            index.search("needle", limit=invalid)


@pytest.mark.parametrize("candidate_limit", (10, 25, 50))
@pytest.mark.parametrize("token_limit", (10_000, 20_000))
def test_batching_respects_candidate_and_token_limits_without_losing_nodes(
    candidate_limit, token_limit
):
    tree = make_tree(
        [(f"Parent {i}", [f"evidence {j} " * 30 for j in range(7)]) for i in range(19)]
    )
    candidates = tree.at_level(3)
    batches = partition_candidates_into_batches(
        candidates,
        query="research",
        target_batch_tokens=token_limit,
        max_candidates_per_batch=candidate_limit,
    )
    assert len(batches) > 1
    assert [n.node_id for batch in batches for n in batch.candidates] == [
        n.node_id for n in candidates
    ]
    assert all(1 <= len(batch.candidates) <= candidate_limit for batch in batches)
    assert all(512 < batch.estimated_tokens <= token_limit for batch in batches)
    locations = {node.node_id: i for i, batch in enumerate(batches) for node in batch.candidates}
    # Seven siblings fit within either constraint and must stay together.
    for page in tree.at_level(2):
        assert len({locations[node.node_id] for node in tree.children(page.node_id)}) == 1


@pytest.mark.parametrize("token_limit", (10_000, 20_000))
def test_batch_token_budget_binds_even_when_candidate_count_would_fit(token_limit):
    tree = make_tree([("Large", ["内容" * 900 for _ in range(30)])], max_leaf_tokens=2000)
    batches = partition_candidates_into_batches(
        tree.at_level(3), target_batch_tokens=token_limit, max_candidates_per_batch=50
    )
    assert len(batches) > 1
    assert all(batch.estimated_tokens <= token_limit for batch in batches)
    assert all(len(batch.candidates) < 50 for batch in batches)
    assert sum(len(batch.candidates) for batch in batches) == 30


def test_batching_regroups_interleaved_parents_deduplicates_and_splits_large_groups():
    tree = make_tree([(f"Parent {i}", [f"value {j}" for j in range(4)]) for i in range(3)])
    groups = [tree.children(node.node_id) for node in tree.at_level(2)]
    interleaved = tuple(node for column in zip(*groups, strict=True) for node in column)
    batches = partition_candidates_into_batches(
        (*interleaved, *interleaved[:3]), max_candidates_per_batch=8
    )
    assert [tuple(node.parent_id for node in batch.candidates) for batch in batches] == [
        (groups[0][0].parent_id,) * 4 + (groups[1][0].parent_id,) * 4,
        (groups[2][0].parent_id,) * 4,
    ]
    assert sum(len(batch.candidates) for batch in batches) == 12
    split = partition_candidates_into_batches(groups[0], max_candidates_per_batch=2)
    assert [len(batch.candidates) for batch in split] == [2, 2]
    assert partition_candidates_into_batches([]) == ()


@pytest.mark.parametrize(
    "oversized_field", ("body", "unicode_body", "query", "shared_state", "instructions")
)
def test_batching_enforces_hard_64k_wire_cap_for_indivisible_inputs(oversized_field):
    node = make_tree().at_level(3)[0]
    options = {"target_batch_tokens": 100_000, "max_candidates_per_batch": 50}
    if oversized_field in {"body", "unicode_body"}:
        body = "a" * 65_000 if oversized_field == "body" else "中" * 22_000
        node = replace(node, body=body, estimated_tokens=estimate_tokens(body))
        assert estimate_tokens(body) < 64_000
    else:
        options[oversized_field] = "a" * 65_000
    with pytest.raises(SystemOneValidationError) as caught:
        partition_candidates_into_batches([node], **options)
    assert caught.value.code == "input_limit_exceeded"
    assert caught.value.delivery_state == "not_sent"


def test_batch_size_includes_shared_context_query_questions_and_provider_reserve():
    node = make_tree().at_level(3)[0]
    baseline = partition_candidates_into_batches([node])[0].estimated_tokens
    contextual = partition_candidates_into_batches(
        [node], query="research " * 30, shared_state="context " * 30, instructions="evaluate " * 30
    )[0].estimated_tokens
    assert contextual > baseline + 100
    with pytest.raises(SystemOneValidationError, match="input_limit_exceeded"):
        partition_candidates_into_batches([node], input_limit=1024)


@pytest.mark.parametrize(
    "field", ("target_batch_tokens", "max_candidates_per_batch", "input_limit", "overhead_tokens")
)
@pytest.mark.parametrize("invalid", (0, -1, True, 1.5))
def test_batch_limits_require_positive_integers(field, invalid):
    with pytest.raises(ValueError):
        partition_candidates_into_batches([], **{field: invalid})


def test_end_to_end_parallel_fts_and_navigation_merge_then_uniform_noul_and_choice(
    index, clock, monkeypatch
):
    semantic_doc = make_tree(
        [
            (
                "Thermal engineering",
                [
                    "A heat exchanger removes warmth from accelerator packages.",
                    "Calibration settings affect the apparatus.",
                ],
            ),
            ("Scheduling", ["Unrelated queue discipline."]),
        ],
        report_id="semantic",
    )
    exact_doc = make_tree(
        [("Inventory", ["cooling cooling exact component specification"])], report_id="exact"
    )
    tree = merge_trees([semantic_doc, exact_doc], space_id="research", space_title="Research")
    semantic, third = semantic_doc.children(semantic_doc.at_level(2)[0].node_id)
    exact = exact_doc.at_level(3)[0]
    scores = {
        semantic_doc.at_level(1)[0].node_id: 0.99,
        exact_doc.at_level(1)[0].node_id: 0.1,
        semantic_doc.at_level(2)[0].node_id: 0.99,
        semantic_doc.at_level(2)[1].node_id: 0.1,
        semantic.node_id: 0.8,
        exact.node_id: 0.95,
        third.node_id: 0.6,
    }
    oracle = DecisionOracle(
        scores=scores,
        choice=lambda state, keys: {key: 0.75 if key == semantic.node_id else 0.25 for key in keys},
    )
    index.index_tree(tree)
    assert {hit.node_id for hit in index.search("cooling")} == {exact.node_id}
    assert "cooling" not in semantic.search_text
    lexical_started, release_lexical, lexical_finished = (
        threading.Event(),
        threading.Event(),
        threading.Event(),
    )
    original_search = index.search

    def synchronized_search(*args, **kwargs):
        lexical_started.set()
        assert release_lexical.wait(5), "Tree routing failed to run concurrently with FTS5"
        try:
            return original_search(*args, **kwargs)
        finally:
            lexical_finished.set()

    monkeypatch.setattr(index, "search", synchronized_search)

    async def handler(request):
        if not oracle.payloads:
            assert await asyncio.to_thread(lexical_started.wait, 5)
            assert not lexical_finished.is_set()
            release_lexical.set()
        return oracle(request)

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(handler)
        ) as client:
            async with make_engine(
                tree,
                client,
                clock,
                index=index,
                config=DecisionRAGConfig(
                    max_concurrency=2, level_budgets={1: 1, 2: 1, 3: 3}, choice_top_m=2
                ),
            ) as engine:
                return await engine.retrieve(
                    "cooling", top_k=3, conversation_context="Earlier experiment"
                )

    try:
        result = asyncio.run(run())
    finally:
        release_lexical.set()
    assert lexical_finished.is_set()
    assert (result.mode, result.degraded, result.degrade_reason) == ("decision_rag", False, None)
    assert [hit.node_id for hit in result.hits] == [semantic.node_id, exact.node_id, third.node_id]
    first, second, last = result.hits
    assert first.origins == ("navigation",)
    assert second.origins == ("fts5",)  # Its entire L1 source was pruned.
    assert last.origins == ("navigation",)
    assert first.bm25_score is None and second.bm25_score is not None
    assert [hit.binary_score for hit in result.hits] == [0.8, 0.95, 0.6]
    assert [hit.choice_probability for hit in result.hits] == [0.75, 0.25, None]
    assert [hit.rank for hit in result.hits] == [1, 2, 3]
    assert result.elapsed_ms == 0.0
    noul_payloads = [
        p for p in oracle.payloads if next(iter(p["questions"].values()))["type"] == "noul"
    ]
    assert set(noul_payloads[0]["questions"]) == {n.node_id for n in tree.at_level(1)}
    leaf_payload = noul_payloads[-1]
    assert set(leaf_payload["questions"]) == {semantic.node_id, exact.node_id, third.node_id}
    assert set(c["id"] for c in json.loads(leaf_payload["state"])["candidates"]) == set(
        leaf_payload["questions"]
    )
    assert (
        len({q["instructions"].split(": ", 1)[1] for q in leaf_payload["questions"].values()}) == 1
    )
    assert set(oracle.payloads[-1]["questions"]["best_evidence"]["criteria"]) == {
        semantic.node_id,
        exact.node_id,
    }
    assert (
        json.loads(json.loads(leaf_payload["state"])["context"])["conversation"]
        == "Earlier experiment"
    )
    assert {(step.level, step.stage) for step in result.trace} >= {
        (0, "skip_single_root"),
        (1, "noul"),
        (2, "noul"),
        (3, "fts5"),
        (3, "noul"),
        (3, "choice"),
    }
    assert (
        result.input_tokens
        == len(oracle.payloads) * 389
        == sum(t.input_tokens for t in result.trace)
    )
    assert result.output_tokens == 0
    assert (
        result.cost_nusd == len(oracle.payloads) * 16_338 == sum(t.cost_nusd for t in result.trace)
    )
    assert result.list_cost_usd == pytest.approx(len(oracle.payloads) * 0.000016338)
    assert sum(step.requests for step in result.trace) == len(oracle.payloads)
    assert {request_id for step in result.trace for request_id in step.request_ids} == {
        f"offline-{i}" for i in range(1, len(oracle.payloads) + 1)
    }


def test_bounded_async_concurrency_of_two_is_reached_and_never_exceeded(clock):
    tree = make_tree([("Only page", [f"Independent evidence {i}" for i in range(12)])])
    oracle = DecisionOracle()

    async def run():
        active = peak = 0
        first_pair = asyncio.Event()

        async def handler(request):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if active == 2:
                first_pair.set()
            try:
                await asyncio.wait_for(first_pair.wait(), 5)
                await asyncio.sleep(0)  # Scheduler yield, never a wall-clock delay.
                return oracle(request)
            finally:
                active -= 1

        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(handler)
        ) as client:
            async with make_engine(
                tree,
                client,
                clock,
                max_concurrency=2,
                max_candidates_per_batch=1,
                choice_top_m=0,
                fts_top_k=0,
            ) as engine:
                result = await engine.retrieve("semantic query", top_k=12)
        assert active == 0
        assert peak == 2
        assert len(result.hits) == 12
        assert len(oracle.payloads) == 12
        assert Counter(
            qid for payload in oracle.payloads for qid in payload["questions"]
        ) == Counter(n.node_id for n in tree.at_level(3))
        leaf_step = next(t for t in result.trace if t.stage == "noul")
        assert (leaf_step.batches, leaf_step.requests, leaf_step.candidate_count) == (12, 12, 12)

    asyncio.run(run())


@pytest.mark.parametrize("routing_score,expected_pages", ((0.99, 1), (0.6, 2)))
def test_uncertain_branch_scores_expand_single_branch_budget(clock, routing_score, expected_pages):
    tree = make_tree([("First", ["alpha evidence"]), ("Second", ["beta evidence"])])
    pages = tree.at_level(2)
    oracle = DecisionOracle(scores={pages[0].node_id: routing_score, pages[1].node_id: 0.2})

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(oracle)
        ) as client:
            async with make_engine(
                tree, client, clock, level_budgets={1: 1, 2: 1, 3: 10}, choice_top_m=0, fts_top_k=0
            ) as engine:
                return await engine.retrieve("synonymous question")

    result = asyncio.run(run())
    assert len(result.hits) == expected_pages
    assert next(t for t in result.trace if t.level == 2).kept_count == expected_pages
    assert not any(p["questions"].keys() == {tree.root_id} for p in oracle.payloads)


def test_notepad_top_one_page_promotes_and_recent_two_supplement_next_turn(clock):
    tree = make_tree(
        [
            ("Alpha", ["First page evidence", "First page sibling"]),
            ("Beta", ["Second page evidence", "Second page sibling"]),
            ("Gamma", ["Newly navigated evidence"]),
        ]
    )
    pages = tree.at_level(2)
    a, b, c = (tree.children(page.node_id)[0] for page in pages)

    def score(state, qid):
        if tree.by_id[qid].level == 2:
            return 0.99 if qid == pages[2].node_id else 0.1
        winner = {"first turn": a.node_id, "second turn": b.node_id, "follow up": a.node_id}[
            state["query"]
        ]
        return 0.99 if qid == winner else 0.7

    oracle = DecisionOracle(score=score)
    pad = ConversationalNotepad(clock=clock)

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(oracle)
        ) as client:
            async with make_engine(
                tree,
                client,
                clock,
                notepad=pad,
                choice_top_m=0,
                fts_top_k=0,
                level_budgets={1: 1, 2: 3, 3: 10},
            ) as engine:
                first = await engine.retrieve("first turn", top_k=1)
                assert first.hits[0].node_id == a.node_id
                assert [p.resource_id for p in pad.pages] == [pages[0].node_id]
                clock.advance(1)
                second = await engine.retrieve("second turn", top_k=1)
                assert second.hits[0].node_id == b.node_id
                assert [p.resource_id for p in pad.pages] == [pages[1].node_id, pages[0].node_id]
                previous_time = pad.pages[1].last_seen_at
                clock.advance(1)
                engine.config = replace(engine.config, level_budgets={1: 1, 2: 1, 3: 10})
                start = len(oracle.payloads)
                followup = await engine.retrieve("follow up", top_k=5)
                assert [p.resource_id for p in pad.pages] == [pages[0].node_id, pages[1].node_id]
                assert pad.pages[0].last_seen_at > previous_time
                return followup, oracle.payloads[start:]

    followup, payloads = asyncio.run(run())
    assert followup.hits[0].node_id == a.node_id
    hits = {hit.node_id: hit for hit in followup.hits}
    assert hits[a.node_id].origins == ("notepad",)
    assert hits[b.node_id].origins == ("notepad",)
    assert hits[c.node_id].origins == ("navigation",)
    leaf_payload = next(
        p for p in payloads if all(tree.by_id[qid].level == 3 for qid in p["questions"])
    )
    assert set(leaf_payload["questions"]) == {n.node_id for n in tree.at_level(3)}
    shared = json.loads(json.loads(leaf_payload["state"])["context"])
    assert [p["resource_id"] for p in shared["recent_pages"]] == [
        pages[1].node_id,
        pages[0].node_id,
    ]
    assert "First page evidence" not in repr(pad.pages)


def test_notepad_keeps_recent_source_visible_when_l1_navigation_prunes_it(clock):
    old = make_tree(report_id="recent")
    new = make_tree(report_id="current")
    tree = merge_trees([old, new], space_id="all", space_title="All")
    pad = ConversationalNotepad(clock=clock)
    pad.update(old.at_level(3)[0], tree, SourceAccessPolicy(clock=clock))
    oracle = DecisionOracle(
        scores={old.at_level(1)[0].node_id: 0.1, new.at_level(1)[0].node_id: 0.99}
    )

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(oracle)
        ) as client:
            async with make_engine(
                tree,
                client,
                clock,
                notepad=pad,
                fts_top_k=0,
                choice_top_m=0,
                level_budgets={1: 1, 2: 2, 3: 2},
            ) as engine:
                return await engine.retrieve("contextual followup", top_k=2)

    result = asyncio.run(run())
    l2_payload = next(
        p for p in oracle.payloads if all(tree.by_id[q].level == 2 for q in p["questions"])
    )
    assert set(l2_payload["questions"]) == {page.node_id for page in tree.at_level(2)}
    old_hit = next(h for h in result.hits if h.source_key == "report:recent")
    assert old_hit.origins == ("navigation", "notepad")


def test_notepad_bounds_deduplicates_and_limits_supplemental_pages_to_recent_two(clock):
    tree = make_tree([(f"Page {i}", [f"Evidence {i}"]) for i in range(4)])
    pad = ConversationalNotepad(max_size=3, clock=clock)
    policy = SourceAccessPolicy(clock=clock)
    leaves = tree.at_level(3)
    for leaf in leaves:
        pad.update(leaf, tree, policy)
        clock.advance(1)
    assert [p.resource_id for p in pad.pages] == [n.parent_id for n in reversed(leaves[1:])]
    assert {n.node_id for n in pad.supplemental_candidates(tree, policy)} == {
        n.node_id for n in leaves[-2:]
    }
    pad.update(leaves[2], tree, policy)
    assert pad.pages[0].resource_id == leaves[2].parent_id
    assert len(pad.pages) == 3
    previous = pad.pages
    pad.update(None, tree, policy)
    pad.update(tree.root, tree, policy)
    assert pad.pages == previous


@pytest.mark.parametrize(
    "revocation",
    (
        "deleted",
        "source_scope",
        "study_scope",
        "source_tombstone",
        "page_tombstone",
        "removed_tree",
        "new_version",
    ),
)
def test_notepad_reauthorization_drops_deleted_revoked_missing_and_obsolete_pages(
    clock, revocation
):
    tree = make_tree()
    leaf = tree.at_level(3)[0]
    pad = ConversationalNotepad(clock=clock)
    policy = SourceAccessPolicy(clock=clock)
    pad.update(leaf, tree, policy)
    assert pad.pages
    if revocation == "deleted":
        policy = replace(policy, lifecycle={leaf.source_key: "deleted"})
    elif revocation == "source_scope":
        policy = replace(policy, authorized_source_keys=frozenset())
    elif revocation == "study_scope":
        policy = replace(policy, authorized_study_ids=frozenset({"other-study"}))
    elif revocation == "source_tombstone":
        policy = replace(policy, tombstones=frozenset({leaf.source_key}))
    elif revocation == "page_tombstone":
        policy = replace(policy, tombstones=frozenset({leaf.parent_id}))
    elif revocation == "removed_tree":
        tree = merge_trees([], space_id="empty", space_title="Empty")
    else:
        tree = build_report_tree(
            {"version": "v2", "sections": [{"paragraphs": ["Updated"]}]},
            report_id="fixture",
            study_id="study-a",
        )
    assert pad.reauthorize(tree, policy) == ()
    assert pad.page_ids(tree, policy) == ()
    assert pad.supplemental_candidates(tree, policy) == ()


def test_region_restriction_immediately_opens_circuit_and_keeps_local_hits(clock):
    tree = make_tree()
    calls = []
    breaker = CircuitBreaker(failure_threshold=10, cooldown_seconds=60, clock=clock)

    def handler(request):
        calls.append(json.loads(request.content))
        return wire_response(
            {"error": {"code": "limited_regions", "message": PRIVATE_ERROR}},
            status=403,
            headers={"cf-ray": RAY},
        )

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(handler)
        ) as client:
            async with make_engine(tree, client, clock, circuit_breaker=breaker) as engine:
                first = await engine.retrieve("needle")
                assert breaker.state == "open"
                assert breaker.last_error_code == "region_restricted"
                second = await engine.retrieve("needle")
                return first, second

    first, second = asyncio.run(run())
    for result in (first, second):
        assert result.mode == "fts5_fallback"
        assert result.degraded is True
        assert [hit.node_id for hit in result.hits] == [tree.at_level(3)[0].node_id]
        assert result.hits[0].binary_score is None
        assert result.hits[0].choice_probability is None
        assert result.hits[0].bm25_score is not None
        assert result.hits[0].origins == ("fts5",)
    assert first.degrade_reason == "region_restricted"
    assert second.degrade_reason == "circuit_open"
    assert any(t.error_code == "region_restricted" for t in first.trace)
    assert sum(t.requests for t in second.trace) == 0
    assert [p["model"] for p in calls] == ["jev-1.14"]


def test_transient_503_circuit_threshold_cooldown_half_open_and_recovery(clock):
    tree = make_tree()
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=10, clock=clock)
    oracle = DecisionOracle()
    calls, states = [], []

    def handler(request):
        calls.append(json.loads(request.content))
        states.append(breaker.state)
        if len(calls) <= 2:
            return wire_response({"error": PRIVATE_ERROR}, status=503)
        return oracle(request)

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(handler)
        ) as client:
            async with make_engine(tree, client, clock, circuit_breaker=breaker) as engine:
                first = await engine.retrieve("needle")
                assert first.degrade_reason == "http_error"
                assert breaker.state == "closed"
                second = await engine.retrieve("needle")
                assert second.degraded and breaker.state == "open"
                assert len(calls) == 2
                third = await engine.retrieve("needle")
                assert third.degrade_reason == "circuit_open"
                clock.advance(9)
                assert (await engine.retrieve("needle")).degrade_reason == "circuit_open"
                assert len(calls) == 2
                clock.advance(1)
                recovered = await engine.retrieve("needle")
                assert recovered.mode == "decision_rag" and not recovered.degraded
                assert recovered.hits and breaker.state == "closed"
                assert breaker.last_error_code is None
                assert (await engine.retrieve("needle")).mode == "decision_rag"

    asyncio.run(run())
    assert states == ["closed", "closed", "half_open", "closed"]
    assert [p["model"] for p in calls] == ["jev-1.14"] * 4


@pytest.mark.parametrize(
    "error",
    (
        SystemOneValidationError("input_limit_exceeded"),
        ZdrPolicyViolationError("zdr_policy_violation"),
        SystemOneConfigError("invalid_timeout"),
    ),
    ids=lambda error: error.code,
)
@pytest.mark.parametrize("legacy", (False, True), ids=("explicit", "legacy"))
def test_m122_local_failure_releases_half_open_probe_and_ignores_stale_tokens(clock, error, legacy):
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=10, clock=clock)
    upstream = SystemOneHTTPError("http_error", http_status=503)
    original = breaker.acquire()
    breaker.record_failure(upstream, token=original)
    breaker.record_failure(upstream, token=original)
    assert breaker.state == "open" and breaker.acquire() is None
    opened_at = breaker._opened_at
    clock.advance(11)
    if legacy:
        assert breaker.allow_request()
        probe = breaker._legacy_token.get()
    else:
        probe = breaker.acquire()
    assert probe is not None and breaker.state == "half_open"
    assert breaker.acquire() is None

    assert error.delivery_state == "not_sent"
    breaker.record_failure(error, token=None if legacy else probe)
    assert breaker.state == "open" and breaker._failures == 2
    assert breaker._opened_at == opened_at and breaker.last_error_code == "http_error"
    fresh = breaker.acquire()
    assert fresh is not None and fresh != probe and breaker.state == "half_open"
    for stale in (original, probe):
        breaker.record_failure(error, token=stale)
        assert breaker.state == "half_open" and breaker.acquire() is None
    if legacy:
        breaker.record_failure(error)  # The task-local legacy token is also stale.
        assert breaker.state == "half_open" and breaker.acquire() is None
    assert breaker._failures == 2 and breaker._opened_at == opened_at
    assert breaker.last_error_code == "http_error"
    breaker.record_success(token=fresh)
    assert breaker.state == "closed" and breaker._failures == 0
    assert breaker.last_error_code is None


def test_m122_engine_local_half_open_validation_failure_allows_immediate_recovery(clock):
    tree = make_tree()
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=10, clock=clock)
    oracle = DecisionOracle()
    states = []

    def handler(request):
        states.append(breaker.state)
        if len(states) <= 2:
            return wire_response({"error": PRIVATE_ERROR}, status=503)
        return oracle(request)

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(handler)
        ) as client:
            async with make_engine(tree, client, clock, circuit_breaker=breaker) as engine:
                for _ in range(2):
                    assert (await engine.retrieve("needle")).degrade_reason == "http_error"
                assert breaker.state == "open"
                assert (await engine.retrieve("needle")).degrade_reason == "circuit_open"
                opened_at = breaker._opened_at
                clock.advance(11)
                local = await engine.retrieve("needle", conversation_context="a" * 65_000)
                assert local.mode == "fts5_fallback" and local.degraded
                assert local.degrade_reason == "input_limit_exceeded" and local.hits
                assert any(step.error_code == "input_limit_exceeded" for step in local.trace)
                assert sum(step.requests for step in local.trace) == 0 and len(states) == 2
                assert breaker.state == "open" and breaker._failures == 2
                assert breaker._opened_at == opened_at
                assert breaker.last_error_code == "http_error"
                recovered = await engine.retrieve("needle")
                assert recovered.mode == "decision_rag" and not recovered.degraded
                assert recovered.hits and breaker.state == "closed"
                assert breaker.last_error_code is None and breaker._failures == 0

    asyncio.run(run())
    assert states == ["closed", "closed", "half_open"]
    assert len(oracle.payloads) == 1


def test_circuit_allows_only_one_probe_ignores_late_success_and_reopens_on_failure(clock):
    breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=5, clock=clock)
    error = SystemOneHTTPError(
        "http_error", http_status=503, delivery_state="completed", retryable=True
    )
    assert breaker.allow_request()
    breaker.record_failure(error)
    assert breaker.state == "open"
    breaker.record_success()  # A success admitted before opening cannot close it.
    assert breaker.state == "open"
    assert not breaker.allow_request()
    clock.advance(5)
    assert breaker.allow_request()
    assert breaker.state == "half_open"
    assert not breaker.allow_request()
    breaker.record_failure(error)
    assert breaker.state == "open"
    clock.advance(5)
    assert breaker.allow_request()
    breaker.cancel_probe()
    assert breaker.state == "open"
    assert not breaker.allow_request()
    clock.advance(5)
    assert breaker.allow_request()
    breaker.record_success()
    assert breaker.state == "closed"
    assert breaker.last_error_code is None


def test_circuit_local_errors_preserve_counter_and_circuit_open_is_not_a_failure(clock):
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=10, clock=clock)
    transient = SystemOneHTTPError("http_error", retryable=True)
    breaker.record_failure(transient)
    breaker.record_failure(SystemOneValidationError("invalid_response"))
    assert breaker.state == "closed"
    assert breaker._failures == 1
    breaker.record_failure(SystemOneError("circuit_open"))
    assert breaker.last_error_code == "http_error"
    breaker.record_failure(transient)
    assert breaker.state == "open"


@pytest.mark.parametrize("code,region", (("region_restricted", True), ("auth_failed", False)))
def test_region_or_auth_failure_opens_circuit_without_waiting_for_threshold(clock, code, region):
    breaker = CircuitBreaker(failure_threshold=100, clock=clock)
    breaker.record_failure(SystemOneHTTPError(code, region_restricted=region))
    assert breaker.state == "open"
    assert not breaker.allow_request()


def test_engine_always_enforces_zdr_even_for_an_explicitly_opted_out_client(clock):
    tree = make_tree()
    calls = []

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY,
            model="gpt-6-luna-decision",
            strict_zdr=False,
            allow_non_zdr_models=True,
            transport=httpx.MockTransport(lambda request: calls.append(request)),
        ) as client:
            async with make_engine(tree, client, clock) as engine:
                return await engine.retrieve("needle")

    result = asyncio.run(run())
    assert (result.mode, result.degraded, result.degrade_reason) == (
        "fts5_fallback",
        True,
        "zdr_policy_violation",
    )
    assert result.hits
    assert calls == []


@pytest.mark.parametrize("backend", ("decision_rag", "fts5_fallback"))
@pytest.mark.parametrize(
    "denial",
    (
        "study",
        "empty_studies",
        "source",
        "empty_sources",
        "deleted",
        "blocked",
        "source_tombstone",
        "version_tombstone",
        "document_tombstone",
        "page_tombstone",
        "leaf_tombstone",
    ),
)
def test_scope_deletion_and_tombstones_prevent_leaks_from_tree_index_and_warm_notepad(
    clock, backend, denial
):
    tree = make_tree()
    leaf = tree.at_level(3)[0]
    document = tree.at_level(1)[0]
    oracle = DecisionOracle()

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(oracle)
        ) as client:
            async with make_engine(
                tree, client if backend == "decision_rag" else None, clock, choice_top_m=0
            ) as engine:
                warm = await engine.retrieve("needle")
                assert warm.hits and engine.notepad.pages
                options = {"clock": clock}
                if denial in {"study", "empty_studies"}:
                    options["authorized_study_ids"] = frozenset(
                        {"other"} if denial == "study" else ()
                    )
                elif denial in {"source", "empty_sources"}:
                    options["authorized_source_keys"] = frozenset(
                        {"report:other"} if denial == "source" else ()
                    )
                elif denial in {"deleted", "blocked"}:
                    options["lifecycle"] = {leaf.source_key: denial}
                else:
                    tombstone = {
                        "source_tombstone": leaf.source_key,
                        "version_tombstone": (leaf.source_key, leaf.source_version),
                        "document_tombstone": document.node_id,
                        "page_tombstone": leaf.parent_id,
                        "leaf_tombstone": leaf.node_id,
                    }[denial]
                    options["tombstones"] = frozenset({tombstone})
                engine.policy = SourceAccessPolicy(**options)
                before = len(oracle.payloads)
                result = await engine.retrieve("needle")
                assert result.hits == ()
                assert result.mode == backend
                assert engine.index.get_node(leaf.node_id) == leaf  # Stale content really exists.
                assert engine.index.search("needle", policy=engine.policy) == ()
                assert leaf.node_id in tree.by_id
                assert all(
                    leaf.node_id not in payload["questions"] for payload in oracle.payloads[before:]
                )
                if denial not in {"document_tombstone"}:
                    assert engine.notepad.pages == ()

    asyncio.run(run())


@pytest.mark.parametrize("backend", ("decision_rag", "fts5_fallback"))
def test_thirty_day_cutoff_summary_only_and_blocked_retention_across_both_backends(clock, backend):
    excerpt = "needle PRIVATE retained excerpt 676767"
    tree = make_tree(
        [
            (
                "Retained page",
                [
                    {"text": excerpt},
                    {"text": "needle user-authored summary", "retention_class": "user_summary"},
                    {"text": "needle user-authored note", "retention_class": "user_note"},
                ],
            )
        ]
    )
    leaves = tree.at_level(3)
    assert [n.retention_class for n in leaves] == ["source_excerpt"] * 3
    key = leaves[0].source_key
    published = datetime(2026, 11, 1, tzinfo=timezone.utc)
    cutoff = published + timedelta(days=30)
    clock.now = cutoff.timestamp() - 1
    policy = SourceAccessPolicy(
        readable_until={key: cutoff.isoformat().replace("+00:00", "Z")}, clock=clock
    )
    oracle = DecisionOracle()

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(oracle)
        ) as client:
            async with make_engine(
                tree,
                client if backend == "decision_rag" else None,
                clock,
                policy=policy,
                choice_top_m=0,
            ) as engine:
                assert {h.node_id for h in (await engine.retrieve("needle")).hits} == {
                    n.node_id for n in leaves
                }
                clock.now = cutoff.timestamp()
                before = len(oracle.payloads)
                expired = await engine.retrieve("needle")
                assert {h.node_id for h in expired.hits} == set()
                assert excerpt not in json.dumps(oracle.payloads[before:])
                assert engine.notepad.pages == ()  # Report JSON cannot self-exempt from expiry.
                clock.advance(1)
                assert {h.node_id for h in (await engine.retrieve("needle")).hits} == set()
                engine.policy = replace(policy, lifecycle={key: "summary_only"})
                # summary_only also denies excerpts before the timestamp expires.
                clock.now = published.timestamp()
                summary = await engine.retrieve("needle")
                assert {h.node_id for h in summary.hits} == set()
                engine.policy = replace(policy, lifecycle={key: "blocked"})
                blocked = await engine.retrieve("needle")
                assert blocked.hits == ()
                assert engine.notepad.pages == ()
                assert engine.index.search("needle", policy=engine.policy) == ()
                assert all(r.mode == backend for r in (expired, summary, blocked))

    asyncio.run(run())


@pytest.mark.parametrize("backend", ("decision_rag", "fts5_fallback"))
def test_authorized_hits_survive_mixed_scope_filtering_with_limit_one(clock, backend):
    allowed = make_tree(report_id="allowed", study_id="public")
    denied = make_tree([("Hidden", ["needle " * 100])], report_id="denied", study_id="private")
    tree = merge_trees([denied, allowed], space_id="all", space_title="All")
    oracle = DecisionOracle()
    policy = SourceAccessPolicy(
        authorized_source_keys=frozenset({"report:allowed"}),
        authorized_study_ids=frozenset({"public"}),
        clock=clock,
    )

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(oracle)
        ) as client:
            async with make_engine(
                tree,
                client if backend == "decision_rag" else None,
                clock,
                policy=policy,
                choice_top_m=0,
            ) as engine:
                return await engine.retrieve("needle", top_k=1)

    result = asyncio.run(run())
    assert [hit.node_id for hit in result.hits] == [allowed.at_level(3)[0].node_id]
    assert result.mode == backend
    forbidden = {n.node_id for n in denied.nodes if n.level}
    assert all(not forbidden.intersection(p["questions"]) for p in oracle.payloads)
    assert all("Hidden" not in p["state"] for p in oracle.payloads)


@pytest.mark.parametrize("cutoff_kind", ("aware", "naive", "iso", "seconds"))
def test_access_policy_normalizes_cutoff_timestamps_and_expires_at_boundary(cutoff_kind, clock):
    leaf = make_tree().at_level(3)[0]
    date = datetime(2026, 12, 1, tzinfo=timezone.utc)
    cutoff = {
        "aware": date,
        "naive": date.replace(tzinfo=None),
        "iso": "2026-12-01T00:00:00Z",
        "seconds": date.timestamp(),
    }[cutoff_kind]
    policy = SourceAccessPolicy(readable_until={leaf.source_key: cutoff}, clock=clock)
    assert policy.allows(leaf, now=date.timestamp() - 1)
    assert not policy.allows(leaf, now=date)
    assert not policy.allows(leaf, now=date.timestamp() + 1)
    assert policy.allows(replace(leaf, retention_class="user_summary"), now=date)
    assert policy.allows(replace(leaf, retention_class="user_note"), now=date)


def test_revocation_while_batches_wait_for_semaphore_prevents_later_outbound_content(clock):
    tree = make_tree([("Page", [f"needle private evidence {i}" for i in range(6)])])
    oracle = DecisionOracle()

    async def run():
        engine = None

        async def handler(request):
            response = oracle(request)
            engine.policy = SourceAccessPolicy(authorized_source_keys=frozenset(), clock=clock)
            await asyncio.sleep(0)
            return response

        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(handler)
        ) as client:
            async with make_engine(
                tree, client, clock, max_concurrency=1, max_candidates_per_batch=1, choice_top_m=0
            ) as engine:
                result = await engine.retrieve("needle")
                assert result.hits == ()
                assert engine.notepad.pages == ()

    asyncio.run(run())
    assert len(oracle.payloads) == 1
    assert len(oracle.payloads[0]["questions"]) == 1


@pytest.mark.parametrize("backend", ("decision_rag", "fts5_fallback"))
@pytest.mark.parametrize("expiry", ("summary_only", "thirty_days"))
def test_h1_complete_states_and_hit_titles_exclude_deleted_and_expired_text(clock, backend, expiry):
    forbidden = (
        "DELETED_NOTE_TITLE_8491",
        "EXPIRED_QUOTE_8492",
        "EXPIRED_PROBLEM_8493",
        "EXPIRED_REPORT_TITLE_8494",
        "EMPTY_SECTION_TITLE_8495",
    )
    notes = build_notes_tree(
        [
            {"title": forbidden[0], "report_id": "deleted", "note_markdown": "needle deleted note"},
            {
                "report_id": "expired",
                "problem": forbidden[1],
                "highlight_text": forbidden[1],
                "note_markdown": "needle retained commentary",
            },
            {"title": "Public note", "note_markdown": "needle public commentary"},
        ]
    )
    expired = build_report_tree(
        {"title": forbidden[3], "sections": [{"problem": forbidden[2]}]}, report_id="expired"
    )
    mixed = make_tree(
        [("Public page", ["needle public content"]), (forbidden[4], ["needle removed content"])],
        report_id="mixed",
    )
    other = make_tree([("Other public page", ["needle public content"])], report_id="other")
    tree = merge_trees([notes, expired, mixed, other], space_id="audit", space_title="Audit")
    # No protected body is ever promoted into structural metadata or a retained note title.
    assert expired.at_level(2)[0].title == "Section 1"
    assert forbidden[0] not in notes.at_level(1)[0].routing_summary
    assert all(n.title == "Note" for n in notes.at_level(3) if n.source_path.startswith("/1/"))
    cutoff = datetime(2026, 11, 1, tzinfo=timezone.utc) + timedelta(days=30)
    clock.now = cutoff.timestamp()
    policy = SourceAccessPolicy(
        lifecycle={
            "report:deleted": "deleted",
            **({"report:expired": "summary_only"} if expiry == "summary_only" else {}),
        },
        readable_until={"report:expired": cutoff} if expiry == "thirty_days" else {},
        tombstones=frozenset({mixed.at_level(3)[1].node_id}),
        clock=clock,
    )
    oracle = DecisionOracle()

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(oracle)
        ) as client:
            async with make_engine(
                tree,
                client if backend == "decision_rag" else None,
                clock,
                policy=policy,
                choice_top_m=0,
            ) as engine:
                engine.notepad.update(notes.at_level(3)[0], tree, SourceAccessPolicy())
                result = await engine.retrieve("needle")
                assert any(h.node.body == "needle retained commentary" for h in result.hits)
                assert all(engine._allowed(n) is False for n in expired.nodes if n.level)
                assert not engine._allowed(mixed.at_level(2)[1])
                return result

    result = asyncio.run(run())
    surfaces = [p["state"] for p in oracle.payloads]
    surfaces.extend(f"{h.node.title}\n{h.node.routing_summary}\n{h.node.body}" for h in result.hits)
    for marker in forbidden:
        assert all(marker.encode() not in surface.encode() for surface in surfaces)
    if backend == "decision_rag":
        assert oracle.payloads
        assert any(mixed.at_level(1)[0].node_id in p["questions"] for p in oracle.payloads)
        assert any(
            n.node_id in p["questions"] for n in notes.at_level(2)[1:] for p in oracle.payloads
        )


@pytest.mark.parametrize("backend", ("decision_rag", "fts5_fallback"))
@pytest.mark.parametrize("title_field", ("title", "topic"))
def test_h1_linked_note_titles_never_retain_expired_excerpts(clock, backend, title_field):
    secrets = ("EXPIRED_EXCERPT_IN_TITLE", "EXPIRED_HIGHLIGHT")
    tree = build_notes_tree(
        [
            {
                "report_id": "r1",
                title_field: secrets[0],
                "highlight_text": secrets[1],
                "note_markdown": "safe user comment",
            },
            {"title": "Standalone title", "note_markdown": "safe standalone comment"},
        ]
    )
    cutoff = datetime(2026, 11, 1, tzinfo=timezone.utc) + timedelta(days=30)
    clock.now = cutoff.timestamp() + 1
    policy = SourceAccessPolicy(
        lifecycle={"report:r1": "summary_only"},
        readable_until={"report:r1": cutoff},
        clock=clock,
    )
    oracle = DecisionOracle()

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(oracle)
        ) as client:
            async with make_engine(
                tree, client if backend == "decision_rag" else None, clock, policy=policy
            ) as engine:
                return await engine.retrieve("safe")

    result = asyncio.run(run())
    assert result.mode == backend
    assert {hit.node.body for hit in result.hits} == {
        "safe user comment",
        "safe standalone comment",
    }
    retained = next(hit.node for hit in result.hits if hit.node.body == "safe user comment")
    assert retained.title == tree.at_level(2)[0].title == "Note"
    assert tree.at_level(2)[1].title == "Standalone title"
    surfaces = [p["state"] for p in oracle.payloads]
    surfaces.extend(f"{h.node.title}\n{h.node.routing_summary}\n{h.node.body}" for h in result.hits)
    assert all(secret not in surface for secret in secrets for surface in surfaces)
    assert bool(oracle.payloads) == (backend == "decision_rag")


@pytest.mark.parametrize("backend", ("decision_rag", "fts5_fallback"))
@pytest.mark.parametrize("placement", ("turn", "message_memories", "message_summary"))
@pytest.mark.parametrize("denial", ("expired", "restricted"))
def test_h1_session_memories_isolate_message_titles_and_metadata(clock, backend, placement, denial):
    secrets = ("EXPIRED_MESSAGE_BODY", "RESTRICTED_TURN_TITLE", "RESTRICTED_MESSAGE_METADATA")
    memory = {"text": "needle safe memory", "study_id": "allowed"}
    message = {
        "title": secrets[0],
        "content": secrets[0],
        "sourceReview": {"private": secrets[2]},
        "anchor": secrets[2],
        "sourceIds": [secrets[2]],
        "study_id": "private" if denial == "restricted" else "allowed",
    }
    turn = {"title": secrets[1], "messages": [message]}
    if placement == "turn":
        turn["memories"] = [memory]
    elif placement == "message_memories":
        message["memories"] = [memory]
    else:
        message["summary"] = {**memory, "retention_class": "user_summary"}
    tree = build_session_tree(
        {
            "session_id": "memory-isolation",
            "turns": [
                turn,
                {"memories": [{"text": "needle second memory", "study_id": "allowed"}]},
            ],
        }
    )
    policy = SourceAccessPolicy(
        lifecycle={"session:memory-isolation": "summary_only"} if denial == "expired" else {},
        readable_until={"session:memory-isolation": clock() - 1} if denial == "expired" else {},
        authorized_study_ids=frozenset({"allowed"}),
        clock=clock,
    )
    oracle = DecisionOracle()

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(oracle)
        ) as client:
            async with make_engine(
                tree, client if backend == "decision_rag" else None, clock, policy=policy
            ) as engine:
                assert engine.index.search(secrets[0], policy=policy) == ()
                return await engine.retrieve("needle")

    result = asyncio.run(run())
    assert result.mode == backend
    assert {hit.node.body for hit in result.hits} == {"needle safe memory", "needle second memory"}
    for hit in result.hits:
        assert hit.node.retention_class == "user_summary"
        assert hit.node.node_kind == "memory_atom"
        assert hit.node.title == "Memory"
        assert hit.node.source_ids == ()
    surfaces = [p["state"] for p in oracle.payloads]
    surfaces.extend(
        f"{h.node.title}\n{h.node.routing_summary}\n{h.node.body}\n{_json_value(h.node.metadata)}"
        for h in result.hits
    )
    assert all(secret not in surface for secret in secrets for surface in surfaces)
    assert bool(oracle.payloads) == (backend == "decision_rag")


@pytest.mark.parametrize("target_field", ("target_report_id", "report_id", "reportId"))
@pytest.mark.parametrize("revocation", ("tombstone", "deleted", "blocked"))
@pytest.mark.parametrize("content_field", ("text", "summary", "memories"))
def test_h1_memory_explicit_report_target_survives_parsing_and_honors_deletion(
    index, target_field, revocation, content_field
):
    content = (
        "needle safe memory"
        if content_field == "text"
        else {"text": "needle safe memory", "retention_class": "user_summary"}
    )
    tree = build_session_tree(
        {"id": "s", "memories": [{content_field: content, target_field: "r1"}]}
    )
    memory = tree.at_level(3)[0]
    assert memory.body == "needle safe memory"
    assert memory.metadata["target_report_id"] == "r1"
    index.index_tree(tree)
    expired = SourceAccessPolicy(lifecycle={"report:r1": "summary_only"})
    assert [c.node_id for c in index.search("needle", policy=expired)] == [memory.node_id]
    revoked = SourceAccessPolicy(
        tombstones=frozenset({"report:r1"}) if revocation == "tombstone" else frozenset(),
        lifecycle={"report:r1": revocation} if revocation != "tombstone" else {},
    )
    assert not revoked.allows(memory)
    assert index.search("needle", policy=revoked) == ()


@pytest.mark.parametrize(
    "target",
    (
        '{"report_id":"deleted","report_id":null}',
        '{"report_id":"deleted","report\\u005fid":null}',
        '{"report_id":"deleted","nested":{"report_id":"deleted","report_id":null}}',
        '{"report_id":"deleted","nested":{"report_id":"deleted","report\\u005fid":null}}',
        '{"nested":[{"report_id":"deleted","report_id":null}]}',
        '{"report_id":"deleted","nested":{"anchor":"a","anchor":"b"}}',
    ),
)
def test_h2_serialized_note_target_rejects_duplicate_keys_at_every_depth(target):
    with pytest.raises(ValueError, match="^duplicate key in note target JSON$"):
        build_notes_tree([{"target": target, "highlight_text": "DELETED_REPORT_SECRET"}])


@pytest.mark.parametrize("backend", ("decision_rag", "fts5_fallback"))
@pytest.mark.parametrize("layout", ("paragraphs", "triage"))
@pytest.mark.parametrize(
    "field",
    (
        "taxonomy",
        "gaps",
        "prProgress",
        "papers",
        "pullRequests",
        "references",
        "evidenceDetails",
        "pendingEvidence",
        "sections",
    ),
)
def test_h4_mixed_study_atoms_in_one_group_never_share_a_leaf(clock, backend, field, layout):
    secret = "privatestudybody839719"
    item = (
        {
            "paragraphs": [
                {"study_id": "allowed", "text": "needle allowed content"},
                {"studyId": "private", "text": f"needle {secret}"},
            ]
        }
        if layout == "paragraphs"
        else {
            "study_id": "allowed",
            "text": "needle allowed content",
            "triage": {"studyId": "private", "reason": f"needle {secret}"},
        }
    )
    tree = build_report_tree(
        {field: [item]},
        report_id="mixed-atoms",
    )
    policy = SourceAccessPolicy(authorized_study_ids=frozenset({"allowed"}), clock=clock)
    oracle = DecisionOracle()

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(oracle)
        ) as client:
            async with make_engine(
                tree, client if backend == "decision_rag" else None, clock, policy=policy
            ) as engine:
                assert engine.index.search(secret, policy=policy) == ()
                candidates = engine.index.search("needle", policy=policy)
                assert candidates
                assert all(secret not in repr(engine.index.get_node(c.node_id)) for c in candidates)
                return await engine.retrieve("needle")

    result = asyncio.run(run())
    assert result.mode == backend
    assert result.hits and all(h.node.study_id == "allowed" for h in result.hits)
    assert all(secret not in repr(h.node) for h in result.hits)
    assert secret not in json.dumps(oracle.payloads)
    assert bool(oracle.payloads) == (backend == "decision_rag")


def test_h4_mixed_study_replacement_purges_all_descendants_and_sqlite_bytes(index):
    secrets = ("obsoleteallowedbody839711", "obsoleteprivatebody839712")
    old = build_notes_tree(
        [
            {"study_id": study, "note_markdown": secret}
            for study, secret in zip(("allowed", "private"), secrets, strict=True)
        ],
        collection_id="mixed",
    )
    new = build_notes_tree(
        [{"study_id": "allowed", "note_markdown": "replacementbody839713"}],
        collection_id="mixed",
    )
    other = build_notes_tree(
        [{"study_id": "private", "note_markdown": "othersourcebody839714"}],
        collection_id="other",
    )
    assert old.at_level(1)[0].study_id is None
    index.index_tree(old)
    index.index_tree(other)
    assert all(secret.encode() in index._connection.serialize() for secret in secrets)
    index.index_tree(new, replace_sources=True)
    assert all(index.get_node(n.node_id) is None for n in old.nodes if n.level)
    assert all(index.search(secret) == () for secret in secrets)
    assert all(secret.encode() not in index._connection.serialize() for secret in secrets)
    assert index.get_node(other.at_level(3)[0].node_id) == other.at_level(3)[0]
    assert index.search("othersourcebody839714") and index.search("replacementbody839713")
    with index._connection:
        index._connection.execute(
            "INSERT INTO retrieval_fts(retrieval_fts) VALUES('integrity-check')"
        )
        index._connection.execute(
            "INSERT INTO retrieval_fts(retrieval_fts, rank) VALUES('integrity-check', 1)"
        )


def test_m4_nonretryable_read_timeouts_trip_breaker_and_skip_subsequent_network(clock):
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=60, clock=clock)
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("private upstream diagnostic")

    error = SystemOneTransportError("read_timeout", delivery_state="sent_unknown", retryable=True)
    assert error.retryable is False

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(handler)
        ) as client:
            async with make_engine(make_tree(), client, clock, circuit_breaker=breaker) as engine:
                for count in (1, 2):
                    result = await engine.retrieve("needle")
                    assert result.mode == "fts5_fallback" and result.degraded and result.hits
                    assert result.degrade_reason == "timeout"
                    assert breaker._failures == count
                    assert breaker.state == ("closed" if count == 1 else "open")
                for _ in range(2):
                    result = await engine.retrieve("needle")
                    assert result.mode == "fts5_fallback" and result.hits
                    assert result.degrade_reason == "circuit_open"
                    assert sum(t.requests for t in result.trace) == 0
                    assert breaker._failures == 2 and breaker.state == "open"
                assert len(calls) == 2

    asyncio.run(run())


@pytest.mark.parametrize(
    "error",
    [
        SystemOneTransportError(code, delivery_state=delivery)
        for code, delivery in (
            ("connect_timeout", "not_sent"),
            ("write_timeout", "sent_unknown"),
            ("read_timeout", "sent_unknown"),
            ("total_timeout", "sent_unknown"),
            ("connection_reset", "sent_unknown"),
        )
    ]
    + [SystemOneHTTPError("http_error", http_status=status) for status in (429, 500, 503)]
    + [SystemOneValidationError("invalid_response", http_status=status) for status in (200, 502)],
    ids=lambda error: f"{error.code}-{error.http_status}",
)
def test_m4_all_upstream_failures_count_independently_of_retryability(clock, error):
    assert not error.retryable
    breaker = CircuitBreaker(failure_threshold=2, clock=clock)
    calls = []

    async def fail(*args):
        calls.append(args)
        raise error

    async def run():
        async with make_engine(
            make_tree(),
            SimpleNamespace(model="jev-1.14", noul=fail),
            clock,
            circuit_breaker=breaker,
        ) as engine:
            for count in (1, 2):
                result = await engine.retrieve("needle")
                assert result.mode == "fts5_fallback" and result.hits
                assert result.degrade_reason == error.code
                assert breaker._failures == count
            assert breaker.state == "open"
            assert (await engine.retrieve("needle")).degrade_reason == "circuit_open"
            assert len(calls) == 2

    asyncio.run(run())


@pytest.mark.parametrize(
    "error",
    [
        SystemOneError(code)
        for code in ("region_restricted", "auth_failed", "unauthorized", "forbidden")
    ]
    + [SystemOneHTTPError("http_error", http_status=status) for status in (401, 403, 451)]
    + [SystemOneError("policy_denied", region_restricted=True)],
    ids=lambda error: f"{error.code}-{error.http_status}",
)
def test_m4_fatal_upstream_denials_open_immediately(clock, error):
    breaker = CircuitBreaker(failure_threshold=100, clock=clock)
    token = breaker.acquire()
    breaker.record_failure(error, token=token)
    assert breaker._failures == 1 and breaker.state == "open"
    assert breaker.acquire() is None


@pytest.mark.parametrize(
    "error",
    (
        ZdrPolicyViolationError("zdr_policy_violation"),
        SystemOneConfigError("invalid_timeout"),
        SystemOneValidationError("invalid_request"),
        SystemOneError("circuit_open"),
    ),
    ids=lambda error: error.code,
)
@pytest.mark.parametrize("state", ("closed", "half_open"))
def test_m4_local_errors_preserve_availability_failure_count(clock, error, state):
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=1, clock=clock)
    token = breaker.acquire()
    upstream = SystemOneTransportError("read_timeout", delivery_state="sent_unknown")
    breaker.record_failure(upstream, token=token)
    if state == "half_open":
        breaker.record_failure(upstream, token=token)
        clock.advance(1)
        token = breaker.acquire()
    failures = breaker._failures
    breaker.record_failure(error, token=token)
    expected_state = "open" if state == "half_open" and error.code != "circuit_open" else state
    assert breaker.state == expected_state and breaker._failures == failures
    assert breaker.last_error_code == "read_timeout"
    if expected_state == "open":
        token = breaker.acquire()
        assert token is not None
    breaker.record_success(token=token)
    assert breaker.state == "closed" and breaker._failures == 0


@pytest.mark.parametrize("outer,inner", (("report_id", "reportId"), ("reportId", "report_id")))
def test_h2_null_report_alias_does_not_downgrade_linked_excerpt(outer, inner):
    tree = build_notes_tree(
        [
            {
                outer: None,
                "target": {inner: "r"},
                "highlight_text": "protected excerpt",
                "note_markdown": "commentary",
            }
        ]
    )
    quote, note = tree.at_level(3)
    assert quote.metadata["target_report_id"] == "r"
    assert (quote.retention_class, note.retention_class) == ("source_excerpt", "user_note")
    for policy in (
        SourceAccessPolicy(tombstones=frozenset({"report:r"})),
        SourceAccessPolicy(lifecycle={"report:r": "deleted"}),
    ):
        assert not policy.allows(quote) and not policy.allows(note)
    for policy in (
        SourceAccessPolicy(lifecycle={"report:r": "summary_only"}),
        SourceAccessPolicy(readable_until={"report:r": 30 * 86400}, clock=lambda: 30 * 86400),
    ):
        assert not policy.allows(quote) and policy.allows(note)


@pytest.mark.parametrize(
    "key,alias",
    (
        ("report_id", "reportId"),
        ("section_id", "sectionId"),
        ("anchor", "anchor"),
        ("study_id", "studyId"),
        ("project_id", "projectId"),
    ),
)
def test_h2_all_identity_aliases_ignore_null_and_reject_conflicts(key, alias):
    note = {key: None, "target": {alias: "valid"}, "note_markdown": "commentary"}
    node = build_notes_tree([note]).at_level(3)[0]
    metadata_key = {
        "report_id": "target_report_id",
        "section_id": "target_section_id",
        "anchor": "target_anchor",
    }.get(key, key)
    assert node.metadata[metadata_key] == "valid"
    note[key] = "conflict"
    with pytest.raises(ValueError, match="conflicting"):
        build_notes_tree([note])


@pytest.mark.parametrize(
    "key",
    (
        "report_id",
        "reportId",
        "section_id",
        "sectionId",
        "anchor",
        "study_id",
        "studyId",
        "project_id",
        "projectId",
    ),
)
@pytest.mark.parametrize("value", ("", "  ", 123, True, [], {}, "r\n1", "r\x001"))
def test_h2_invalid_nonnull_identity_fails_closed(key, value):
    for note in ({key: value}, {"target": {key: value}}):
        with pytest.raises(ValueError):
            build_notes_tree([{**note, "highlight_text": "must not become user content"}])


@pytest.mark.parametrize("target", ("{broken", "null", "[]", "123", '"text"', [], 123, True))
def test_h2_invalid_target_json_or_type_fails_closed(target):
    with pytest.raises(ValueError):
        build_notes_tree([{"target": target, "highlight_text": "must not become user content"}])


@pytest.mark.parametrize("field", ("retention_class", "retentionClass"))
@pytest.mark.parametrize("declared", ("user_note", "user_summary"))
def test_h3_report_content_cannot_self_declare_retention(field, declared, index):
    tree = build_report_tree(
        {
            "sections": [{"paragraphs": [{"text": "needle protected", field: declared}]}],
            "papers": [{"id": "paper:real", "summary": "needle protected item", field: declared}],
        },
        report_id="r",
    )
    assert tree.at_level(3)
    assert all(n.retention_class == "source_excerpt" for n in tree.at_level(3))
    index.index_tree(tree)
    for policy in (
        SourceAccessPolicy(lifecycle={"report:r": "summary_only"}),
        SourceAccessPolicy(readable_until={"report:r": 30 * 86400}, clock=lambda: 30 * 86400),
    ):
        assert not any(policy.allows(n) for n in tree.at_level(3))
        assert index.search("needle", policy=policy) == ()


@pytest.mark.parametrize("backend", ("decision_rag", "fts5_fallback"))
def test_h4_note_excerpt_requires_target_report_authorization(clock, backend):
    secret = "TARGET_REPORT_PRIVATE_39012"
    tree = build_notes_tree(
        [
            {
                "report_id": "r",
                "highlight_text": secret,
                "note_markdown": "needle authorized commentary",
            }
        ]
    )
    policy = SourceAccessPolicy(authorized_source_keys=frozenset({"notes:default"}))
    quote, note = tree.at_level(3)
    assert not policy.allows(quote) and policy.allows(note)
    assert replace(policy, authorized_source_keys=frozenset({"notes:default", "report:r"})).allows(
        quote
    )
    oracle = DecisionOracle()

    async def run():
        async with AsyncSystemOneDecisionClient(
            API_KEY, transport=httpx.MockTransport(oracle)
        ) as client:
            async with make_engine(
                tree, client if backend == "decision_rag" else None, clock, policy=policy
            ) as engine:
                return await engine.retrieve("needle")

    assert [h.node for h in asyncio.run(run()).hits] == [note]
    assert secret not in json.dumps(oracle.payloads)


@pytest.mark.parametrize("alias", ("study_id", "studyId"))
@pytest.mark.parametrize("builder", ("notes", "report", "session"))
def test_h4_declared_study_mismatch_is_rejected_in_every_builder(alias, builder):
    item = {alias: "b", "text": "private study b"}
    with pytest.raises(ValueError, match="study_id"):
        if builder == "notes":
            build_notes_tree([item], study_id="a")
        elif builder == "report":
            build_report_tree({"sections": [{"paragraphs": [item]}]}, report_id="r", study_id="a")
        else:
            build_session_tree({"messages": [item]}, study_id="a")


def test_h4_unscoped_collection_preserves_each_notes_study_and_filters_index(index):
    tree = build_notes_tree(
        [
            {"study_id": "a", "note_markdown": "needle public"},
            {"studyId": "b", "note_markdown": "needle private"},
        ]
    )
    assert [n.study_id for n in tree.at_level(2)] == ["a", "b"]
    assert [n.study_id for n in tree.at_level(3)] == ["a", "b"]
    index.index_tree(tree)
    policy = SourceAccessPolicy(authorized_study_ids=frozenset({"a"}))
    assert [c.node_id for c in index.search("needle", policy=policy)] == [
        tree.at_level(3)[0].node_id
    ]


def test_h4_metadata_is_recursively_immutable_and_index_roundtrip_preserves_it(index):
    tree = build_notes_tree([{"report_id": "r", "highlight_text": "needle protected"}])
    source = {"target_report_id": "r", "nested": {"items": [{"value": "original"}]}}
    leaf = replace(tree.at_level(3)[0], metadata=source)
    frozen = KBTree(
        tree.root_id, tuple(leaf if n.node_id == leaf.node_id else n for n in tree.nodes), source
    )
    source["nested"]["items"][0]["value"] = "tampered"
    index.index_tree(frozen)
    restored = index.get_node(leaf.node_id)
    assert restored == leaf
    for metadata in (leaf.metadata, restored.metadata, frozen.metadata):
        assert isinstance(metadata, MappingProxyType)
        assert isinstance(metadata["nested"], MappingProxyType)
        assert isinstance(metadata["nested"]["items"], tuple)
        assert metadata["nested"]["items"][0]["value"] == "original"
        with pytest.raises(TypeError):
            metadata["target_report_id"] = None
        with pytest.raises(TypeError):
            metadata["nested"]["items"][0]["value"] = "tampered"
    assert not SourceAccessPolicy(tombstones=frozenset({"report:r"})).allows(restored)


class AuditWireStream(httpx.SyncByteStream, httpx.AsyncByteStream):
    def __init__(self, data):
        self.data, self.reads, self.closed = data, 0, threading.Event()

    def __iter__(self):
        self.reads += 1
        yield self.data

    async def __aiter__(self):
        self.reads += 1
        yield self.data

    def close(self):
        self.closed.set()

    async def aclose(self):
        self.close()


@pytest.mark.parametrize("encoding", ("gzip", "GZip", "br", "gzip, identity"))
def test_h5_compression_bomb_is_rejected_before_read_or_decompression(
    client_kind, encoding, monkeypatch
):
    from httpx._decoders import GZipDecoder

    bomb = gzip.compress(b"x" * (8 * 1024 * 1024))
    assert 8000 < len(bomb) < 8300
    stream = AuditWireStream(bomb)
    monkeypatch.setattr(GZipDecoder, "decode", lambda *args: pytest.fail("Must not decompress"))

    def handler(request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, headers={"CoNtEnT-EnCoDiNg": encoding}, stream=stream)

    tracemalloc.start()
    try:
        with pytest.raises(SystemOneValidationError) as caught:
            invoke_client(client_kind, handler, options={"max_response_bytes": 1024})
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert caught.value.code == "unsupported_content_encoding"
    assert peak < 1024 * 1024  # Excludes creation of the synthetic bomb itself.
    assert stream.reads == 0 and stream.closed.is_set()


# Captured before the autouse network guard; only the memory backend test restores these.
_REAL_SYNC_HTTP = httpx.HTTPTransport.handle_request
_REAL_ASYNC_HTTP = httpx.AsyncHTTPTransport.handle_async_request


def test_h6_real_httpcore_debug_headers_never_reach_any_log_handler(
    client_kind, caplog, monkeypatch
):
    caplog.set_level(logging.DEBUG)
    body = json.dumps(FROZEN_NOUL).encode()
    response = (
        b"HTTP/1.1 200 OK\r\nContent-Length: "
        + str(len(body)).encode()
        + b"\r\nX-Request-ID: "
        + API_KEY.encode()
        + b"\r\nSet-Cookie: session="
        + API_KEY.encode()
        + b"\r\n\r\n"
        + body
    )
    written = bytearray()

    class MemoryStream(httpcore.NetworkStream):
        remaining = response

        def read(self, max_bytes, timeout=None):
            data, self.remaining = self.remaining[:max_bytes], self.remaining[max_bytes:]
            return data

        def write(self, buffer, timeout=None):
            written.extend(buffer)

        def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            return self

        def get_extra_info(self, info):
            return None

        def close(self):
            pass

    class MemoryBackend(httpcore.NetworkBackend):
        def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            return MemoryStream()

    class AsyncMemoryStream(httpcore.AsyncNetworkStream):
        def __init__(self):
            self.sync = MemoryStream()

        async def read(self, max_bytes, timeout=None):
            return self.sync.read(max_bytes, timeout)

        async def write(self, buffer, timeout=None):
            self.sync.write(buffer, timeout)

        async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            return self

        def get_extra_info(self, info):
            return None

        async def aclose(self):
            pass

    class AsyncMemoryBackend(httpcore.AsyncNetworkBackend):
        async def connect_tcp(
            self, host, port, timeout=None, local_address=None, socket_options=None
        ):
            return AsyncMemoryStream()

    if client_kind == "sync":
        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _REAL_SYNC_HTTP)
        with SystemOneDecisionClient(API_KEY) as client:
            client._http._transport._pool._network_backend = MemoryBackend()
            result = client.noul(PRIVATE_STATE, {"q": PRIVATE_INSTRUCTIONS})
    else:
        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _REAL_ASYNC_HTTP)

        async def run():
            async with AsyncSystemOneDecisionClient(API_KEY) as client:
                client._http._transport._pool._network_backend = AsyncMemoryBackend()
                return await client.noul(PRIVATE_STATE, {"q": PRIVATE_INSTRUCTIONS})

        result = asyncio.run(run())
    assert result.scores["q"] == 0.875 and result.request_id is None
    assert b"Authorization: Bearer " + API_KEY.encode() in written
    assert PRIVATE_STATE.encode() in written
    assert any(r.name == "httpcore.http11" and r.levelno == logging.DEBUG for r in caplog.records)
    # Also exercise future emitting loggers, with handlers attached directly.
    for name in (
        "httpx",
        "httpcore",
        "httpcore.connection",
        "httpcore.http2",
        "httpcore.proxy",
        "httpcore.socks",
        "httpcore.future.new_protocol",
    ):
        logger = logging.getLogger(name)
        logger.addHandler(caplog.handler)
        try:
            logger.debug("Authorization=%s Set-Cookie=%s body=%s", API_KEY, API_KEY, PRIVATE_STATE)
        finally:
            logger.removeHandler(caplog.handler)
    assert_no_leak(caplog.text, *(repr(r.__dict__) for r in caplog.records))


@pytest.mark.parametrize("method", ("reauthorize", "supplemental_candidates"))
@pytest.mark.parametrize("level", (1, 2))
@pytest.mark.parametrize("denial", ("tombstone", "deleted", "blocked", "source", "study"))
def test_m1_notepad_direct_calls_validate_complete_ancestor_chain(method, level, denial):
    original = make_tree()
    ancestor = replace(
        original.at_level(level)[0], source_key="report:ancestor", study_id="ancestor"
    )
    tree = KBTree(
        original.root_id,
        tuple(ancestor if n.node_id == ancestor.node_id else n for n in original.nodes),
    )
    leaf = tree.at_level(3)[0]
    pad = ConversationalNotepad()
    pad.update(leaf, tree, SourceAccessPolicy())
    assert pad.pages
    options = {}
    if denial == "tombstone":
        options["tombstones"] = frozenset({ancestor.node_id})
    elif denial in {"deleted", "blocked"}:
        options["lifecycle"] = {ancestor.source_key: denial}
    elif denial == "source":
        options["authorized_source_keys"] = frozenset({leaf.source_key})
    else:
        options["authorized_study_ids"] = frozenset({leaf.study_id})
    policy = SourceAccessPolicy(**options)
    assert policy.allows(leaf)  # Only the ancestor revokes this previously admitted leaf.
    assert getattr(pad, method)(tree, policy) == ()
    assert pad.pages == ()


@pytest.mark.parametrize("kind", ("report", "session", "notes"))
@pytest.mark.parametrize("attack", ("deep", "surrogate", "bytes"))
def test_m2_input_limits_raise_controlled_value_errors(kind, attack):
    assert (MAX_JSON_DEPTH, MAX_TREE_NODES, MAX_INPUT_BYTES) == (64, 20_000, 16 * 1024 * 1024)
    value = (
        "\ud800"
        if attack == "surrogate"
        else "x" * (MAX_INPUT_BYTES + 1)
        if attack == "bytes"
        else "leaf"
    )
    if attack == "deep":
        for _ in range(1200):
            value = {"nested": value}
    with pytest.raises(ValueError) as caught:
        if kind == "report":
            build_report_tree({"sections": [value]}, report_id="r")
        elif kind == "session":
            build_session_tree({"messages": [value]})
        else:
            build_notes_tree([{"note_markdown": value}])
    assert not isinstance(caught.value, (UnicodeError, RecursionError))


def test_m2_tree_node_budget_is_enforced_during_build_and_merge():
    with pytest.raises(ValueError, match="tree nodes"):
        build_report_tree({"sections": [{"paragraphs": ["x"] * MAX_TREE_NODES}]}, report_id="r")
    tree = make_tree()
    with pytest.raises(ValueError, match="tree nodes"):
        KBTree(tree.root_id, (tree.root,) * (MAX_TREE_NODES + 1))


def test_m3_only_declared_source_registries_resolve_references():
    tree = build_report_tree(
        {
            "sections": [{"text": "evidence", "sourceIds": ["paper:ghost-999", "paper:real"]}],
            "chapters": [{"sourceIds": ["github:ghost-999"], "text": "evidence"}],
            "papers": [{"id": "paper:real", "title": "Declared paper"}],
            "pullRequests": [{"sourceId": "github:real", "title": "Declared PR"}],
        },
        report_id="r",
    )
    assert tree.metadata["unresolved_source_ids"] == ("github:ghost-999", "paper:ghost-999")


@pytest.mark.parametrize(
    "error_type",
    (SystemOneError, SystemOneHTTPError, SystemOneTransportError, SystemOneValidationError),
)
def test_m4_sent_unknown_is_never_retryable_even_at_constructor_boundary(error_type):
    assert error_type(delivery_state="sent_unknown", retryable=True).retryable is False


def test_m4_midstream_disconnect_is_not_retryable(client_kind):
    class Broken(AuditWireStream):
        def __iter__(self):
            yield b"{"
            raise httpx.ReadError("synthetic disconnect")

        async def __aiter__(self):
            yield b"{"
            raise httpx.ReadError("synthetic disconnect")

    stream = Broken(b"")
    with pytest.raises(SystemOneTransportError) as caught:
        invoke_client(client_kind, lambda request: httpx.Response(200, stream=stream))
    assert caught.value.delivery_state == "sent_unknown" and caught.value.retryable is False
    assert stream.closed.is_set()


@pytest.mark.parametrize("phase", ("slow_drip", "headers"))
def test_m5_total_deadline_bounds_whole_call_and_closes_stream(client_kind, phase, monkeypatch):
    monkeypatch.setattr(systemone_client, "time", time)

    class Slow(AuditWireStream):
        def __iter__(self):
            for _ in range(100):
                time.sleep(0.01)
                self.reads += 1
                yield b" "

        async def __aiter__(self):
            for _ in range(100):
                await asyncio.sleep(0.01)
                self.reads += 1
                yield b" "

    stream = Slow(b"")

    def sync_handler(request):
        if phase == "headers":
            time.sleep(0.15)
        return httpx.Response(200, stream=stream)

    async def async_handler(request):
        if phase == "headers":
            try:
                await asyncio.sleep(0.15)
            except asyncio.CancelledError:
                await stream.aclose()
                raise
        return httpx.Response(200, stream=stream)

    start = time.monotonic()
    with pytest.raises(SystemOneTransportError) as caught:
        invoke_client(
            client_kind,
            sync_handler if client_kind == "sync" else async_handler,
            options={"timeout": 1.0, "total_timeout": 0.04},
        )
    elapsed = time.monotonic() - start
    assert caught.value.code == "total_timeout"
    assert caught.value.delivery_state == "sent_unknown" and not caught.value.retryable
    assert elapsed < 0.14
    assert stream.closed.wait(0.5)
    assert stream.reads < 10


def test_m5_sync_cancellation_between_tiny_wire_chunks_closes_response():
    event = threading.Event()

    class Cancelled(AuditWireStream):
        def __iter__(self):
            self.reads += 1
            yield b"{"
            event.set()
            self.reads += 1
            yield b"}"
            pytest.fail("Read continued after cancellation")

    stream = Cancelled(b"")
    with pytest.raises(asyncio.CancelledError):
        invoke_client(
            "sync", lambda request: httpx.Response(200, stream=stream), cancel_event=event
        )
    assert stream.reads == 2 and stream.closed.is_set()


def test_m6_stale_multigeneration_completions_cannot_change_current_probe(clock):
    breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=1, clock=clock)
    error = SystemOneHTTPError("http_error", retryable=True)
    original = breaker.acquire()
    breaker.record_failure(error, token=original)
    clock.advance(1)
    first = breaker.acquire()
    assert first is not None
    breaker.record_failure(error, token=first)
    clock.advance(1)
    second = breaker.acquire()
    assert second is not None and second != first and breaker.state == "half_open"
    for stale in (original, first):
        breaker.record_success(token=stale)
        breaker.record_failure(error, token=stale)
        breaker.cancel_probe(token=stale)
        assert breaker.state == "half_open" and breaker.acquire() is None
    breaker.record_success()  # Untagged completion cannot finish an explicit probe.
    assert breaker.state == "half_open"
    breaker.record_success(token=second)
    assert breaker.state == "closed"
    breaker.record_failure(error, token=first)
    assert breaker.state == "closed"


@pytest.mark.parametrize("model", tuple(SYSTEMONE_MODELS))
@pytest.mark.parametrize("invalid", (-1, True, False, 1.5, 1.0))
@pytest.mark.parametrize("position", ("input", "output"))
def test_m7_exported_cost_method_rejects_noninteger_or_negative_counts(model, invalid, position):
    with pytest.raises(ValueError):
        SYSTEMONE_MODELS[model].estimate_cost_nusd(
            invalid if position == "input" else 0, invalid if position == "output" else 0
        )


def test_m8_secure_delete_removes_sensitive_bytes_from_entire_sqlite_image(index):
    marker = "sensitiveauditresidue593831"
    tree = make_tree([(marker, [marker * 50])], report_id="deleted")
    retained = make_tree([("Public", ["needle retained"])], report_id="retained")
    index.index_tree(tree)
    index.index_tree(retained)
    assert index._connection.execute("PRAGMA secure_delete").fetchone()[0] == 1
    assert marker.encode() in index._connection.serialize()
    index.remove_source("report:deleted")
    assert marker.encode() not in index._connection.serialize()
    assert index.search("needle")
    index._connection.execute(
        "INSERT INTO retrieval_fts(retrieval_fts, rank) VALUES('integrity-check', 1)"
    )


def test_h6_logging_guard_installation_is_thread_safe_and_idempotent():
    from concurrent.futures import ThreadPoolExecutor

    loggers = [
        logging.getLogger(name)
        for name in ("httpx", "httpcore", "httpcore.http11", "httpcore.http2")
    ]
    systemone_client._install_log_guard()
    factory = logging.getLogRecordFactory()
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: systemone_client._install_log_guard(), range(32)))
    assert logging.getLogRecordFactory() is factory
    for logger in loggers:
        assert logger.filters.count(systemone_client._TRANSPORT_LOG_GUARD) == 1


@pytest.mark.parametrize("api", ["registry_lock", "legacy_helpers", "unlocked"])
@pytest.mark.parametrize("churn", [0, 2, 100])
def test_logging_guard_private_api_compatibility_preserves_complete_redaction(
    monkeypatch, caplog, api, churn
):
    caplog.set_level(logging.DEBUG)
    names = ("httpx", "httpcore", "httpx.compat.existing", "httpcore.compat.existing")
    loggers = [logging.getLogger(name) for name in names]
    guard = systemone_client._TRANSPORT_LOG_GUARD
    registry_lock = logging._lock

    class ChurningRegistry(dict):
        attempts = 0

        def values(self):
            self.attempts += 1
            if self.attempts <= churn:
                # Invalidate a snapshot after iteration starts, as a concurrent
                # logger registration can do when no registry lock is exposed.
                yield next(iter(super().values()))
                raise RuntimeError("dictionary changed size during iteration")
            yield from super().values()

    registry = ChurningRegistry(logging.Logger.manager.loggerDict)
    with monkeypatch.context() as patch:
        patch.setattr(logging, "_logRecordFactory", logging.LogRecord)
        patch.setattr(logging.Logger.manager, "loggerDict", registry)
        for logger in loggers:
            patch.setattr(logger, "filters", [])
        records = [
            logging.LogRecord(
                logger.name,
                logging.DEBUG,
                __file__,
                1,
                "Authorization=%s body=%s",
                (API_KEY, PRIVATE_STATE),
                (ValueError, ValueError(PRIVATE_ERROR), None),
                sinfo=PRIVATE_INSTRUCTIONS,
            )
            for logger in loggers
        ]
        for record in records:
            record.exc_text = PRIVATE_ERROR
        patch.delattr(logging, "_acquireLock", raising=False)
        patch.delattr(logging, "_releaseLock", raising=False)
        if api != "registry_lock":
            patch.delattr(logging, "_lock")
        if api == "legacy_helpers":
            patch.setattr(logging, "_acquireLock", registry_lock.acquire, raising=False)
            patch.setattr(logging, "_releaseLock", registry_lock.release, raising=False)

        systemone_client._install_log_guard()
        assert registry.attempts <= 3
        factory = logging.getLogRecordFactory()
        attempts = registry.attempts
        systemone_client._install_log_guard()
        assert registry.attempts - attempts <= 3
        assert logging.getLogRecordFactory() is factory
        for logger, record in zip(loggers, records, strict=True):
            assert logger.filters.count(guard) == 1
            logger.handle(record)  # Records created before installation use the filter.
        for name in ("httpx.compat.future", "httpcore.compat.future"):
            record = factory(
                name, logging.DEBUG, __file__, 1, "%s %s", (API_KEY, PRIVATE_STATE), None
            )
            assert record.msg == "http_transport_event" and record.args == ()
            records.append(record)
            caplog.handler.handle(record)  # A direct handler must see only sanitized data.
        assert len(caplog.records) == len(records)
        assert all(record.msg == "http_transport_event" and record.args == () for record in records)
        assert all(
            record.exc_info is record.exc_text is record.stack_info is None for record in records
        )
        assert_no_leak(caplog.text, *(repr(record.__dict__) for record in records))


def test_logging_guard_takes_registry_lock_before_installation_lock(monkeypatch):
    registry_held = []

    @contextmanager
    def registry_lock():
        with logging._lock:
            registry_held.append(True)
            try:
                yield
            finally:
                registry_held.pop()

    @contextmanager
    def installation_lock():
        assert registry_held, "lock inversion could deadlock a logging callback"
        yield

    monkeypatch.setattr(systemone_client, "_logging_registry_lock", registry_lock)
    monkeypatch.setattr(systemone_client, "_LOG_GUARD_LOCK", installation_lock())
    systemone_client._install_log_guard()


@pytest.mark.parametrize(
    "field",
    (
        "problem",
        "observation",
        "approach",
        "summary",
        "highlight",
        "quote",
        "highlight_text",
        "highlightText",
    ),
)
def test_h1_body_fields_are_never_structural_or_user_note_titles(field):
    protected = "expired excerpt must not become a title"
    report = build_report_tree({"sections": [{field: protected}]}, report_id="r")
    assert all(
        protected not in n.title and protected not in n.routing_summary
        for n in report.nodes
        if n.level < 3
    )
    notes = build_notes_tree(
        [{"report_id": "r", field: protected, "note_markdown": "safe commentary"}]
    )
    assert all(n.title == "Note" for n in notes.nodes if n.level >= 2)
    assert protected not in notes.at_level(1)[0].routing_summary


def test_m2_json_escaping_is_included_in_byte_budget():
    with pytest.raises(ValueError, match="input bytes"):
        build_notes_tree([{"note_markdown": "\x00" * (MAX_INPUT_BYTES // 6)}])


@pytest.mark.parametrize("value", (0, -1, True, float("nan"), float("inf"), None))
def test_m5_total_timeout_rejects_invalid_deadlines(value):
    with pytest.raises(SystemOneConfigError, match="invalid_timeout"):
        SystemOneConfig(total_timeout=value)


def test_m5_async_event_is_checked_between_immediately_available_raw_chunks():
    async def run():
        event = asyncio.Event()

        class Cancelled(AuditWireStream):
            async def __aiter__(self):
                self.reads += 1
                yield b"{"
                event.set()
                self.reads += 1
                yield b"}"
                pytest.fail("Read continued after event cancellation")

        stream = Cancelled(b"")
        async with AsyncSystemOneDecisionClient(
            API_KEY,
            transport=httpx.MockTransport(lambda request: httpx.Response(200, stream=stream)),
        ) as client:
            with pytest.raises(asyncio.CancelledError):
                await client.noul("state", {"q": "question"}, cancel_event=event)
        assert stream.reads == 2 and stream.closed.is_set()

    asyncio.run(run())


def test_m9_report_documents_model_boundary_corpus_taxonomy_and_threshold():
    report = (ROOT / "docs/contracts/decision-rag-jev-poc-report.md").read_text()
    for value in (
        "typesafe/jev-1.13",
        "typesafe/jev-1.14.0",
        "RFC §1.1",
        "1:1",
        "binary_score >= 0.5",
        "any returned hit",
        "v7-export-016d7eb3-ysy_fp_q/report.json",
        *REPORT_PATHS[:2],
        "Python 3.12.13 + SQLite 3.42.0",
        "0 warnings",
    ):
        assert value in report
    taxonomy = {
        "exact_term": 6,
        "synonym_paraphrase": 6,
        "cross_section": 4,
        "multi_report": 4,
        "multi_turn_t1": 2,
        "multi_turn_followup": 2,
        "false_lead": 3,
        "no_answer": 3,
    }
    assert sum(taxonomy.values()) == 30 and len(taxonomy) == 8
    for category, count in taxonomy.items():
        assert f"| {category} | {count} |" in report
    # Historical observations remain verbatim; security fixes are not a new benchmark.
    for metric in (
        "92.59%（25/27）",
        "100.00%（27/27）",
        "78,254,442",
        "3,220.93 / 5,199.91",
        "5e497d55c08fa7f15f7c14fbf8149c7e8552c14e26a6ac5d959203af5959cebd",
    ):
        assert metric in report


def test_m9_documented_offline_retention_reproduction_is_executable():
    report = (ROOT / "docs/contracts/decision-rag-jev-poc-report.md").read_text()
    snippet = report.split("python -B - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    exec(compile(snippet, "documented-retention-reproduction", "exec"), {"__name__": "__main__"})


def test_m6_legacy_default_completions_keep_task_local_generations(clock):
    breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=0, clock=clock)
    error = SystemOneHTTPError("http_error", retryable=True)

    async def run():
        admitted, finish = asyncio.Event(), asyncio.Event()

        async def old_request():
            assert breaker.allow_request()
            admitted.set()
            await finish.wait()
            breaker.record_success()
            breaker.record_failure(error)
            breaker.cancel_probe()

        old = asyncio.create_task(old_request())
        await admitted.wait()
        assert breaker.allow_request()
        breaker.record_failure(error)
        assert breaker.allow_request()
        breaker.record_failure(error)
        assert breaker.allow_request() and breaker.state == "half_open"
        finish.set()
        await old
        assert breaker.state == "half_open"
        breaker.record_success()
        assert breaker.state == "closed"

    asyncio.run(run())


def test_m2_node_budget_stops_chunk_materialization_before_unbounded_allocation(monkeypatch):
    from research_workbench.retrieval import tree_builder

    original = tree_builder._chunks
    produced = 0

    def counted_chunks(text, budget):
        nonlocal produced
        for chunk in original(text, budget):
            produced += 1
            assert produced <= MAX_TREE_NODES
            yield chunk

    monkeypatch.setattr(tree_builder, "_chunks", counted_chunks)
    with pytest.raises(ValueError, match="tree nodes"):
        build_report_tree(
            {"sections": [{"text": "x " * (MAX_TREE_NODES + 1)}]}, report_id="r", max_leaf_tokens=1
        )
    assert produced <= MAX_TREE_NODES
