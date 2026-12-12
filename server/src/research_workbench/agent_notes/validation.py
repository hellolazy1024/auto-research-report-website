"""Bounded, non-coercing validation for the frozen Notes v1 wire contract."""

import calendar
import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import urlsplit
from uuid import uuid4

from starlette.responses import JSONResponse

from ..agent_storage.note_targets import sanitize_report_target

MAX_BATCH_BYTES = 1_048_576
MAX_EVENT_BYTES = 131_072
MAX_SAFE_INTEGER = 9_007_199_254_740_991
SOURCE_APP = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
UUID_PATTERN = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
MESSAGES = {
    "invalid_request": "Invalid request.",
    "validation_failed": "Request does not satisfy the notes contract.",
    "payload_too_large": "Payload exceeds the size limit.",
    "identity_unbound": "Identity is not bound to this integration.",
    "unauthenticated": "Authentication required.",
    "auth_required": "Authentication required.",
    "authentication_required": "Authentication required.",
    "invalid_signature": "Invalid integration signature.",
    "timestamp_out_of_window": "Timestamp is outside the allowed window.",
    "authz_stale": "Authentication authorization is stale.",
    "forbidden": "Operation is forbidden.",
    "read_only_account": "This account can read but cannot change notes.",
    "scope_denied": "Required scope is missing.",
    "origin_rejected": "Origin is not allowed.",
    "csrf_invalid": "Invalid CSRF token.",
    "csrf_failed": "Invalid CSRF token.",
    "not_found": "Note or source not found.",
    "replay_detected": "Nonce has already been used.",
    "idempotency_conflict": "Idempotency key has different request content.",
    "version_conflict": "Version has different note content.",
    "note_limit_reached": "Maximum 1000 active notes reached. Delete a note before creating another.",
    "source_deleted": "Source was permanently deleted.",
    "report_archived": "Archived reports only accept note text without a highlight.",
    "cursor_expired": "Cursor is unavailable or expired.",
    "rate_limited": "Rate limit exceeded.",
    "storage_unavailable": "Storage is unavailable.",
    "state_conflict": "The requested state transition is unavailable.",
}
RESPONSE_HEADERS = {"Cache-Control": "no-store", "Vary": "Cookie, Authorization"}


class NotesError(ValueError):
    """Only server-selected codes and messages may cross the HTTP boundary."""

    def __init__(self, status_code, code, *, retry_after: int | None = None):
        self.status_code = self.status = status_code
        self.retry_after = retry_after
        self.code = code if code in MESSAGES else "storage_unavailable"
        super().__init__(MESSAGES[self.code])

    def response(self):
        headers = dict(RESPONSE_HEADERS)
        if self.status_code == 429:
            headers["Retry-After"] = (
                str(max(1, int(self.retry_after))) if self.retry_after is not None else "60"
            )
        return JSONResponse(
            {"error": {"code": self.code, "message": str(self), "requestId": str(uuid4())}},
            status_code=self.status_code,
            headers=headers,
        )


class NoteValidationError(NotesError):
    def __init__(self):
        super().__init__(422, "validation_failed")


def require(condition):
    if not condition:
        raise NoteValidationError()


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise NotesError(400, "invalid_request")
        result[key] = value
    return result


def _constant(_):
    raise NotesError(400, "invalid_request")


def _integer_token(token):
    # Decimal retains negative zero and oversized numbers without coercing a raw
    # float/exponent into an integer (or hitting Python's int digit limit).
    if re.fullmatch(r"(?:0|[1-9][0-9]*)", token) and len(token) <= 16:
        return int(token)
    return Decimal(token)


def parse_strict_json_bytes(raw_bytes):
    """Reject duplicate decoded keys at every depth and all non-RFC-8259 syntax."""
    try:
        text = bytes(raw_bytes).decode("utf-8", errors="strict")
        value = json.loads(
            text,
            object_pairs_hook=_pairs,
            parse_int=_integer_token,
            parse_float=Decimal,
            parse_constant=_constant,
        )

        def depth(item, level=0):
            if isinstance(item, (dict, list)):
                if level >= 32:
                    raise NotesError(400, "invalid_request")
                for child in item.values() if isinstance(item, dict) else item:
                    depth(child, level + 1)

        depth(value)
        return value
    except (ValueError, TypeError, UnicodeError, RecursionError, ArithmeticError):
        raise NotesError(400, "invalid_request") from None


def json_bytes(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def fields(value, allowed, required=()):
    require(isinstance(value, dict) and set(required) <= value.keys() <= set(allowed))


def string(value, minimum=0, maximum=MAX_EVENT_BYTES):
    require(isinstance(value, str) and minimum <= len(value) <= maximum)
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise NoteValidationError() from None
    return value


def integer(value, minimum=1, maximum=MAX_SAFE_INTEGER):
    require(type(value) is int and minimum <= value <= maximum)
    return value


def uuid_value(value):
    require(isinstance(value, str) and UUID_PATTERN.fullmatch(value) is not None)
    return value.lower()


def source_app(value):
    require(isinstance(value, str) and SOURCE_APP.fullmatch(value) is not None)
    return value


def external_note_id(value):
    string(value, 1, 200)
    require(value not in {".", ".."} and re.search(r"[/\\\x00-\x1f\x7f-\x9f]", value) is None)
    return value


def datetime_parts(value):
    """Compare full RFC 3339 fractional precision, without float rounding."""
    string(value)
    match = re.fullmatch(
        r"([0-9]{4})-([0-9]{2})-([0-9]{2})[Tt]([0-9]{2}):([0-9]{2}):([0-9]{2})"
        r"(?:\.([0-9]+))?(?:[Zz]|([+-])([0-9]{2}):([0-9]{2}))",
        value,
    )
    require(match is not None)
    year, month, day, hour, minute, second = map(int, match.groups()[:6])
    oh, om = int(match[9] or 0), int(match[10] or 0)
    require(1 <= month <= 12 and hour <= 23 and minute <= 59 and second <= 59)
    require(1 <= day <= calendar.monthrange(year, month)[1] and oh <= 23 and om <= 59)
    base = datetime(year or 400, month, day, hour, minute, second, tzinfo=timezone.utc)
    seconds = calendar.timegm(base.timetuple()) - (146097 * 86400 if year == 0 else 0)
    seconds -= (oh * 3600 + om * 60) * (-1 if match[8] == "-" else 1)
    return seconds, (match[7] or "").rstrip("0")


def datetime_seconds(value):
    seconds, fraction = datetime_parts(value)
    return seconds + (float("0." + fraction) if fraction else 0)


def iso_time(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")


def http_url(value):
    string(value, 1, 2048)
    require(re.fullmatch(r"https?://[^/?#@]+(?:[/?#].*)?", value) is not None)
    require(re.search(r"[^\x21-\x7e]|[\\<>\"{}|^`]|%(?![0-9a-fA-F]{2})", value) is None)
    try:
        parsed = urlsplit(value)
        require(parsed.scheme in {"http", "https"} and bool(parsed.hostname))
        require(parsed.username is None and parsed.password is None)
        require(parsed.port is None or 0 <= parsed.port <= 65535)
        # Brackets are reserved for IP literals, never path/query characters.
        require(not re.search(r"[\[\]]", parsed.path + parsed.query + parsed.fragment))
        host = parsed.hostname
        require(not re.search(r"[\s%/?#@]", host))
    except ValueError:
        raise NoteValidationError() from None
    return value


def validate_identity(identity):
    require(isinstance(identity, dict))
    kind = identity.get("kind")
    if kind in ("workbench_user_id", "github_id"):
        fields(identity, ("kind", "value"), ("kind", "value"))
        value = (
            uuid_value(identity["value"])
            if kind == "workbench_user_id"
            else integer(identity["value"])
        )
        return {"kind": kind, "value": value}
    fields(
        identity, ("kind", "provider", "external_user_id"), ("kind", "provider", "external_user_id")
    )
    require(kind == "external_binding")
    source_app(identity["provider"])
    string(identity["external_user_id"], 1, 200)
    return dict(identity)


def validate_target(target):
    if isinstance(target, dict) and "fileId" in target:
        from ..local_files.notes import validate_target as validate_file_target

        return validate_file_target(target)
    fields(
        target,
        (
            "reportId",
            "reportVersion",
            "sectionId",
            "anchor",
            "dailyReportId",
            "url",
            "canonicalArxivId",
            "title",
            "selectors",
        ),
    )
    for key, size in (
        ("reportVersion", 200),
        ("sectionId", 300),
        ("anchor", 1000),
        ("dailyReportId", 300),
        ("title", 500),
    ):
        if key in target:
            string(target[key], 1, size)
    if "reportId" in target:
        fields(
            target,
            ("reportId", "reportVersion", "sectionId", "anchor", "title"),
            ("reportId", "sectionId", "anchor"),
        )
        target["reportId"] = uuid_value(target["reportId"])
    elif "dailyReportId" in target:
        fields(target, ("dailyReportId", "anchor", "title"), ("dailyReportId", "anchor"))
    else:
        fields(
            target, ("url", "canonicalArxivId", "title", "selectors"), ("url", "title", "selectors")
        )
        http_url(target["url"])
        if "canonicalArxivId" in target:
            string(target["canonicalArxivId"], 1, 100)
            require(
                re.fullmatch(
                    r"(?:[0-9]{4}\.[0-9]{4,5}|[a-z-]+(?:\.[a-zA-Z-]+)?/[0-9]{7})",
                    target["canonicalArxivId"],
                )
                is not None
            )
        selectors = target["selectors"]
        require(isinstance(selectors, list) and 1 <= len(selectors) <= 2)
        seen = set()
        for selector in selectors:
            require(isinstance(selector, dict))
            kind = selector.get("type")
            require(isinstance(kind, str) and kind not in seen)
            seen.add(kind)
            if kind == "TextQuoteSelector":
                fields(selector, ("type", "exact", "prefix", "suffix"), ("type", "exact"))
                string(selector["exact"], 1, 20000)
                for key in ("prefix", "suffix"):
                    if key in selector:
                        string(selector[key], 0, 512)
            else:
                fields(selector, ("type", "start", "end"), ("type", "start", "end"))
                require(kind == "TextPositionSelector")
                require(integer(selector["end"]) > integer(selector["start"], 0))
    return sanitize_report_target(target)


def validate_note_event(event):
    required = (
        "externalNoteId",
        "sourceApp",
        "version",
        "operation",
        "visibility",
        "createdAt",
        "updatedAt",
    )
    fields(
        event,
        (
            *required,
            "projectId",
            "target",
            "highlightText",
            "noteMarkdown",
            "tags",
            "color",
            "deletedAt",
        ),
        required,
    )
    external_note_id(event["externalNoteId"])
    source_app(event["sourceApp"])
    integer(event["version"])
    require(event["operation"] in ("upsert", "delete") and event["visibility"] == "private")
    event = dict(event)
    if "projectId" in event:
        event["projectId"] = uuid_value(event["projectId"])
    created, updated = datetime_parts(event["createdAt"]), datetime_parts(event["updatedAt"])
    require(created <= updated)
    if "target" in event:
        require(isinstance(event["target"], dict))
        event["target"] = validate_target(dict(event["target"]))
    for key, maximum in (("highlightText", 20000), ("noteMarkdown", 50000)):
        if key in event:
            string(event[key], 0, maximum)
    if "tags" in event:
        require(isinstance(event["tags"], list) and len(event["tags"]) <= 32)
        for tag in event["tags"]:
            string(tag, 1, 64)
        require(len(set(event["tags"])) == len(event["tags"]))
    if "color" in event:
        require(event["color"] in ("yellow", "green", "blue", "pink", "purple", "none"))
    if event.get("deletedAt") is not None:
        datetime_parts(event["deletedAt"])
    if event["operation"] == "upsert":
        require({"target", "highlightText", "noteMarkdown", "tags", "color"} <= event.keys())
        require(event.get("deletedAt") is None)
        # ECMAScript trim includes BOM and excludes Python's extra C0 separators.
        whitespace = "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
        require(
            bool(
                event["highlightText"].strip(whitespace) or event["noteMarkdown"].strip(whitespace)
            )
        )
    else:
        require(isinstance(event.get("deletedAt"), str))
        require(datetime_parts(event["deletedAt"]) >= created)
    if len(json_bytes(event)) > MAX_EVENT_BYTES:
        raise NotesError(413, "payload_too_large")
    return event


def validate_batch(payload):
    fields(
        payload, ("schemaVersion", "identity", "events"), ("schemaVersion", "identity", "events")
    )
    require(integer(payload["schemaVersion"]) == 1)
    require(isinstance(payload["events"], list) and 1 <= len(payload["events"]) <= 100)
    # Size precedes full schema validation, including unknown string fields.
    for event in payload["events"]:
        try:
            encoded = json.dumps(
                event, ensure_ascii=False, separators=(",", ":"), default=lambda v: float(v)
            )
            if len(encoded.encode("utf-8")) > MAX_EVENT_BYTES:
                raise NotesError(413, "payload_too_large")
        except (UnicodeError, TypeError, OverflowError):
            raise NoteValidationError() from None
    return {
        "schemaVersion": 1,
        "identity": validate_identity(payload["identity"]),
        "events": [validate_note_event(event) for event in payload["events"]],
    }
