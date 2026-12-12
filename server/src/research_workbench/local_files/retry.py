"""Immutable retry scopes and reuse of already published PDF extraction units."""

from __future__ import annotations

import json
import math
from copy import deepcopy


def rectangle(value):
    if (
        type(value) not in (list, tuple)
        or len(value) != 4
        or any(type(n) not in (int, float) or not math.isfinite(n) for n in value)
        or not (0 <= value[0] < value[2] and 0 <= value[1] < value[3])
    ):
        return None
    return [round(float(n), 3) for n in value]


def contains(outer, inner):
    return all(outer[i] <= inner[i] + 0.01 for i in (0, 1)) and all(
        outer[i] >= inner[i] - 0.01 for i in (2, 3)
    )


def overlaps(a, b):
    return min(a[2], b[2]) - max(a[0], b[0]) > 0.01 and min(a[3], b[3]) - max(a[1], b[1]) > 0.01


def page_number(value, total):
    return type(value) is int and 1 <= value <= total


def full_retry(reason, base=None):
    return dict(mode="full", reason=reason, baseVersion=base)


def retry_plan(fmt, version, coverage, locations):
    """Use trusted parser geometry; page-only diagnostics never imply a tiny crop."""
    if not version or not locations:
        return full_retry("published_segments_unavailable", version)
    if fmt != "pdf":
        return full_retry("format_requires_full_retry", version)
    total = coverage.get("totalPages")
    if type(total) is not int or not 1 <= total <= 300:
        return full_retry("page_count_unavailable", version)
    if any(
        type(s.get("location")) is not dict
        or not page_number(s["location"].get("page"), total)
        or rectangle(s["location"].get("bbox")) is None
        for s in locations
    ):
        return full_retry("published_geometry_unavailable", version)
    diagnostics = [*coverage.get("missing", []), *coverage.get("issues", [])]
    if not diagnostics:
        return full_retry("diagnostics_unavailable", version)
    frames = []
    for item in coverage.get("regions", []):
        if type(item) is dict and rectangle(item.get("bbox")):
            frames.append(item)
    for segment in locations:
        if segment["representation"] != "native":
            frames.append(segment["location"])
    targets = {}
    for problem in diagnostics:
        if type(problem) is not dict or not page_number(problem.get("page"), total):
            return full_retry("diagnostic_page_unavailable", version)
        page = problem["page"]
        if page in targets and targets[page] is None:
            continue
        box = rectangle(problem.get("regionBBox")) or rectangle(problem.get("bbox"))
        if box is None:
            targets[page] = None
            continue
        # Expand a missing cell to its original table/figure frame. A retained
        # transcription cannot safely be split by character using page geometry.
        enclosing = [
            rectangle(frame.get("bbox"))
            for frame in frames
            if frame.get("page") == page
            and rectangle(frame.get("bbox"))
            and contains(rectangle(frame["bbox"]), box)
        ]
        if enclosing:
            box = min(enclosing, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
        width, height = problem.get("pageWidth"), problem.get("pageHeight")
        if not (
            type(width) in (int, float)
            and type(height) in (int, float)
            and math.isfinite(width)
            and math.isfinite(height)
            and box[2] <= width
            and box[3] <= height
        ):
            # A physical page is still reliable when a legacy box is incomplete.
            targets[page] = None
            continue
        regions = targets.setdefault(page, [])
        if box not in regions:
            regions.append(box)
    # Close overlapping crops over existing non-native segments and other crops,
    # so one successful transcription is either reused or replaced as one unit.
    for page, regions in targets.items():
        if regions is None:
            continue
        changed = True
        while changed:
            changed = False
            candidates = regions + [
                rectangle(s["location"].get("bbox"))
                for s in locations
                if s["representation"] != "native" and s["location"].get("page") == page
            ]
            for index, box in enumerate(regions):
                for other in candidates:
                    if other and overlaps(box, other) and not contains(box, other):
                        expanded = [
                            min(box[0], other[0]),
                            min(box[1], other[1]),
                            max(box[2], other[2]),
                            max(box[3], other[3]),
                        ]
                        regions[index] = box = expanded
                        changed = True
        targets[page] = [
            b
            for i, b in enumerate(regions)
            if not any(
                contains(other, b) and (other != b or j < i)
                for j, other in enumerate(regions)
                if i != j
            )
        ]
    plan = dict(
        mode="partial",
        reason="located_diagnostics",
        baseVersion=version,
        totalPages=total,
        targets=[dict(page=p, regions=targets[p]) for p in sorted(targets)],
    )
    if len(json.dumps(plan).encode()) > 128 * 1024:
        return full_retry("retry_scope_too_large", version)
    return plan


def in_scope(location, plan):
    for target in plan["targets"]:
        if location.get("page") != target["page"]:
            continue
        if target["regions"] is None:
            return True
        box = rectangle(location.get("regionBBox")) or rectangle(location.get("bbox"))
        return bool(box and any(contains(region, box) for region in target["regions"]))
    return False


def unique(items):
    seen = set()
    result = []
    for item in items:
        key = json.dumps(item, sort_keys=True, ensure_ascii=False)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def merge_result(base_segments, base_coverage, delta, plan):
    """Build a complete new version without mutating an old location or coverage."""
    if delta["coverage"]["totalPages"] != plan["totalPages"]:
        raise ValueError("retry page count changed")
    incoming = deepcopy(delta["segments"])
    if any(not in_scope(s["location"], plan) for s in incoming):
        raise ValueError("parser returned text outside retry scope")
    retained = []
    for segment in base_segments:
        loc = segment["location"]
        if not in_scope(loc, plan):
            retained.append(segment)
            continue
        box = rectangle(loc.get("bbox"))
        replacements = (
            [
                s
                for s in incoming
                if s["location"].get("page") == loc.get("page") and s["representation"] == "native"
            ]
            if segment["representation"] == "native"
            else [
                s
                for s in incoming
                if s["representation"] != "native"
                and s["location"].get("page") == loc.get("page")
                and rectangle(s["location"].get("bbox"))
                and box
                and overlaps(rectangle(s["location"]["bbox"]), box)
            ]
        )
        if segment["representation"] == "native" and replacements:
            continue
        # A failed or unreviewed retry must not erase a previously usable unit.
        if any(
            s.get("aiReviewed") and contains(rectangle(s["location"]["bbox"]), box)
            for s in replacements
        ):
            continue
        retained.append(segment)
        incoming = [s for s in incoming if s not in replacements]
    segments = unique([*deepcopy(retained), *incoming])
    segments.sort(
        key=lambda s: (
            s["location"].get("page", 0),
            s["representation"] != "native",
            s["location"].get("bbox", [0, 0])[1],
            s["location"].get("bbox", [0])[0],
            s["location"].get("charStart", 0),
        )
    )
    if not segments or sum(len(s["text"]) for s in segments) > 1_000_000:
        raise ValueError("invalid merged extraction size")
    coverage = deepcopy(base_coverage)
    for field in ("missing", "issues", "regions"):
        coverage[field] = unique(
            [
                *(item for item in base_coverage.get(field, []) if not in_scope(item, plan)),
                *delta["coverage"].get(field, []),
            ]
        )
    coverage["usablePages"] = sorted({s["location"]["page"] for s in segments})
    return dict(
        segments=segments,
        coverage=coverage,
        parserVersion=delta.get("parserVersion"),
        metrics=delta.get("metrics", {})
        | dict(reusedSegments=len(retained), newSegments=len(incoming)),
    )
