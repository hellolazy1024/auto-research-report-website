"""Bounded server-only HTTP client for T04's frozen internal execution v1."""

import hashlib
import json
import math
import re
from contextlib import contextmanager
from time import monotonic
from uuid import UUID

import httpx

from ..engine_protocol import EXECUTION_STATUSES, MAX_ARTIFACT_BYTES, EngineConfig

MIMES = {"html": "text/html", "json": "application/json", "pdf": "application/pdf"}
STATUS_KEYS = {
    "protocolVersion",
    "executionId",
    "requestDigest",
    "generationConfig",
    "status",
    "started",
    "stage",
    "createdAt",
    "updatedAt",
    "startedAt",
    "finishedAt",
    "revision",
    "cancelRequested",
    "errorCode",
    "artifacts",
}
HEX = re.compile(r"[0-9a-f]{64}")
TERMINAL = {"complete", "failed", "cancelled", "cleared"}
SAFE_REJECTIONS = {"configuration_changed", "execution_expired"}
SAFE_FAILURES = {
    "site_budget_exhausted",
    "generation_failed",
    "interrupted",
    "configuration_changed",
    "execution_expired",
    "cancelled",
}


class EngineError(Exception):
    """Only a fixed category, never HTTP URLs, tokens, bodies or exception text."""

    def __init__(self, code="engine_unavailable"):
        super().__init__(code)
        self.code = code


class EngineRejected(EngineError):
    """Authenticated v1 proof that an unknown submission never started."""


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _decode(content):
    def invalid_constant(value):
        raise ValueError("Nonfinite JSON")

    try:
        return json.loads(content.decode("utf-8"), parse_constant=invalid_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise EngineError("engine_protocol_error") from None


def _content_type(value, fmt):
    if not isinstance(value, str):
        return False
    parts = [part.strip().lower() for part in value.split(";")]
    return parts[0] == MIMES[fmt] and (
        len(parts) == 1
        or fmt in {"html", "json"}
        and len(parts) == 2
        and parts[1] in {"charset=utf-8", 'charset="utf-8"'}
    )


def validate_snapshot(value, execution_id, digest, generation_config):
    if not isinstance(value, dict) or set(value) != STATUS_KEYS:
        raise EngineError("engine_protocol_error")
    if (
        type(value["protocolVersion"]) is not int
        or value["protocolVersion"] != 1
        or value["executionId"] != execution_id
        or value["requestDigest"] != digest
        or not isinstance(value["status"], str)
        or value["status"] not in EXECUTION_STATUSES
        or type(value["revision"]) is not int
        or value["revision"] < 1
        or type(value["started"]) is not bool
        or type(value["cancelRequested"]) is not bool
    ):
        raise EngineError("engine_protocol_error")
    # A cancellation tombstone for a never-seen ID cannot know the original config.
    unknown_cancel = (
        value["status"] in {"cancelled", "cleared"}
        and not value["started"]
        and value["cancelRequested"]
        and value["errorCode"] == "cancelled"
    )
    config_value = value["generationConfig"]
    cancellation_config = (
        config_value is None or isinstance(config_value, str) and 1 <= len(config_value) <= 128
    )
    if config_value != generation_config and not (unknown_cancel and cancellation_config):
        raise EngineError("engine_protocol_error")
    for key in ("createdAt", "updatedAt"):
        if not _finite(value[key]):
            raise EngineError("engine_protocol_error")
    for key in ("startedAt", "finishedAt"):
        if value[key] is not None and not _finite(value[key]):
            raise EngineError("engine_protocol_error")
    if value["updatedAt"] < value["createdAt"]:
        raise EngineError("engine_protocol_error")
    for key in ("startedAt", "finishedAt"):
        if value[key] is not None and not value["createdAt"] <= value[key] <= value["updatedAt"]:
            raise EngineError("engine_protocol_error")
    if value["started"] != (value["startedAt"] is not None):
        raise EngineError("engine_protocol_error")
    if value["status"] in TERMINAL and value["finishedAt"] is None:
        raise EngineError("engine_protocol_error")
    if value["status"] not in TERMINAL and value["finishedAt"] is not None:
        raise EngineError("engine_protocol_error")
    if value["stage"] is not None and (
        not isinstance(value["stage"], str) or len(value["stage"]) > 128
    ):
        raise EngineError("engine_protocol_error")
    if value["errorCode"] is not None and (
        not isinstance(value["errorCode"], str) or value["errorCode"] not in SAFE_FAILURES
    ):
        raise EngineError("engine_protocol_error")
    artifacts = value["artifacts"]
    if not isinstance(artifacts, dict) or set(artifacts) - MIMES.keys():
        raise EngineError("engine_protocol_error")
    if value["status"] == "complete" and (
        not {"html", "json"} <= artifacts.keys() or not value["started"]
    ):
        raise EngineError("engine_protocol_error")
    if value["status"] != "complete" and artifacts:
        raise EngineError("engine_protocol_error")
    for fmt, item in artifacts.items():
        if (
            not isinstance(item, dict)
            or set(item) != {"sha256", "bytes", "version", "contentType"}
            or not isinstance(item["sha256"], str)
            or not HEX.fullmatch(item["sha256"])
            or type(item["bytes"]) is not int
            or not 1 <= item["bytes"] <= MAX_ARTIFACT_BYTES
            or type(item["version"]) is not int
            or item["version"] != 1
            or not _content_type(item["contentType"], fmt)
        ):
            raise EngineError("engine_protocol_error")
    return value


class EngineClient:
    def __init__(self, config: EngineConfig | None, *, transport=None):
        self.config = config
        self.configured = config is not None
        self.http = (
            None
            if config is None
            else httpx.Client(
                base_url=config.origin,
                headers={"Authorization": f"Bearer {config.token}", "Accept-Encoding": "identity"},
                timeout=config.timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                transport=transport,
            )
        )

    def close(self):
        if self.http is not None:
            self.http.close()

    @staticmethod
    def _path(execution_id):
        try:
            if str(UUID(execution_id)) != execution_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise EngineError("engine_protocol_error") from None
        return f"/internal/v1/executions/{execution_id}"

    @contextmanager
    def _stream(self, method, path, *, artifact=False, **kwargs):
        if self.http is None:
            raise EngineError("engine_unconfigured")
        request = self.http.build_request(method, path, **kwargs)
        # Even a server Set-Cookie cannot turn this client into a browser session.
        request.headers.pop("cookie", None)
        request.headers.pop("origin", None)
        deadline = monotonic() + (
            self.config.stream_timeout_seconds if artifact else self.config.timeout_seconds
        )
        response = self.http.send(request, stream=True, follow_redirects=False)
        try:
            if monotonic() > deadline:
                raise EngineError("engine_unavailable")
            yield response, deadline
        finally:
            response.close()

    def _metadata(
        self,
        method,
        execution_id,
        *,
        body=None,
        digest,
        generation_config,
        missing=False,
        submitting=False,
    ):
        if self.http is None:
            raise EngineError("engine_unconfigured")
        path = self._path(execution_id)
        if method in {"cancel", "ack"}:
            path += "/" + method
            verb = "POST"
        else:
            verb = method
        try:
            with self._stream(verb, path, json=body) as (response, deadline):
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise EngineError("engine_protocol_error")
                content = bytearray()
                for part in response.iter_bytes():
                    if monotonic() > deadline or len(content) + len(part) > 1024 * 1024:
                        raise EngineError("engine_protocol_error")
                    content.extend(part)
                if missing and response.status_code == 404:
                    return None
                value = _decode(content)
                if response.status_code not in ({200, 202} if submitting else {200, 202}):
                    code = (
                        value.get("detail", {}).get("code")
                        if isinstance(value, dict) and isinstance(value.get("detail"), dict)
                        else None
                    )
                    if (
                        submitting
                        and response.status_code in {409, 422}
                        and code in SAFE_REJECTIONS
                    ):
                        raise EngineRejected(code)
                    raise EngineError(
                        "engine_conflict" if response.status_code == 409 else "engine_unavailable"
                    )
                if response.headers.get("content-type", "").split(";", 1)[0] != "application/json":
                    raise EngineError("engine_protocol_error")
                return validate_snapshot(value, execution_id, digest, generation_config)
        except httpx.HTTPError:
            raise EngineError("engine_unavailable") from None

    def get(self, execution_id, digest, generation_config):
        return self._metadata(
            "GET", execution_id, digest=digest, generation_config=generation_config, missing=True
        )

    def submit(self, execution_id, payload):
        return self._metadata(
            "PUT",
            execution_id,
            body=payload,
            digest=payload["requestDigest"],
            generation_config=payload["generationConfig"],
            submitting=True,
        )

    def cancel(self, execution_id, digest, generation_config):
        return self._metadata(
            "cancel",
            execution_id,
            body={"requestDigest": digest},
            digest=digest,
            generation_config=generation_config,
        )

    def ack(self, execution_id, digest, generation_config):
        return self._metadata(
            "ack",
            execution_id,
            body={"requestDigest": digest},
            digest=digest,
            generation_config=generation_config,
        )

    def artifacts(self, snapshot):
        if self.http is None or snapshot["status"] != "complete":
            raise EngineError("engine_protocol_error")
        result = {}
        for fmt, manifest in snapshot["artifacts"].items():
            try:
                path = self._path(snapshot["executionId"]) + "/artifacts/" + fmt
                with self._stream("GET", path, artifact=True) as (response, deadline):
                    length = response.headers.get("content-length", "")
                    if (
                        response.status_code != 200
                        or response.headers.get("content-encoding", "identity") != "identity"
                        or not _content_type(response.headers.get("content-type", ""), fmt)
                        or not length.isascii()
                        or not length.isdecimal()
                        or len(length) > 10
                        or int(length) != manifest["bytes"]
                        or response.headers.get("etag", "").strip('"') != manifest["sha256"]
                    ):
                        raise EngineError("engine_artifact_invalid")
                    content = bytearray()
                    for part in response.iter_bytes():
                        if monotonic() > deadline or len(content) + len(part) > manifest["bytes"]:
                            raise EngineError("engine_artifact_invalid")
                        content.extend(part)
                    raw = bytes(content)
                    if (
                        len(raw) != manifest["bytes"]
                        or hashlib.sha256(raw).hexdigest() != manifest["sha256"]
                    ):
                        raise EngineError("engine_artifact_invalid")
                    result[fmt] = raw
            except httpx.HTTPError:
                raise EngineError("engine_unavailable") from None
        if not isinstance(_decode(result["json"]), dict):
            raise EngineError("engine_artifact_invalid")
        try:
            result["html"].decode("utf-8")
        except UnicodeError:
            raise EngineError("engine_artifact_invalid") from None
        return result
