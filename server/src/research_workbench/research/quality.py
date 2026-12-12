"""Bounded catalog projection, never source excerpts or model/process receipts."""

import json
import re

from ..archive_contract import MAX_QUALITY_BYTES, MAX_QUALITY_ISSUES

QUALITY_STATUSES = frozenset({"sufficient", "limited", "insufficient", "unavailable", "unknown"})
EVIDENCE_COUNTS = ("papersRetrieved", "papersRead", "directSources", "relatedSources")
NEXT_ACTIONS = frozenset({"adjust_terms", "expand_days", "retry_later"})
MAX_QUALITY_TEXT_CHARS = 128
MAX_ACTION_LABEL_CHARS = 64
CODE = re.compile(r"[a-zA-Z][a-zA-Z0-9_:.-]*\Z")


def short_title(value, query=""):
    for candidate in (value, query):
        if not isinstance(candidate, str):
            continue
        text = " ".join(candidate.split())
        if text and text.isprintable() and not any(c in text for c in ("<", ">", "://")):
            return text[:32]
    return "研究结果"


def unknown_quality():
    return dict(
        qualityStatus="unknown",
        bodyProduced=None,
        evidence={},
        missingRequirements=[],
        reasonCodes=[],
        nextActions=[],
    )


def quality_projection(value):
    """Revalidate stored metadata too: legacy approved/generated is never sufficient."""
    unknown = unknown_quality()
    if not isinstance(value, dict):
        return unknown
    status = value.get("qualityStatus")
    if not isinstance(status, str) or status not in QUALITY_STATUSES or status == "unknown":
        return unknown
    evidence = value.get("evidence")
    if (
        type(value.get("bodyProduced")) is not bool
        or not isinstance(evidence, dict)
        or any(
            type(evidence.get(k)) is not int or not 0 <= evidence[k] <= 2**31 - 1
            for k in EVIDENCE_COUNTS
        )
        or any(
            not isinstance(value.get(k), list)
            for k in ("missingRequirements", "reasonCodes", "nextActions")
        )
    ):
        return unknown
    # The producer's sufficient outcome always has a body, direct evidence and no failures.
    if status == "sufficient" and (
        value["bodyProduced"] is not True
        or value["missingRequirements"]
        or evidence["directSources"] < 1
        or value["reasonCodes"]
    ):
        return unknown
    codes = {}
    for key in ("missingRequirements", "reasonCodes"):
        items = value[key]
        # Only requirement identifiers/reason codes belong in the directory, never prose.
        if any(not isinstance(item, str) or not CODE.fullmatch(item) for item in items):
            return unknown
        if key == "reasonCodes" and "local_claims_need_review" in items:
            # Keep an unresolved factual concern visible within the eight-code cap.
            items = [
                "local_claims_need_review",
                *(item for item in items if item != "local_claims_need_review"),
            ]
        codes[key] = list(
            dict.fromkeys(item[:MAX_QUALITY_TEXT_CHARS] for item in items[:MAX_QUALITY_ISSUES])
        )
    actions = []
    for item in value["nextActions"][:MAX_QUALITY_ISSUES]:
        if not isinstance(item, dict):
            continue
        action, label = item.get("action"), item.get("label")
        if (
            not isinstance(action, str)
            or action not in NEXT_ACTIONS
            or not isinstance(label, str)
            or not label.strip()
            or not label.isprintable()
            or any(c in label for c in ("<", ">", "://"))
            or any(old["action"] == action for old in actions)
        ):
            continue
        actions.append(dict(action=action, label=label.strip()[:MAX_ACTION_LABEL_CHARS]))
    return dict(
        qualityStatus=status,
        bodyProduced=value["bodyProduced"],
        evidence={key: evidence[key] for key in EVIDENCE_COUNTS},
        **codes,
        nextActions=actions,
    )


def report_quality(value):
    if (
        not isinstance(value, dict)
        or type(value.get("version")) is not int
        or value["version"] != 1
    ):
        return unknown_quality()
    return quality_projection({**value, "qualityStatus": value.get("status")})


def bound_quality(quality):
    # Retain status/counts/title; shed optional detail deterministically within the existing cap.
    for key in ("issues", "missingRequirements", "reasonCodes", "nextActions"):
        while (
            quality.get(key)
            and len(json.dumps(quality, ensure_ascii=False).encode()) > MAX_QUALITY_BYTES
        ):
            quality[key].pop()
            quality["issuesTruncated"] = True
    return quality
