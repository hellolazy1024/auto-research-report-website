"""Bounded keyword retrieval from the site's sealed current publications.

Reuses publication manifests and selection projections; no duplicate index,
external network access, private database access or model inference.
"""

import hashlib
import heapq
import re
from collections import defaultdict
from contextlib import ExitStack
from itertools import zip_longest
from urllib.parse import quote, urlsplit

from .public_content_source import (
    SourceResolutionError,
    parse_source_identity,
    project_daily,
    project_topic,
    resolve_document,
)
from .retrieval.tree_builder import build_search_text

MAX_DOCUMENTS = 50
MAX_SCAN_BYTES = 32 * 1024 * 1024
MAX_RESULTS = 20


def topic_pages(resolver, root, files):
    """Current topic views only; old immutable snapshots are not discovery entries."""
    if "feedback-pages/index.json" not in files:
        return [], {}  # Older deployments may publish reports without page snapshots.
    index = resolver.read_document(root, files, "feedback-pages/index.json")
    if not isinstance(index, dict):
        raise SourceResolutionError("source_unavailable")
    groups, seen = defaultdict(list), set()
    # Main views before detail cards, distributed across topics rather than allowing
    # one large topic to consume the entire bounded scan.
    for route, version in sorted(
        index.items(), key=lambda item: ("card=" in item[0], "?" in item[0], item[0])
    ):
        parsed = urlsplit(route)
        if (
            parsed.scheme
            or parsed.netloc
            or not re.fullmatch(r"/topics/[a-z0-9-]+", parsed.path)
            or "version=" in parsed.query
        ):
            continue
        if not isinstance(version, str) or not re.fullmatch(r"[a-f0-9]{64}", version):
            raise SourceResolutionError("source_unavailable")
        if version not in seen:
            groups[parsed.path].append((route, version))
            seen.add(version)
    return [entry for row in zip_longest(*groups.values()) for entry in row if entry], index


def search_publications(resolver, query):
    if not isinstance(query, str) or not query.strip() or len(query) > 4000:
        raise SourceResolutionError("invalid_query")
    # Long technical words and CJK bigrams retain more signal than single symbols.
    tokens = list(dict.fromkeys(build_search_text(query).split()))
    tokens = [token for token in tokens if len(token) > 1][:64] or tokens[:8]
    with ExitStack() as leases:
        root, files = leases.enter_context(resolver.snapshot())
        catalog = resolver.read_document(root, files, "word-reports/catalog.json")
        topics = resolver.read_document(root, files, "word-reports/topics.json")
        identities = [
            (f"topic:{topic['id']}@{topic['report']['version']}", topic.get("title", topic["id"]))
            for topic in topics["topics"]
            if topic.get("report", {}).get("version")
        ] + [
            (f"daily:{day}@{record['current']}", day + " 日报")
            for day, record in sorted(catalog["days"].items(), reverse=True)
        ]
        page_root, page_files = (None, {})
        if resolver.static is not None:
            page_root, page_files = leases.enter_context(resolver.snapshot(website_asset=True))
        pages, page_index = topic_pages(resolver, page_root, page_files)
        candidates = [
            entry
            for row in zip_longest(
                [(False, item) for item in identities], [(True, item) for item in pages]
            )
            for entry in row
            if entry
        ]
        heap, scanned, size, matches = [], 0, 0, 0
        for is_page, entry in candidates[:MAX_DOCUMENTS]:
            if is_page:
                route, version = entry
                path = f"feedback-pages/documents/{version}.json"
                source_root, source_files = page_root, page_files
            else:
                identity, title = entry
                kind, key, version = parse_source_identity(identity)
                folder = key if kind == "daily" else f"topic-reports/{key}"
                path = f"word-reports/{folder}/{version}/report.json"
                source_root, source_files = root, files
            metadata = source_files.get(path)
            if metadata is None:
                raise SourceResolutionError("source_unavailable")
            if size + metadata["size"] > MAX_SCAN_BYTES:
                break
            if is_page and metadata["sha256"] != version:
                raise SourceResolutionError("artifact_mismatch")
            document = resolver.read_document(source_root, source_files, path)
            size += metadata["size"]
            scanned += 1
            if is_page:
                canonical = document.get("route", "")
                if (
                    page_index.get(canonical) != version
                    or urlsplit(canonical).path != urlsplit(route).path
                ):
                    raise SourceResolutionError("version_mismatch")
                identity, title = f"page:{document['page']}@{version}", document["title"]
                blocks = {
                    f"/blocks/{i}": row["text"]
                    for i, row in enumerate(document["blocks"])
                    if not (row.get("media") or row.get("imageUrl") or row.get("fingerprint"))
                }
            else:
                blocks = project_daily(document) if kind == "daily" else project_topic(document)
            for pointer, text in blocks.items():
                if not isinstance(text, str) or not text.strip():
                    continue
                terms = set(build_search_text(text).split())
                matched = [token for token in tokens if token in terms]
                if not matched:
                    continue
                # Preserve original Unicode coordinates; never slice a normalized string.
                first = next(
                    (
                        match.start()
                        for match in re.finditer(re.escape(matched[0]), text, re.IGNORECASE)
                    ),
                    0,
                )
                start = max(0, first - 100)
                end = min(len(text), start + 600)
                anchor = f"pub-sel:v1?ptr={quote(pointer, safe='')}&s={start}&e={end}"
                resolved = resolve_document(identity, anchor, document)
                resource = "public:" + hashlib.sha256((identity + anchor).encode()).hexdigest()
                item = dict(
                    resourceId=resource,
                    title=str(title)[:300],
                    text=resolved["highlightText"],
                    target=resolved["target"],
                    mode="sealed_keyword",
                )
                matches += 1
                heapq.heappush(heap, (len(matched), -matches, item))
                if len(heap) > MAX_RESULTS:
                    heapq.heappop(heap)
        return dict(
            results=[row[2] for row in sorted(heap, reverse=True)],
            mode="sealed_keyword",
            scannedDocuments=scanned,
            totalDocuments=len(candidates),
            truncated=scanned < len(candidates) or matches > MAX_RESULTS,
        )
