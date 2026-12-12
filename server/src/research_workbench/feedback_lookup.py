"""Read-only owner feedback projection. No reviewer access or parallel data store."""

import hashlib
import json

from .feedback_store import FeedbackError


def digest(data):
    return hashlib.sha256(
        json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def normalize_arguments(
    query="", offset=0, limit=10, state=None, rating=None, status=None, feedbackId=None
):
    if not isinstance(query, str) or len(query) > 4000:
        raise ValueError("invalid query")
    if (
        type(offset) is not int
        or not 0 <= offset <= 1_000_000
        or type(limit) is not int
        or not 1 <= limit <= 20
    ):
        raise ValueError("invalid pagination")
    if (
        state not in {None, "active", "withdrawn"}
        or rating not in {None, "helpful", "problem"}
        or status not in {None, "pending", "needs_evidence", "accepted", "declined"}
    ):
        raise ValueError("invalid filter")
    if feedbackId is not None and (
        not isinstance(feedbackId, str) or not 1 <= len(feedbackId) <= 100
    ):
        raise ValueError("invalid identity")
    return dict(
        query=query.strip(),
        offset=offset,
        limit=limit,
        state=state,
        rating=rating,
        status=status,
        feedbackId=feedbackId,
    )


def lookup_feedback(store, owner, arguments):
    return feedback_snapshot(store, owner, arguments)[0]


def feedback_snapshot(store, owner, arguments):
    """Return the bounded display and a digest of its full owner-visible evidence.

    Hash before clipping; never read reviewer fields or persist a second raw copy.
    """
    if store is None:
        raise ValueError("feedback unavailable")
    args = normalize_arguments(**arguments)
    filters = {k: args[k] for k in ("rating", "status") if args[k] is not None}
    page = store.browse(
        owner=owner, state=args["state"], filters=filters, offset=args["offset"], limit=100
    )
    rows = page["items"]
    if args["feedbackId"] is not None:
        # detail enforces owner even if the caller is an authorized reviewer.
        rows = [store.detail(args["feedbackId"], owner=owner)]
    items, scanned, size = [], 0, 0
    source_versions = []

    def result(consumed):
        has_more = args["feedbackId"] is None and args["offset"] + consumed < page["total"]
        return dict(
            items=items,
            returnedItems=len(items),
            scannedItems=consumed,
            hasMore=has_more,
            nextOffset=args["offset"] + consumed if has_more else None,
            truncated=has_more or any(x["textTruncated"] for x in items),
            filteredTotal=page["total"],
            countsByState=page["countsByState"],
            countScope="filters_without_keyword_or_id",
            lookup={k: v for k, v in args.items() if k != "offset"},
        )

    def encoded_size(value):
        # Include UTF-8 bytes and JSON escaping, not only Python character counts.
        return len(json.dumps(value, ensure_ascii=False).encode())

    for row in rows:
        detail = row if "snapshot" in row else store.detail(row["id"], owner=owner)
        haystack = (
            "\n".join(str(detail.get(k) or "") for k in ("note", "reason", "result"))
            + "\n"
            + detail["snapshot"]["highlightText"]
        )
        matches = args["query"].casefold() in haystack.casefold() and all(
            args[k] is None or detail["assessment" if k == "status" else k] == args[k]
            for k in ("state", "rating", "status")
        )
        if matches:
            item = {
                k: detail[k]
                for k in (
                    "id",
                    "revision",
                    "state",
                    "rating",
                    "reason",
                    "assessment",
                    "created",
                    "updated",
                    "historicalCorrection",
                    "generationChange",
                )
            }
            item.update(
                note=detail["note"][:1000],
                result=(detail["result"] or "")[:1000],
                highlightText=detail["snapshot"]["highlightText"][:1000],
                target=detail["snapshot"]["target"],
            )
            item["textTruncated"] = (
                any(len(detail[k] or "") > 1000 for k in ("note", "result"))
                or len(detail["snapshot"]["highlightText"]) > 1000
            )
            items.append(item)

            def fits():
                # The echoed keyword can itself consume most of the tool budget.
                return (
                    size + encoded_size(item) <= 20_000
                    and encoded_size(result(scanned + 1)) <= 31_000
                )

            if not fits():
                if len(items) > 1:
                    items.pop()
                    break  # Leave this candidate for the next page.
                # Still return one record when the keyword leaves little room.
                # Keep identifiers/targets intact; clip only display text.
                originals = {k: item[k] for k in ("note", "result", "highlightText")}
                item["textTruncated"] = True
                low, high = 0, max(map(len, originals.values()))
                while low < high:
                    mid = (low + high + 1) // 2
                    item.update({k: v[:mid] for k, v in originals.items()})
                    if fits():
                        low = mid
                    else:
                        high = mid - 1
                item.update({k: v[:low] for k, v in originals.items()})
                if not fits():
                    raise ValueError("feedback metadata exceeds output budget")
            size += encoded_size(item)
            source_versions.append(digest(detail))
        scanned += 1
        if len(items) >= args["limit"]:
            break
    data = result(scanned)
    if encoded_size(data) > 31_000:
        raise ValueError("feedback metadata exceeds output budget")
    return data, digest(dict(projection=data, sources=source_versions))


def verify_feedback_source(store, owner, source):
    try:
        identity = json.loads(source["source_id"])
        _, version = feedback_snapshot(store, owner, identity["arguments"])
        return version == source["source_version"] == identity["digest"]
    except (FeedbackError, ValueError, TypeError, KeyError):
        return False
