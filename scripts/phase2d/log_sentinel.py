"""Zero-content/zero-secret log sentinel. Findings never contain matched text.

Canary JSON: {"canary-id": "private value", ...}, or
{"canaries": [{"id": "prompt", "value": "private value", "kind": "content"}]}.
Canary values are scanned literally and JSON/URL/hex/base64 encoded. Generic
credential rules complement canaries; arbitrary unknown prose needs a canary.
"""

import base64
import bisect
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import quote

if __package__:
    from . import _common as c
else:
    import _common as c

RULES = {
    "pat_token": r"\bwb_pat_[A-Za-z0-9_.~-]+",
    "bearer_header": r"\bauthorization[\"']?\s*[:=]\s*[\"']?bearer\s+[^\s\"',;}]+",
    "cookie_header": r"\b(?:set-cookie|cookie)[\"']?\s*[:=]\s*[\"']?[^\s\"'{}][^\r\n]*",
    "notes_signature": r"\bx-notes-signature[\"']?\s*[:=]\s*[\"']?(?!<SET|<REDACTED|redacted\b|\*{3})[^\s\"',;}]+",
    "notes_secrets": r"\bWORKBENCH_NOTES_(?:SECRETS_JSON|HMAC_SECRETS)[\"']?\s*[:=]\s*[\"']?(?!<SET|<REDACTED|redacted\b|\*{3})(?:\{\s*[^}\s]|\[\s*[^\]\s]|[A-Za-z0-9_+/.$~=-]+)",
    "named_secret": r"\b(?:OPENCODE_GO_API_KEY|WORKBENCH_(?:SYSTEMONE_API_KEY|ANSWER_LLM_API_KEY|ENGINE_TOKEN|GITHUB_CLIENT_SECRET)|[A-Z_]*(?:API_KEY|ACCESS_TOKEN|HMAC_SECRETS?|CLIENT_SECRET|PASSWORD|SESSION_TOKEN))[\"']?\s*[:=]\s*[\"']?(?!<SET|<REDACTED|redacted\b|\*{3})[A-Za-z0-9_+/.$~=-]+",
    "provider_key": r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|AKIA[A-Z0-9]{16})\b",
    "private_key": r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
}
# Match decoded field names independently of the value's JSON type.
KEY_RULES = {
    "bearer_header": r"(?:proxy-)?authorization",
    "cookie_header": r"(?:set-cookie|cookie)",
    "notes_signature": r"x-notes-signature",
    "notes_secrets": r"WORKBENCH_NOTES_(?:SECRETS_JSON|HMAC_SECRETS)",
    "named_secret": r"(?:OPENCODE_GO_API_KEY|WORKBENCH_(?:SYSTEMONE_API_KEY|ANSWER_LLM_API_KEY|ENGINE_TOKEN|GITHUB_CLIENT_SECRET)|[A-Z_]*(?:API_KEY|ACCESS_TOKEN|HMAC_SECRETS?|CLIENT_SECRET|PASSWORD|SESSION_TOKEN))",
}


def has_secret_value(value):
    if isinstance(value, dict):
        return any(has_secret_value(item) for item in value.values())
    if isinstance(value, list):
        return any(has_secret_value(item) for item in value)
    if isinstance(value, str):
        return bool(value.strip()) and not re.fullmatch(
            r"(?:<REDACTED>|\[REDACTED\]|<SET_IN_PRIVATE_SITE_JSON>|redacted|\*{3,})",
            value.strip(),
            re.I,
        )
    return value is not None


# WORKBENCH_NOTES_SECRETS_FILE is a path; the file's secret values need canaries.
# WORKBENCH_NOTES_PULL_ENABLED (default "0"), WORKBENCH_NOTES_PULL_PROVIDERS_JSON,
# and WORKBENCH_NOTES_PULL_INTERVAL_SECONDS are configuration, not HMAC secrets.
# x-opencode-session is an opaque random UUID and is not a credential.


def canaries(value):
    if isinstance(value, dict) and "canaries" in value:
        result = [(row["id"], row["value"]) for row in value["canaries"]]
    else:
        c.require(isinstance(value, dict), "canary_format")
        result = list(value.items())
    c.require(
        all(isinstance(k, str) and isinstance(v, str) and v for k, v in result),
        "canary_invalid",
    )
    return result


def variants(value):
    raw = value.encode()
    return {
        value,
        json.dumps(value, ensure_ascii=True)[1:-1],
        json.dumps(value, ensure_ascii=False)[1:-1],
        quote(value, safe=""),
        raw.hex(),
        base64.b64encode(raw).decode(),
        base64.urlsafe_b64encode(raw).decode().rstrip("="),
    }


def scan_text(text, canary_values=(), *, file="<memory>"):
    """Return only path, 1-based line, fixed rule, and SHA-256 of canary id."""
    offsets = [i for i, char in enumerate(text) if char == "\n"]
    findings = []
    decoded_headers = []
    safe_file = file
    if any(v in file for _, value in canary_values for v in variants(value)) or any(
        re.search(pattern, file, re.I) for pattern in RULES.values()
    ):
        safe_file = "sha256:" + hashlib.sha256(file.encode()).hexdigest()

    def add(start, rule, identity):
        findings.append(
            {
                "file": safe_file,
                "line": bisect.bisect_left(offsets, start) + 1,
                "rule": rule,
                "canary_id_sha256": hashlib.sha256(identity.encode()).hexdigest()[:16],
            }
        )

    for identity, value in canary_values:
        for variant in variants(value):
            start = 0
            while (start := text.find(variant, start)) >= 0:
                add(start, "canary", identity)
                start += len(variant)

    def decoded(document, offset):
        try:
            json.loads(document)
        except (ValueError, RecursionError):
            return
        # Enumerate string tokens at every nesting level, including object keys.
        # Their source offsets remain accurate even for duplicate keys/values or
        # decoded strings containing newlines. Never rescan decoded line numbers.
        token = r'"(?:[^"\\]|\\.)*"'
        for match in re.finditer(token, document):
            value = json.loads(match[0])
            for identity, canary in canary_values:
                if any(variant in value for variant in variants(canary)):
                    add(offset + match.start(), "canary", identity)
            for rule, pattern in RULES.items():
                if re.search(pattern, value, re.I):
                    add(offset + match.start(), rule, rule)
        # Decode each entry's complete value, including nested containers. The
        # token walk visits every depth and preserves duplicate key positions.
        # Source offsets, never decoded string newlines, determine line numbers.
        # Preserve all values even when a logged object repeats a key.
        decoder = json.JSONDecoder(
            object_pairs_hook=lambda pairs: [value for _, value in pairs]
        )
        separator = re.compile(r"\s*:\s*")
        for match in re.finditer(token, document):
            colon = separator.match(document, match.end())
            if colon is None:
                continue
            key = json.loads(match[0])
            rules = [
                rule
                for rule, pattern in KEY_RULES.items()
                if re.fullmatch(pattern, key, re.I)
            ]
            if not rules:
                continue
            value, _ = decoder.raw_decode(document, colon.end())
            decoded_headers.append((offset + match.start(), offset + colon.end()))
            if has_secret_value(value):
                for rule in rules:
                    add(offset + match.start(), rule, rule)

    decoded(text, 0)
    offset = 0
    for line in text.splitlines(keepends=True):
        if line.strip():
            decoded(line, offset)
        offset += len(line)
    for rule, pattern in RULES.items():
        for match in re.finditer(pattern, text, re.I):
            # Structured fields use decoded value semantics, so empty containers
            # and containers containing only redaction markers remain clean.
            if rule in KEY_RULES and any(
                start <= match.start() < end for start, end in decoded_headers
            ):
                continue
            add(match.start(), rule, rule)
    unique = {tuple(item.values()): item for item in findings}
    return sorted(
        unique.values(),
        key=lambda item: (
            item["file"],
            item["line"],
            item["rule"],
            item["canary_id_sha256"],
        ),
    )


def scan(logs, canary_values=()):
    findings = []
    checked = 0
    for value in logs:
        file = Path(value)
        findings.extend(
            scan_text(
                c.read_log_text(file),
                canary_values,
                file=str(file),
            )
        )
        checked += 1
    return {
        "ok": not findings,
        "files_scanned": checked,
        "finding_count": len(findings),
        "findings": findings,
        "errors": [],
    }


def self_test():
    values = [
        ("prompt", "SYNTHETIC-private-prompt-7319"),
        ("secret", "SYNTHETIC-secret-28374"),
    ]
    planted = "\n".join(
        [
            values[0][1],
            "Authorization: Bearer synthetic-credential",
            "Cookie: session=synthetic-cookie",
            "wb_pat_synthetic-only",
            "WORKBENCH_ENGINE_TOKEN=synthetic-token-only",
            base64.b64encode(values[1][1].encode()).decode(),
        ]
    )
    with tempfile.TemporaryDirectory(prefix="sentinel-self-test-") as directory:
        root = Path(directory)
        clean, dirty = root / "clean.log", root / "dirty.log"
        c.atomic(clean, b"2026-01-01T00:00:00Z INFO runtime_event\n")
        c.atomic(dirty, planted.encode())
        good, bad = scan([clean], values), scan([dirty], values)
        c.require(
            good["ok"]
            and not bad["ok"]
            and len({r["line"] for r in bad["findings"]}) == 6,
            "self_test_detection",
        )
        c.require(
            all(value not in json.dumps(bad) for _, value in values), "self_test_echo"
        )
    return {
        "ok": True,
        "self_test": "passed",
        "intentional_leaks_detected": 6,
        "errors": [],
    }


def main(argv=None):
    os.umask(0o077)
    try:
        parser = c.Parser(description=__doc__)
        parser.add_argument("--logs", nargs="+", action="append", type=Path)
        parser.add_argument("--canary-file", type=Path)
        parser.add_argument("--receipt", type=Path)
        parser.add_argument("--self-test", action="store_true")
        args = parser.parse_args(argv)
        if args.self_test:
            receipt = self_test()
        else:
            c.require(args.logs and args.canary_file, "logs_and_canaries_required")
            c.mode(args.canary_file, 0o600)
            logs = [p for group in args.logs for p in group]
            if args.receipt:
                c.separate(args.receipt, args.canary_file, *logs)
            receipt = scan(logs, canaries(c.read_json(args.canary_file)))
        return c.emit(receipt, args.receipt)
    except Exception as exc:
        return c.emit({"ok": False, "findings": [], "errors": [c.failure(exc)]})


if __name__ == "__main__":
    raise SystemExit(main())
