"""Version-pinned public text coordinates shared by Notes and future feedback.

No network, schema migration, new storage or model call. Read only manifest-sealed
artifacts through the existing live-snapshot lease / SafeDirectory boundary.
"""

import hashlib
import re
from contextlib import contextmanager
from datetime import date
from urllib.parse import quote, unquote

from .public_reader_note_policy import is_internal_review as _internal_review
from .report_release import MAX_JSON_BYTES, SafeDirectory, strict_json_loads

PUBLIC_PROJECTION = "public-text-v1"
SPACE = "[\u0009-\u000d\u0020\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]*"
LABEL = re.compile(
    "^(问题|背景与问题|优化方法|核心方法|方法|效果与边界|实验与边界|效果|来源|参考来源)[：:]"
    + SPACE
)


def _reader_summary(total, papers, pending):
    suffix = "；部分条目仍待核对。" if pending else "。"
    return f"本期共 {total} 条更新，含 {papers} 篇论文{suffix}"


def _daily_intro(report):
    # Match publicDailyIntro in public-reader-notes.ts, including stable pointers.
    intro = {f"/intro/{i}": _parts(parts) for i, parts in enumerate(report["intro"])}
    if (
        intro
        and all(text.strip() and not _internal_review(text) for text in intro.values())
        and sum(len(text.encode("utf-16-le")) // 2 for text in intro.values()) <= 280
    ):
        return intro
    entries = [b for s in report["sections"] for b in s["blocks"] if b["kind"] == "entry"]
    # Numbers are reader labels, not required identity metadata in legacy sealed
    # sources. Counting a missing label must not block a valid body selection.
    papers = sum(
        isinstance(number, str) and number.startswith("P")
        for number in (block.get("number") for block in entries)
    )
    pending = report.get("pipelineStatus") == "complete_with_pending" or any(
        b.get("needsReview") for b in entries
    )
    return {"/intro/0": _reader_summary(len(entries), papers, pending)}


def _page_blocks(document):
    # Match publicPinnedBlocks after the resolver has verified the stored bytes.
    daily = bool(re.match(r"^/reports/\d{4}-\d{2}-\d{2}(?:\?|$)", document.get("route", "")))
    rows = document["blocks"]
    title = document.get("title")
    dirty_header = daily and any(
        b.get("context") == title and _internal_review(b["text"]) for b in rows
    )
    numbers = {b["text"] for b in rows if re.fullmatch(r"[VAP]\d+", b["text"])}
    papers = sum(n.startswith("P") for n in numbers)
    pending = any("待核对" in b["text"] or _internal_review(b["text"]) for b in rows)
    blocks = {}
    for i, row in enumerate(rows):
        text, context = row["text"], row.get("context", "")
        if _internal_review(context) or (
            dirty_header
            and context == title
            and text == "工程 PR 从 vLLM 与 vLLM Ascend 两仓北京时间当日合入的条目中筛选。"
        ):
            continue
        if not text.strip() or _internal_review(text):
            if not daily or context != title:
                continue
            text = _reader_summary(len(numbers), papers, pending)
        blocks[f"/blocks/{i}"] = text
    return blocks


class SourceResolutionError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def parse_source_identity(identity):
    if not isinstance(identity, str) or len(identity) > 300:
        raise SourceResolutionError("invalid_source")
    match = re.fullmatch(r"(daily|topic|page):([a-z0-9][a-z0-9-]*)@([a-f0-9]{64})", identity)
    if not match:
        raise SourceResolutionError("invalid_source")
    kind, key, version = match.groups()
    if kind == "daily":
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", key):
                raise ValueError
            date.fromisoformat(key)
        except ValueError:
            raise SourceResolutionError("invalid_source") from None
    return kind, key, version


def decode_public_anchor(anchor):
    if not isinstance(anchor, str) or len(anchor) > 1000:
        raise SourceResolutionError("invalid_anchor")
    match = re.fullmatch(
        r"pub-sel:v1\?ptr=([^&]+)&s=(0|[1-9][0-9]{0,15})&e=([1-9][0-9]{0,15})", anchor
    )
    if match:
        first, start, end = match.groups()
        last = None
    else:
        match = re.fullmatch(
            r"pub-sel:v2\?ptr=([^&]+)&s=(0|[1-9][0-9]{0,15})&to=([^&]+)&e=(0|[1-9][0-9]{0,15})",
            anchor,
        )
        if not match:
            raise SourceResolutionError("invalid_anchor")
        first, start, last, end = match.groups()

    def pointer(encoded):
        try:
            value = unquote(encoded, errors="strict")
        except UnicodeDecodeError:
            raise SourceResolutionError("invalid_anchor") from None
        if (
            not re.fullmatch(
                r"/(?:[A-Za-z]+|0|[1-9][0-9]*)(?:/(?:[A-Za-z]+|0|[1-9][0-9]*))*", value
            )
            or quote(value, safe="") != encoded
        ):
            raise SourceResolutionError("invalid_anchor")
        return value

    start, end = int(start), int(end)
    if max(start, end) > 9007199254740991 or (last is None and start >= end) or first == last:
        raise SourceResolutionError("invalid_anchor")
    return pointer(first), start, pointer(last) if last else None, end


def _parts(parts, *, strip_label=False):
    texts = [part["text"] for part in parts]
    if strip_label and parts and not parts[0].get("url"):
        texts[0] = LABEL.sub("", texts[0], count=1)
    return "".join(texts)


def project_daily(report):
    blocks = _daily_intro(report)
    for s, section in enumerate(report["sections"]):
        for b, block in enumerate(section["blocks"]):
            pointer = f"/sections/{s}/blocks/{b}"
            if block["kind"] == "paragraph":
                blocks[pointer + "/parts"] = _parts(block["parts"])
            elif block["kind"] == "entry":
                # The daily reader moves source rows into the entry footer.
                def is_source(row):
                    parts = row[1]
                    return bool(
                        parts
                        and not parts[0].get("url")
                        and re.match(r"^(?:来源|参考来源)[：:]", parts[0]["text"])
                    )

                for p, parts in sorted(enumerate(block["paragraphs"]), key=is_source):
                    blocks[f"{pointer}/paragraphs/{p}"] = _parts(parts, strip_label=True)
    return blocks


def project_topic(report):
    blocks = {"/abstract": report["abstract"]}
    for s, section in enumerate(report["sections"]):
        for p, text in enumerate(section["paragraphs"]):
            blocks[f"/sections/{s}/paragraphs/{p}"] = text
        for b, sub in enumerate(section.get("subsections", [])):
            for p, text in enumerate(sub["paragraphs"]):
                blocks[f"/sections/{s}/subsections/{b}/paragraphs/{p}"] = text
        if section.get("conclusion"):
            blocks[f"/sections/{s}/conclusion"] = section["conclusion"]
    for i, text in enumerate(report["limitations"]):
        blocks[f"/limitations/{i}"] = text
    return blocks


def resolve_document(identity, anchor, document, expected_text=None):
    kind, key, version = parse_source_identity(identity)
    if not isinstance(document, dict):
        raise SourceResolutionError("source_unavailable")
    pointer, start, last, end = decode_public_anchor(anchor)
    analysis = kind == "topic" and pointer.startswith("/analysis/")
    if kind == "page":
        if document.get("page") != key:
            raise SourceResolutionError("version_mismatch")
        blocks = _page_blocks(document)
    elif analysis:
        if document.get("topic") != key:
            raise SourceResolutionError("version_mismatch")
        blocks = {}
        for i, section in enumerate(document["sections"]):
            base = f"/analysis/{i}"
            blocks[f"{base}/title"] = section["title"]
            for j, group in enumerate(section["groups"]):
                blocks[f"{base}/{j}/title"] = group["title"]
                for k, text in enumerate(group["paragraphs"]):
                    blocks[f"{base}/{j}/{k}"] = text
    elif (kind == "daily" and (document.get("day"), document.get("sha256")) != (key, version)) or (
        kind == "topic" and document.get("version") != version
    ):
        raise SourceResolutionError("version_mismatch")
    else:
        blocks = project_daily(document) if kind == "daily" else project_topic(document)
    if pointer not in blocks or (last or pointer) not in blocks:
        raise SourceResolutionError("position_mismatch")
    if start > len(blocks[pointer]) or end > len(blocks[last or pointer]):
        raise SourceResolutionError("position_mismatch")
    selected_keys = [pointer]
    if last:
        keys = list(blocks)
        a, b = keys.index(pointer), keys.index(last)
        if a >= b:
            raise SourceResolutionError("position_mismatch")
        selected_keys = keys[a : b + 1]
        pieces = [
            blocks[pointer][start:],
            *(blocks[k] for k in keys[a + 1 : b]),
            blocks[last][:end],
        ]
        excerpt = "\n".join(pieces)
    else:
        excerpt = blocks[pointer][start:end]
    # ECMAScript trim whitespace; do not use Python's broader str.isspace set.
    if re.fullmatch(SPACE, excerpt) or len(excerpt) > 20000:
        raise SourceResolutionError("invalid_excerpt")
    if expected_text is not None and excerpt != expected_text:
        raise SourceResolutionError("quote_mismatch")
    if any(re.search(r"[\ud800-\udfff]", blocks[key]) for key in selected_keys):
        raise SourceResolutionError("invalid_unicode")
    extra = {}
    if kind == "page":
        first_row = document["blocks"][int(pointer.split("/")[-1])]
        extra["pageTitle"] = document["title"]
        extra["context"] = first_row["context"]
        if not last and first_row.get("imageUrl"):
            extra["imageUrl"] = first_row["imageUrl"]
        if not last and first_row.get("media"):
            extra["media"] = first_row["media"]
    return {
        **extra,
        "target": {"dailyReportId": identity, "anchor": anchor},
        "highlightText": excerpt,
        "projectionVersion": PUBLIC_PROJECTION,
        "blockPointer": pointer,
        **({"endBlockPointer": last} if last else {}),
        "start": start,
        "end": end,
    }


class PublicSourceResolver:
    def __init__(self, static=None, *, live_manager=lambda: None):
        self.static = static
        self.live_manager = live_manager

    @contextmanager
    def snapshot(self, *, website_asset=False):
        """One sealed publication lease for a bounded read operation."""
        snapshot, root = None, None
        try:
            manager = None if website_asset else self.live_manager()
            snapshot = manager.acquire() if manager is not None else None
            if snapshot:
                root, files = snapshot.root, snapshot.files
            elif self.static is not None:
                root, files = SafeDirectory(self.static.directory), self.static.files
            else:
                raise SourceResolutionError("source_unavailable")
            yield root, files
        except SourceResolutionError:
            raise
        except (ValueError, KeyError, TypeError, OSError):
            raise SourceResolutionError("source_unavailable") from None
        finally:
            if snapshot:
                snapshot.release()
            elif root is not None:
                root.close()

    @staticmethod
    def read_document(root, files, path):
        metadata = files.get(path)
        if metadata is None:
            raise SourceResolutionError("source_unavailable")
        raw = root.read(path, size=metadata["size"], limit=MAX_JSON_BYTES)
        if hashlib.sha256(raw).hexdigest() != metadata["sha256"]:
            raise SourceResolutionError("artifact_mismatch")
        return strict_json_loads(raw)

    def resolve(self, target, expected_text=None, *, for_generation=False):
        identity, anchor = target.get("dailyReportId"), target.get("anchor")
        kind, key, version = parse_source_identity(identity)
        pointer, _, _, _ = decode_public_anchor(anchor)
        analysis = kind == "topic" and pointer.startswith("/analysis/")
        folder = key if kind == "daily" else f"topic-reports/{key}"
        path = f"word-reports/{folder}/{version}/report.json"
        # Editorial analysis ships with the website, independently of the live report release.
        if analysis:
            path = f"analysis-text/{key}/{version}.json"
        if kind == "page":
            path = f"feedback-pages/documents/{version}.json"
        website_asset = analysis or kind == "page"
        with self.snapshot(website_asset=website_asset) as (root, files):
            metadata = files.get(path)
            if metadata is None:
                raise SourceResolutionError("source_unavailable")
            raw = root.read(path, size=metadata["size"], limit=MAX_JSON_BYTES)
            digest = hashlib.sha256(raw).hexdigest()
            if digest != metadata["sha256"] or (website_asset and digest != version):
                raise SourceResolutionError("artifact_mismatch")
            document = strict_json_loads(raw)
            result = resolve_document(identity, anchor, document, expected_text)
            if for_generation and kind == "page":
                route = document.get("route", "").partition("?")[0]
                if not re.fullmatch(
                    r"/(?:topics/[a-z0-9-]+|reports/[0-9]{4}-[0-9]{2}-[0-9]{2})", route
                ):
                    raise SourceResolutionError("not_report_body")
                first = int(result["blockPointer"].split("/")[-1])
                end = int(result.get("endBlockPointer", result["blockPointer"]).split("/")[-1])
                if any(
                    block.get("fingerprint") or block.get("media") or block.get("imageUrl")
                    for block in document["blocks"][first : end + 1]
                ):
                    raise SourceResolutionError("not_report_body")
            if media := result.get("media"):
                if not re.fullmatch(r"[a-f0-9]{64}", media):
                    raise SourceResolutionError("artifact_mismatch")
                image_path = f"feedback-pages/media/{media}.png"
                image_meta = files.get(image_path)
                if image_meta is None:
                    raise SourceResolutionError("source_unavailable")
                if image_meta["sha256"] != media:
                    raise SourceResolutionError("artifact_mismatch")
                pixels = root.read(image_path, size=image_meta["size"], limit=MAX_JSON_BYTES)
                if hashlib.sha256(pixels).hexdigest() != media:
                    raise SourceResolutionError("artifact_mismatch")
            result["artifactSha256"] = metadata["sha256"]
            return result


def is_public_selection(target):
    return str(target.get("dailyReportId", "")).startswith(("daily:", "topic:", "page:")) or str(
        target.get("anchor", "")
    ).startswith("pub-sel:")
