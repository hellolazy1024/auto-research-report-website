"""Decode provider paragraphs without exposing JSON framing or invented sources."""

import json
import re

PARAGRAPH_INSTRUCTION = (
    'Return one JSON object {"paragraphs":[{"text":"readable paragraph",'
    '"sources":["S1","S2"]}]}. Write text before sources. '
    "Evidence entries use citationSourceId or citationSourceIds (note fields use fieldSources). "
    "Each paragraph has zero or more source IDs from sourceCatalog or selectedFiles segments that actually support it. "
    "Use [] when no supplied source supports a paragraph. Never invent IDs, URLs or locations. "
    "Do not include structural markers in text. Keep the original question and distinguish "
    "native text, unreviewed OCR and visual descriptions; acknowledge coverage gaps. "
    "Explicit selectedFiles without selection contain all available content from the selected versions. "
    "When selection is present, they contain only bounded local excerpts: state this limit, use "
    "selectedSegments/totalSegments/coveredPages, and never claim to have read the entire document. "
    "Other evidence remains subject to its recorded scope. "
    "Each selected file provides name, version and positionKind once. Its ordered segments are "
    "[sourceID,position,representation,aiReviewed,exactText]. PDF positions are "
    "[page,bbox,charStart?,charEnd?,extra?]; text positions are "
    "[lineStart,lineEnd,paragraph,charStart,charEnd,heading?,extra?]. Missing trailing values "
    "are omitted. Unusual positions remain objects. PDF pages give "
    "[page,width,height,rotation] once; bboxes use those original page units. "
    "Coverage reasons are [code,category]; gaps are [reasonIndex,parentRegion,precisePositions]. "
    "Coverage issues are [reasonIndex,position], and regions list original visual areas. "
    "Gaps may cover only part of an otherwise usable page. native is original text; ocr is "
    "transcription and visual_description is an AI description, never a verbatim original. "
    "aiReviewed=false remains unreviewed. File/position UUIDs stay server-side; use the supplied "
    "short sourceID to cite its exact version and location. Never infer an ID from row numbers."
)


def string_prefix(raw):
    """Decode only complete Unicode characters in a possibly unfinished JSON string."""
    out, i = [], 0
    escapes = dict(
        zip(
            [chr(34), chr(92), "/", "b", "f", "n", "r", "t"],
            [chr(34), chr(92), "/", chr(8), chr(12), chr(10), chr(13), chr(9)],
        )
    )
    while i < len(raw):
        char = raw[i]
        if char == '"':
            return "".join(out)
        if char != chr(92):
            if ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF:
                break
            out.append(char)
            i += 1
            continue
        if i + 1 >= len(raw):
            break
        escape = raw[i + 1]
        if escape in escapes:
            out.append(escapes[escape])
            i += 2
            continue
        if escape != "u" or not re.fullmatch(r"[0-9a-fA-F]{4}", raw[i + 2 : i + 6]):
            break
        code = int(raw[i + 2 : i + 6], 16)
        size = 6
        if 0xD800 <= code <= 0xDBFF:
            if raw[i + 6 : i + 8] != chr(92) + "u" or not re.fullmatch(
                r"[0-9a-fA-F]{4}", raw[i + 8 : i + 12]
            ):
                break
            low = int(raw[i + 8 : i + 12], 16)
            if not 0xDC00 <= low <= 0xDFFF:
                break
            code, size = 0x10000 + ((code - 0xD800) << 10) + low - 0xDC00, 12
        elif 0xDC00 <= code <= 0xDFFF:
            break
        out.append(chr(code))
        i += size
    return "".join(out)


def text_value_start(raw):
    """Locate a top-level text string even when a provider orders sources first."""
    if not raw.startswith("{"):
        return None
    decoder, index = json.JSONDecoder(), 1
    while index < len(raw):
        while index < len(raw) and raw[index] in " ,\r\n\t":
            index += 1
        try:
            key, end = decoder.raw_decode(raw, index)
        except (ValueError, RecursionError):
            return None
        index = end
        while index < len(raw) and raw[index].isspace():
            index += 1
        if index >= len(raw) or raw[index] != ":":
            return None
        index += 1
        while index < len(raw) and raw[index].isspace():
            index += 1
        if key == "text" and index < len(raw) and raw[index] == chr(34):
            return index + 1
        try:
            _, index = decoder.raw_decode(raw, index)
        except (ValueError, RecursionError):
            return None
    return None


class ParagraphDecoder:
    """Incrementally expose text, then attach IDs after the paragraph is complete.

    Plain supplier text is readable but has no inferred citations. Incomplete
    structured records retain only a recognized text string, never raw JSON.
    """

    def __init__(self, catalog):
        self.catalog = catalog
        self.buffer = ""
        self.mode = None
        self.index = 0
        self.emitted = ""
        self.complete = False
        self.decoder = json.JSONDecoder()

    def _text(self, text):
        if not isinstance(text, str) or not text.startswith(self.emitted):
            return []
        if not text.strip() and not self.emitted:
            return []
        delta = text[len(self.emitted) :]
        self.emitted = text
        return [dict(text=delta, paragraphIndex=self.index)] if delta else []

    def feed(self, text, *, final=False):
        self.buffer += text
        result = []
        if self.mode is None:
            stripped = self.buffer.lstrip()
            if not stripped:
                return []
            prefix = re.match(r'\s*(?:```(?:json)?\s*)?\{\s*"paragraphs"\s*:\s*\[', self.buffer)
            if prefix:
                self.mode = "structured"
                self.buffer = self.buffer[prefix.end() :]
            elif stripped.startswith(("{", "[")):
                return []
            elif stripped.startswith("`"):
                first, separator, rest = stripped.partition(chr(10))
                if not separator:
                    if not final or first.startswith("```json"):
                        return []
                    self.mode = "plain"
                elif first.strip() in {"```json", "```"} and (
                    not rest.strip() or rest.lstrip().startswith(("{", "["))
                ):
                    return []
                else:
                    self.mode = "plain"
            else:
                self.mode = "plain"
        if self.mode == "plain":
            # Plain text is one paragraph, retaining exact legacy body bytes.
            result.extend(self._text(self.buffer))
            return result
        while self.buffer:
            self.buffer = self.buffer.lstrip(" \r\n\t,")
            if self.buffer.startswith("]"):
                self.complete = True
                break
            try:
                value, end = self.decoder.raw_decode(self.buffer)
            except (ValueError, RecursionError):
                start = text_value_start(self.buffer)
                if start is not None:
                    result.extend(self._text(string_prefix(self.buffer[start:])))
                break
            if isinstance(value, dict) and isinstance(value.get("text"), str):
                result.extend(self._text(value["text"]))
                if self.emitted:
                    citations, seen = [], set()
                    ids = value.get("sources", [])
                    if isinstance(ids, list):
                        for identity in ids:
                            if (
                                not isinstance(identity, str)
                                or identity not in self.catalog
                                or identity in seen
                            ):
                                continue
                            seen.add(identity)
                            citations.append(dict(self.catalog[identity]))
                    if citations:
                        result.append(dict(citations=citations, paragraphIndex=self.index))
                    self.index += 1
                    self.emitted = ""
            self.buffer = self.buffer[end:]
        return result


def paragraph_ranges(paragraphs):
    """Store answer boundaries, not a duplicate of answer/file text."""
    offset, ranges = 0, []
    for paragraph in paragraphs:
        if ranges:
            offset += 2
        size = len(paragraph["text"])
        ranges.append(dict(start=offset, end=offset + size))
        offset += size
    return ranges


def restore_paragraphs(metadata, body, citations):
    ranges = metadata.get("answerParagraphs")
    if not isinstance(ranges, list) or not isinstance(body, str):
        return None
    paragraphs, previous = [], 0
    for index, region in enumerate(ranges):
        if not isinstance(region, dict):
            return None
        start, end = region.get("start"), region.get("end")
        if (
            type(start) is not int
            or type(end) is not int
            or start != previous
            or not start <= end <= len(body)
        ):
            return None
        paragraphs.append(
            dict(
                text=body[start:end],
                citations=[c for c in citations if c.get("paragraphIndex") == index],
            )
        )
        previous = end + 2
    if paragraphs and "\n\n".join(p["text"] for p in paragraphs) != body:
        return None
    return paragraphs
