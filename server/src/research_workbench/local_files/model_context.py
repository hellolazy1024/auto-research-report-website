"""Compact complete model input; durable source identities remain server-side."""

import json
from collections import OrderedDict

PDF_FIELDS = ("page", "bbox", "charStart", "charEnd")
TEXT_FIELDS = ("lineStart", "lineEnd", "paragraph", "charStart", "charEnd", "heading")
PAGE_FIELDS = ("pageWidth", "pageHeight", "rotation")
DIAGNOSTIC_FIELDS = {"code", "category", "message", "retryable", "regionBBox"}


def _trim(values):
    while values and values[-1] is None:
        values.pop()
    return values


class PositionTable:
    def __init__(self, kind):
        self.kind = kind
        self.pages = OrderedDict()

    def pack(self, location):
        if not location:
            return None
        kind = location.get("kind")
        if kind != self.kind or kind not in {"pdf", "text"}:
            return dict(location)
        fields = PDF_FIELDS if kind == "pdf" else TEXT_FIELDS
        promoted = {"kind", *fields}
        if kind == "pdf" and "page" in location:
            page = location["page"]
            dimensions = [location.get(key) for key in PAGE_FIELDS]
            if page not in self.pages:
                self.pages[page] = dimensions
            if self.pages[page] == dimensions:
                promoted.update(PAGE_FIELDS)
        extra = {key: value for key, value in location.items() if key not in promoted}
        values = [location.get(key) for key in fields]
        if extra:
            values.append(extra)
        return _trim(values)


def compact_coverage(coverage, positions):
    """Group reasons/regions once, retaining every precise unavailable position."""
    reasons, reason_ids, groups = [], {}, OrderedDict()

    def reason(item):
        key = (item.get("code", "unknown"), item.get("category", "unknown"))
        if key not in reason_ids:
            reason_ids[key] = len(reasons)
            reasons.append(list(key))
        return reason_ids[key]

    def location(item):
        return {key: value for key, value in item.items() if key not in DIAGNOSTIC_FIELDS}

    for item in coverage.get("missing", []):
        loc = location(item)
        region = None
        if item.get("regionBBox") is not None:
            region = positions.pack(dict(loc, bbox=item["regionBBox"]))
        code = reason(item)
        key = (code, json.dumps(region, sort_keys=True, separators=(",", ":")))
        if key not in groups:
            groups[key] = [code, region, []]
        groups[key][2].append(positions.pack(loc))
    issues = [[reason(item), positions.pack(location(item))] for item in coverage.get("issues", [])]
    regions = [positions.pack(item) for item in coverage.get("regions", [])]
    result = {key: coverage[key] for key in ("totalPages", "usablePages") if key in coverage}
    if reasons:
        result["reasons"] = reasons
    if groups:
        result["gaps"] = list(groups.values())
    if issues:
        result["issues"] = issues
    if regions:
        result["regions"] = regions
    other = {
        key: value
        for key, value in coverage.items()
        if key
        not in {
            "totalPages",
            "usablePages",
            "missing",
            "issues",
            "regions",
            "parserVersion",
            "metrics",
        }
    }
    if other:
        result["other"] = other
    return result


def compact_files(files):
    """Every row is [source, position, representation, aiReviewed, exact text]."""
    result = []
    for index, file in enumerate(files):
        segments = file["segments"]
        kind = next((s["location"].get("kind") for s in segments if s.get("location")), "text")
        positions = PositionTable(kind)
        rows = [
            [
                s["citationSourceId"],
                positions.pack(s["location"]),
                s["representation"],
                s["aiReviewed"],
                s["text"],
            ]
            for s in segments
        ]
        coverage = compact_coverage(file.get("coverage", {}), positions)
        item = dict(
            file=f"F{index + 1}",
            name=file.get("filename", ""),
            version=file.get("parseVersion"),
            positionKind=kind,
        )
        if positions.pages:
            item["pages"] = [[page, *dimensions] for page, dimensions in positions.pages.items()]
        item["segments"] = rows
        if coverage:
            item["coverage"] = coverage
        if file.get("selection"):
            item["selection"] = file["selection"]
        result.append(item)
    return result


def without_duplicate_coverage(value, selected_ids):
    """Selected versions already carry their precise coverage once in selectedFiles."""
    if isinstance(value, list):
        return [without_duplicate_coverage(item, selected_ids) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: without_duplicate_coverage(item, selected_ids) for key, item in value.items()}
    coverage = value.get("fileCoverage")
    if isinstance(coverage, list):
        remaining = [item for item in coverage if item.get("fileId") not in selected_ids]
        if remaining:
            result["fileCoverage"] = remaining
        else:
            result.pop("fileCoverage", None)
            result.pop("coverageNotice", None)
    return result
