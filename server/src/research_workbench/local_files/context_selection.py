"""Deterministic bilingual lexical selection; no model or external service."""

import re
from collections import defaultdict, deque

from ..agent_runtime.context_work import check_cancelled


def ranked_segments(files, query, state):
    query = query[:4096].lower()
    terms = set(re.findall(r"[a-z][a-z0-9_.-]{1,63}", query))
    for phrase in re.findall(r"[\u3400-\u9fff]+", query):
        terms.add(phrase[:32])
        terms.update(phrase[i : i + 2] for i in range(min(len(phrase) - 1, 64)))
    terms.difference_update({"please", "this", "that", "the", "what", "介绍", "请问", "总结"})
    terms = sorted(terms)[:96]
    pages = {
        int(next(value for value in match if value))
        for match in re.findall(r"\bp\s*(\d+)\b|\bpage\s*(\d+)\b|第\s*(\d+)\s*页", query)
    }
    overview = any(
        word in query for word in ("总结", "概述", "概括", "全文", "summary", "summar", "overview")
    )
    scored, by_page = [], defaultdict(list)
    for fi, file in enumerate(files):
        for si, segment in enumerate(file["segments"]):
            check_cancelled(state)
            location = segment.get("location", {})
            page = location.get("page", location.get("heading", 0))
            text = segment["text"].lower()
            heading = str(location.get("heading", "")).lower()
            score = sum(min(4, text.count(term)) * (2 if len(term) > 2 else 1) for term in terms)
            score += sum(5 for term in terms if term in heading)
            if page in pages:
                score += 1000
            entry = (fi, si)
            scored.append((score, entry))
            by_page[fi, page].append((score, entry))
    lexical = not overview and any(score > 0 for score, _ in scored)
    result, seen = [], set()

    def add(entry):
        if entry not in seen:
            seen.add(entry)
            result.append(entry)

    if lexical:
        # One strong seed per page first, so repeated terms cannot monopolize
        # the budget. Requested pages take precedence, then lexical strength.
        queues = []
        scores = {entry: score for score, entry in scored}
        for entries in by_page.values():
            entries.sort(key=lambda item: (-item[0], item[1]))
            queues.append(deque(entry for score, entry in entries if score))
        queues.sort(key=lambda q: -scores[q[0]] if q else 1)
        seeds = []
        for _ in range(4):
            for queue in queues:
                if queue:
                    seeds.append(queue.popleft())
        for entry in seeds[: min(16, len(seeds))]:
            add(entry)
        for fi, si in seeds:
            add((fi, si))
            for neighbor in (si - 1, si + 1):
                if 0 <= neighbor < len(files[fi]["segments"]):
                    add((fi, neighbor))
    # Abstract/front matter + headings + uniform page coverage, also available
    # when Chinese wording has no English lexical match in an academic paper.
    representatives = []
    for entries in by_page.values():
        representatives.append(entries[0][1])
    for fi, file in enumerate(files):
        if file["segments"]:
            add((fi, 0))
    # Bisect the page sequence to retain document-wide coverage even when the
    # budget cannot hold one segment from every page.
    queue = deque([(0, len(representatives))])
    while queue:
        lo, hi = queue.popleft()
        if lo >= hi:
            continue
        mid = (lo + hi) // 2
        add(representatives[mid])
        queue.extend([(lo, mid), (mid + 1, hi)])
    for fi, file in enumerate(files):
        for si, segment in enumerate(file["segments"]):
            if segment.get("location", {}).get("heading") or re.match(
                r"^(?:abstract|摘要|\d+(?:\.\d+)*\s+[A-Z])", segment["text"]
            ):
                add((fi, si))
    for _, entry in sorted(scored, key=lambda item: (-item[0], item[1])):
        add(entry)
    return result, "relevance" if lexical else "representative"


def excerpt_files(files, entries, mode):
    selected = defaultdict(set)
    for fi, si in entries:
        selected[fi].add(si)
    result = []
    for fi, file in enumerate(files):
        segments = [s for si, s in enumerate(file["segments"]) if si in selected[fi]]
        if not segments:
            continue
        result.append(
            dict(
                file,
                segments=segments,
                selection=dict(
                    mode=mode,
                    notice="Bounded excerpts selected locally; not a full-document reading. Do not claim complete coverage.",
                    selectedSegments=len(segments),
                    totalSegments=file.get("contextStats", {}).get(
                        "totalSegments", len(file["segments"])
                    ),
                    coveredPages=sorted(
                        {s["location"]["page"] for s in segments if "page" in s["location"]}
                    ),
                ),
            )
        )
    return result
