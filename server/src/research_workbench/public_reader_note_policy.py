"""Recognize serialized review queues, preserving prose, titles and source URLs."""

import re
import unicodedata

# Explicit whitespace/ASCII boundaries keep Python and JS semantics aligned.
_BREAKS = re.compile(r"\r\n?|[\u0085\u2028\u2029]")
_SPACES = re.compile(r"[\u0009\u000b\u000c\u0020\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]")
_URL = re.compile(r"https?://[^ \n<>\"'，。！？；、（）《》「」【】]+", re.IGNORECASE | re.ASCII)
_CODES = (
    "upstream_alert_unresolved|claim_not_supported|reader_receipt_missing|"
    "needs_revision|draft_missing|checkpoint_receipt_missing_or_unconfirmed"
)
_BOUNDARY = r"(?<![A-Za-z0-9_./:@-])"
_FLAGS = re.IGNORECASE | re.MULTILINE | re.ASCII
_IDENTITY = re.compile(
    _BOUNDARY + r"(?:github[ ]*:[ ]*pull[ ]*:|"
    r"arxiv[ ]*:[ ]*(?:[0-9]{4}\.[0-9]{4,5}|[a-z.-]+/[0-9]{7})[ ]*@[ ]*v[0-9]*(?![A-Za-z0-9_./:@-]))",
    _FLAGS,
)
_CARD = re.compile(_BOUNDARY + r"[\"']?card_id[\"']?[ ]*[:=]", _FLAGS)
_REASONS = re.compile(_BOUNDARY + r"[\"']?reasons?[\"']?[ ]*[:=]", _FLAGS)
_CHECKLIST = re.compile(
    r"(?:^|[\n,{])[ ]*(?:[-*][ ]*)?[\"']?review_checklist[\"']?[ ]*[:：][ ]*(?:[\[{]|$)",
    _FLAGS,
)
_FIELD = re.compile(
    r"(?:^|[\n,{;；])[ ]*[\"']?(?:review_status|review_state|reasons?|status)[\"']?"
    r"[ ]*[:=][ ]*\[?[ ]*[\"']?[ ]*(?:" + _CODES + r")(?![A-Za-z0-9_./:@-])",
    _FLAGS,
)
_MARKER = re.compile(
    r"^[ ]*(?:[-*][ ]*)?(?:" + _CODES + r")(?:[ ]*[:：=][ ]*[A-Za-z0-9_./@#:-]+)?[ ]*[;；]?[ ]*$",
    _FLAGS,
)
_CHINESE = re.compile(r"待人工审稿(?:签字|[:：])")
_PENDING_QUEUE = re.compile(
    r"待核条目[:：][^（）()]*[（(](?:[a-z][a-z0-9]*_)+[a-z0-9_]+[）)]", _FLAGS
)


def is_internal_review(text):
    text = "".join(char for char in text if unicodedata.category(char) != "Cf")
    text = _SPACES.sub(" ", _BREAKS.sub("\n", text))
    # A code inside a source URL is not a review marker. Queue labels outside
    # the URL remain visible, while the original safe text stays unchanged.
    text = _URL.sub(" ", text)
    compact = text.replace(" ", "").replace("\n", "")
    return bool(
        _CHINESE.search(compact)
        or _PENDING_QUEUE.search(compact)
        or _IDENTITY.search(text)
        or (_CARD.search(text) and _REASONS.search(text))
        or _CHECKLIST.search(text)
        or _FIELD.search(text)
        or _MARKER.search(text)
    )
