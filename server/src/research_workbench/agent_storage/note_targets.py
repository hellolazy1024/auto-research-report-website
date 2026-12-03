"""Content-free report locations shared by ingestion, retention and read views."""

import re
from urllib.parse import quote, unquote

ARCHIVAL_REDACTION_REVISION = 2
_PREFIX = "wb-sel:v1?"
_MAX_OFFSET = 9_007_199_254_740_991
# Keep in sync with mock_server.mjs and WorkbenchReportSelection.tsx. These
# are schema keys from tree_builder and workbench-report-model, never report data.
_ROOTS = frozenset(
    "abstract researchQuestions intro summary tldr scopeSummary limitations methodology "
    "coverage_notice coverageNotice baselineR3SupplementNote sections chapters taxonomy gaps "
    "prProgress papers pullRequests references evidenceDetails hotspots insights featuredPrs "
    "baselineUpdates nextWatchlist allTrackedPrs pendingEvidence".split()
)
_SEGMENTS = _ROOTS | frozenset(
    "subsections paragraphs blocks text content runs items children title zhTitle title_zh "
    "headline label name authors triage relevance reason problem approach tradeoff description "
    "observation question validation status optimization effects_and_limits repository number "
    "body findings evidence conclusion conclusions recommendations details analysis results "
    "methods motivation contribution contributions limitations_and_future_work inclusionCriteria exclusionCriteria".split()
)
_INDEX = re.compile(r"(?:0|[1-9][0-9]{0,15})\Z")
_SHORT_ID = re.compile(r"(?:sec|section|p|paragraph|blk|block|chapter|paper)-[0-9]{1,16}\Z")
_LEGACY = {
    "section-one": "/sections/0",
    "paragraph-one": "/sections/0/paragraphs/0",
    "methods": "/methodology",
    "retrieval-evaluation": "/methodology",
}


def _pointer(value):
    if not isinstance(value, str) or len(value) > 1000:
        return False
    if value in {"", "/"}:
        return True
    parts = value.split("/")
    return (
        parts[0] == ""
        and parts[1] in _ROOTS
        and all(part in _SEGMENTS or _INDEX.fullmatch(part) for part in parts[2:])
    )


def report_location(value):
    """Canonicalize a verified schema path/short ID; opaque locations fail closed."""
    if not isinstance(value, str):
        return None
    value = value.removeprefix("#")
    if value in _LEGACY:
        return _LEGACY[value]
    if value in _ROOTS:
        return "/" + value
    if _pointer(value):
        return value or "/"
    if _SHORT_ID.fullmatch(value):
        return value
    return None


def sanitize_report_target(target, *, report_id=None):
    """Strip context, including old non-report retargets with report provenance."""
    if not isinstance(target, dict):
        target = {}
    if "reportId" not in target:
        if report_id is None:
            return target
        # Retargeted daily/URL fields may themselves contain report excerpts.
        target = {"reportId": report_id, "sectionId": "/", "anchor": "/"}
    target = {
        key: value
        for key, value in target.items()
        if key in {"reportId", "reportVersion", "sectionId", "anchor", "title"}
    }
    anchor = target.get("anchor")
    section = report_location(target.get("sectionId")) or "/"
    fallback = section
    clean = fallback
    if isinstance(anchor, str) and anchor.startswith(_PREFIX) and len(anchor) <= 1000:
        try:
            params = {}
            for part in anchor[len(_PREFIX) :].split("&"):
                key, separator, value = part.partition("=")
                if re.search(r"%(?![0-9a-fA-F]{2})", key):
                    continue
                try:
                    key = unquote(key, errors="strict")
                except UnicodeError:
                    continue
                if key not in {"ptr", "s", "e"}:
                    continue
                if not separator or key in params or re.search(r"%(?![0-9a-fA-F]{2})", value):
                    raise ValueError("invalid position")
                params[key] = unquote(value, errors="strict")
            pointer, start, end = (params[key] for key in ("ptr", "s", "e"))
            if (
                not _pointer(pointer)
                or any(_INDEX.fullmatch(v) is None for v in (start, end))
                or not 0 <= int(start) < int(end) <= _MAX_OFFSET
            ):
                raise ValueError("invalid position")
            # Match encodeURIComponent, so canonicalization is stable across SDKs.
            encoded = quote(pointer or "/", safe="~!*'()-._")
            clean = f"{_PREFIX}ptr={encoded}&s={start}&e={end}"
            if len(clean) > 1000:
                clean = fallback
        except (ValueError, KeyError, UnicodeError):
            clean = fallback
    elif report_location(anchor):
        clean = report_location(anchor)
    return {**target, "sectionId": section, "anchor": clean}
