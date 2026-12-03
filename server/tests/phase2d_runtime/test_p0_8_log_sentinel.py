"""Production formatter and log boundary regressions with synthetic canaries only."""

import base64
import io
import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server/src"))

from scripts.phase2d import _common as c  # noqa: E402
from scripts.phase2d import log_sentinel as sentinel  # noqa: E402

from research_workbench.logging import MetadataOnlyFormatter  # noqa: E402

CANARIES = {
    "prompt": "SYNTHETIC-private-prompt-8317",
    "response": "SYNTHETIC-private-response-7328",
    "note_body": "SYNTHETIC-note-body-6372",
    "note_highlight": "SYNTHETIC-note-highlight-8362",
    "memory": "SYNTHETIC-memory-body-7236",
    "report_title": "SYNTHETIC-report-title-9362",
    "report_excerpt": "SYNTHETIC-report-excerpt-9373",
    "api_key": "sk-SYNTHETIC-ONLY-42738",
    "pat": "wb_pat_SYNTHETIC-ONLY-28374",
    "cookie": "SYNTHETIC-session-cookie-83727",
    "hmac": "SYNTHETIC-HMAC-secret-62523",
}


def test_real_formatter_discards_headers_prompts_models_notes_and_tracebacks(tmp_path):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(MetadataOnlyFormatter())
    logger = logging.getLogger("phase2d.synthetic")
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    try:
        logger.info(
            "Authorization: Bearer %s Cookie: session=%s", CANARIES["pat"], CANARIES["cookie"]
        )
        logger.info("POST /api/notes Authorization: %s", CANARIES["pat"])
        for prefix, message in (
            ("model request", CANARIES["prompt"] + CANARIES["response"] + CANARIES["api_key"]),
            ("notes pull", CANARIES["note_body"] + CANARIES["note_highlight"] + CANARIES["hmac"]),
            (
                "memory/report",
                CANARIES["memory"] + CANARIES["report_title"] + CANARIES["report_excerpt"],
            ),
        ):
            try:
                raise RuntimeError(prefix + message)
            except RuntimeError:
                logger.exception("Workbench request failed (%s)", message)
        for name in ("uvicorn.error", "uvicorn.access", "httpx", "supervisor.stderr"):
            record = logging.LogRecord(
                name, logging.ERROR, __file__, 1, "private %s", (list(CANARIES.values()),), None
            )
            handler.handle(record)
        log = tmp_path / "api.log"
        c.atomic(log, stream.getvalue().encode())
        result = sentinel.scan([log], list(CANARIES.items()))
        assert result["ok"] and result["finding_count"] == 0
        assert "request_failed" in log.read_text()
        assert not any(value in log.read_text() for value in CANARIES.values())
    finally:
        logger.handlers.clear()
        handler.close()
        stream.close()


@pytest.mark.parametrize("key", list(CANARIES))
def test_every_planted_private_value_detected_without_echo(key):
    result = sentinel.scan_text("safe line\n" + CANARIES[key], list(CANARIES.items()))
    assert result and result[0]["line"] == 2
    assert all(set(r) == {"file", "line", "rule", "canary_id_sha256"} for r in result)
    assert not any(value in json.dumps(result) for value in CANARIES.values())


@pytest.mark.parametrize(
    "line,rule",
    [
        ("OPENCODE_GO_API_KEY=synthetic-123456789", "named_secret"),
        ('{"WORKBENCH_SYSTEMONE_API_KEY":"synthetic-123456789"}', "named_secret"),
        ("WORKBENCH_ANSWER_LLM_API_KEY=synthetic-123456789", "named_secret"),
        ("WORKBENCH_ENGINE_TOKEN=synthetic-123456789", "named_secret"),
        ("WORKBENCH_GITHUB_CLIENT_SECRET=synthetic-123456789", "named_secret"),
        ("Authorization: Bearer synthetic-bearer", "bearer_header"),
        ("Cookie: session=synthetic-session", "cookie_header"),
        ("Set-Cookie: session=synthetic-session; HttpOnly", "cookie_header"),
        ('{"Authorization":"Bearer synthetic-bearer"}', "bearer_header"),
        ("wb_pat_synthetic-test-only", "pat_token"),
        ("HMAC_SECRET=synthetic-hmac-test", "named_secret"),
        ("WORKBENCH_NOTES_HMAC_SECRETS=synthetic-hmac-test", "named_secret"),
        ('WORKBENCH_NOTES_SECRETS_JSON={"key":"synthetic-secret"}', "notes_secrets"),
        ('WORKBENCH_NOTES_HMAC_SECRETS={"key":"synthetic-secret"}', "notes_secrets"),
        (
            json.dumps({"WORKBENCH_NOTES_SECRETS_JSON": json.dumps({"key": "synthetic-secret"})}),
            "notes_secrets",
        ),
        (
            json.dumps({"WORKBENCH_NOTES_SECRETS_JSON": {"key": "synthetic-secret"}}),
            "notes_secrets",
        ),
        ("X-Notes-Signature: synthetic-hmac-signature", "notes_signature"),
        ('{"X-Notes-Signature":"sha256=synthetic-signature"}', "notes_signature"),
    ],
)
def test_generic_credential_rules(line, rule):
    assert rule in {r["rule"] for r in sentinel.scan_text(line)}


def test_session_uuid_notes_configuration_and_redacted_placeholders_are_safe():
    for value in (
        "x-opencode-session: 11111111-1111-4111-8111-111111111111",
        '{"x-opencode-session":"11111111-1111-4111-8111-111111111111"}',
        "WORKBENCH_NOTES_SECRETS_FILE=/private/notes.json",
        'WORKBENCH_NOTES_PULL_ENABLED="0"',
        "WORKBENCH_NOTES_PULL_PROVIDERS_JSON=[]",
        "WORKBENCH_NOTES_PULL_INTERVAL_SECONDS=60",
        "WORKBENCH_NOTES_SECRETS_JSON=<SET_IN_PRIVATE_SITE_JSON>",
        "WORKBENCH_NOTES_HMAC_SECRETS=<REDACTED>",
        "OPENCODE_GO_API_KEY=<REDACTED>",
        "X-Notes-Signature: <REDACTED>",
    ):
        assert not sentinel.scan_text(value)


def test_notes_secrets_and_signatures_never_appear_in_findings():
    text = json.dumps(
        {
            "WORKBENCH_NOTES_SECRETS_JSON": {"source": CANARIES["hmac"]},
            "WORKBENCH_NOTES_HMAC_SECRETS": {"source": CANARIES["hmac"]},
            "OPENCODE_GO_API_KEY": CANARIES["api_key"],
            "X-Notes-Signature": CANARIES["hmac"],
        },
        indent=2,
    )
    result = sentinel.scan_text(text)
    assert {row["rule"] for row in result} >= {"notes_secrets", "notes_signature", "named_secret"}
    assert not any(value in json.dumps(result) for value in CANARIES.values())


def test_encoded_canaries_and_multiline_structured_health():
    text = CANARIES["hmac"]
    for encoded in (text.encode().hex(), base64.b64encode(text.encode()).decode()):
        assert sentinel.scan_text(encoded, list(CANARIES.items()))
    value = "private\n多行\tcontent"
    assert sentinel.scan_text(json.dumps({"health": value}), [("multiline", value)])
    payload = json.dumps({"status": "ok", "Authorization": "Bearer\tsynthetic-token"}, indent=2)
    result = sentinel.scan_text(payload)
    assert any(r["rule"] == "bearer_header" and r["line"] == 3 for r in result)


def test_cli_detects_leaks_but_never_echoes(tmp_path):
    canary = tmp_path / "canaries.json"
    c.write_json(canary, CANARIES)
    logs = tmp_path / "supervisor.out.log"
    c.atomic(logs, ("\n".join(CANARIES.values())).encode())
    receipt = tmp_path / "scan.json"
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/phase2d/log_sentinel.py"),
            "--logs",
            str(logs),
            "--canary-file",
            str(canary),
            "--receipt",
            str(receipt),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert len({r["line"] for r in payload["findings"]}) == len(CANARIES)
    assert all(
        value not in result.stdout + result.stderr + receipt.read_text()
        for value in CANARIES.values()
    )
    assert receipt.stat().st_mode & 0o777 == 0o600
    c.atomic(logs, b"INFO runtime_event\nINFO spawned: workbenchapi with pid 123\n")
    assert sentinel.scan([logs], list(CANARIES.items()))["ok"]


def test_clean_health_selftest_bad_inputs_and_path_redaction(tmp_path):
    assert not sentinel.scan_text('{"status":"ok","workers":{"agent":{"status":"disabled"}}}')
    assert sentinel.self_test()["ok"]
    result = sentinel.scan_text(
        CANARIES["prompt"], list(CANARIES.items()), file="/tmp/" + CANARIES["prompt"]
    )
    assert result[0]["file"].startswith("sha256:")
    with pytest.raises(c.Refused):
        sentinel.scan([tmp_path / "missing"])
    outside = tmp_path / "outside"
    outside.write_text("clean")
    link = tmp_path / "link"
    link.symlink_to(outside)
    with pytest.raises(c.Refused):
        sentinel.scan([link])


@pytest.mark.parametrize(
    "key,rule",
    [
        ("WORKBENCH_NOTES_SECRETS_JSON", "notes_secrets"),
        ("WORKBENCH_NOTES_HMAC_SECRETS", "notes_secrets"),
        ("OPENCODE_GO_API_KEY", "named_secret"),
        ("WORKBENCH_SYSTEMONE_API_KEY", "named_secret"),
        ("WORKBENCH_ANSWER_LLM_API_KEY", "named_secret"),
        ("WORKBENCH_ENGINE_TOKEN", "named_secret"),
        ("WORKBENCH_GITHUB_CLIENT_SECRET", "named_secret"),
        ("Authorization", "bearer_header"),
        ("Proxy-Authorization", "bearer_header"),
        ("Cookie", "cookie_header"),
        ("Set-Cookie", "cookie_header"),
        ("X-Notes-Signature", "notes_signature"),
    ],
)
@pytest.mark.parametrize("jsonl", [False, True])
@pytest.mark.parametrize(
    "value",
    [
        {"ext": {"k1": "0123456789abcdef"}},
        ["0123456789abcdef"],
        {},
        [],
        "<REDACTED>",
        "[REDACTED]",
        {"key": "<REDACTED>"},
        ["<SET_IN_PRIVATE_SITE_JSON>"],
    ],
)
def test_decoded_secret_fields_preserve_lines_and_redactions(key, rule, jsonl, value):
    escaped = "\\u%04x" % ord(key[0]) + key[1:]
    entry = ' {"' + escaped + '": ' + json.dumps(value) + "}"
    document = '{"ok":true}\n' + entry if jsonl else "[\n" + entry + "\n]"
    findings = sentinel.scan_text(document)
    if value in ({"ext": {"k1": "0123456789abcdef"}}, ["0123456789abcdef"]):
        assert (2, rule) in {(row["line"], row["rule"]) for row in findings}
        assert all(row["line"] == 2 for row in findings)
        assert all(set(row) == {"file", "line", "rule", "canary_id_sha256"} for row in findings)
        assert "0123456789abcdef" not in json.dumps(findings)
    else:
        assert findings == []


def test_nested_container_keeps_duplicate_leaves_and_scans_canaries():
    value = "0123456789abcdef"
    payload = (
        '{"ok":true}\n{"WORKBENCH_\\u004eOTES_SECRETS_JSON": '
        '{"ext":"' + value + '","ext":"<REDACTED>"}}'
    )
    findings = sentinel.scan_text(payload, [("nested", value)])
    assert {(row["line"], row["rule"]) for row in findings} == {
        (2, "notes_secrets"),
        (2, "canary"),
    }
    assert value not in json.dumps(findings)
