"""Private text in library messages or exceptions cannot reach production logs."""

import io
import json
import logging
import logging.config

import pytest

from research_workbench.logging import MetadataOnlyFormatter


def test_metadata_only_formatter_discards_oauth_urls_private_bodies_and_tracebacks():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(MetadataOnlyFormatter())
    logger = logging.Logger("controlled-secret-check")
    logger.addHandler(handler)
    logger.info("HTTP Request GET /auth/github/callback?code=%s", "PRIVATE_AUTH_CODE")
    logger.info("research=%s query=%s cookie=%s", "PRIVATE_NAME", "PRIVATE_BODY", "PRIVATE_COOKIE")
    try:
        raise RuntimeError("PRIVATE_EXCEPTION_BODY")
    except RuntimeError:
        logger.exception("untrusted diagnostic PRIVATE_DIAGNOSTIC")
    result = stream.getvalue()
    assert "runtime_event" in result
    assert "PRIVATE_" not in result
    assert "Traceback" not in result
    assert "callback" not in result


@pytest.mark.parametrize("model", ["deepseek-v4.1-flash", "glm-5.3"])
def test_answer_diagnostics_allow_only_safe_scalars_and_never_exception_contents(model):
    logger = logging.Logger("diagnostic-secret-check")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(MetadataOnlyFormatter())
    logger.addHandler(handler)
    secret = "sk-secret-test-999"
    private = (
        "Bearer fake-token prompt-private reasoning-private https://example.test?key=" + secret
    )
    safe = dict(
        turn_id="11111111-1111-4111-8111-111111111111",
        call_id="22222222-2222-4222-8222-222222222222",
        stage="answer",
        model=model,
        http_status=200,
        finish_reason="length",
        elapsed_ms=45000,
        input_tokens=10,
        output_tokens=2048,
        reasoning_tokens=2048,
        error_code="truncated_empty_answer",
        error_kind="truncated_empty_answer",
    )
    try:
        raise RuntimeError(private)
    except RuntimeError:
        logger.exception(
            "answer_llm_request",
            extra=dict(
                safe,
                prompt=private,
                reasoning_content=private,
                headers={"Authorization": private},
                request=private,
            ),
        )
    result = stream.getvalue()
    assert json.loads(result.partition("answer_llm_request ")[2]) == safe
    assert all(
        value not in result
        for value in (
            secret,
            "Bearer",
            "prompt-private",
            "reasoning-private",
            "https://",
            "Traceback",
        )
    )
    for key in safe:
        record = logging.LogRecord("unsafe", logging.INFO, "", 1, "answer_llm_request", (), None)
        setattr(record, key, private)
        assert private not in MetadataOnlyFormatter().format(record)
    record = logging.LogRecord("unsafe", logging.ERROR, "", 1, private, (), None)
    record.output_tokens = {"body": private}
    record.http_status = True
    record.finish_reason = [private]
    assert private not in MetadataOnlyFormatter().format(record)
