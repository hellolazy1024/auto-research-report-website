"""Strict reference chips and authoritative, owner-only report resolution.

The private schema deliberately has no JSON Pointer column. Rebuild the same
versioned tree as ingestion from its verified artifact, then intersect with the
owner's persisted nodes. Client labels never establish identity or provenance.
"""

import json
import math
import re
from urllib.parse import quote, unquote

from ..public_content_source import (
    SourceResolutionError,
    decode_public_anchor,
    parse_source_identity,
)
from ..retrieval.tree_builder import build_report_tree, report_selection_text
from .sse import AgentRuntimeError, fail

_FIELDS = frozenset(
    {
        "id",
        "kind",
        "label",
        "reportId",
        "reportVersion",
        "jsonPointer",
        "sectionId",
        "sectionTitle",
        "nodeId",
        "noteId",
        "dailyReportId",
        "studyId",
        "anchor",
        "fileId",
        "parseVersion",
    }
)
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
MAX_REPORT_BYTES = 16 * 1024 * 1024


def clean_string(value, maximum=300, *, empty=False):
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or (not empty and not value.strip())
        or re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]", value)
    ):
        raise fail("invalid_request")
    return value


def pointer(value):
    clean_string(value, empty=True)
    if (value and not value.startswith("/")) or re.search(r"~(?![01])", value):
        raise fail("invalid_request")
    return value


def uuid_id(value):
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        raise fail("invalid_request")
    return value.lower()


def private_selection_position(anchor):
    match = re.fullmatch(
        r"wb-sel:v1\?ptr=([^&]+)&s=(0|[1-9][0-9]{0,15})&e=([1-9][0-9]{0,15})", anchor
    )
    if not match:
        raise fail("invalid_request")
    encoded, first, last = match.groups()
    try:
        path = unquote(encoded, errors="strict")
        pointer(path)
    except (UnicodeError, ValueError):
        raise fail("invalid_request") from None
    start, end = int(first), int(last)
    if (
        quote(path, safe="~()*!.'-") != encoded
        or not path
        or not 0 <= start < end <= 9007199254740991
    ):
        raise fail("invalid_request")
    return path, start, end


def validate_chips(value):
    if type(value) is not list or len(value) > 16:
        raise fail("invalid_request")
    result = []
    for chip in value:
        if type(chip) is not dict or not {"id", "kind", "label"} <= chip.keys() <= _FIELDS:
            raise fail("invalid_request")
        for key, item in chip.items():
            clean_string(
                item,
                1000 if key == "anchor" else 500 if key in {"label", "sectionTitle"} else 300,
                empty=key == "jsonPointer",
            )
        kind = chip["kind"]
        if kind not in {
            "report",
            "section",
            "note",
            "daily_report",
            "public_selection",
            "local_file",
        }:
            raise fail("invalid_request")
        if kind == "public_selection":
            if set(chip) != {"id", "kind", "label", "dailyReportId", "anchor"}:
                raise fail("invalid_request")
            try:
                parse_source_identity(chip["dailyReportId"])
                decode_public_anchor(chip["anchor"])
            except SourceResolutionError:
                raise fail("invalid_request") from None
        elif "anchor" in chip:
            if kind != "section" or not chip.get("reportVersion"):
                raise fail("invalid_request")
            path, _, _ = private_selection_position(chip["anchor"])
            if chip.get("jsonPointer") != path or chip.get("sectionId", path) != path:
                raise fail("invalid_request")
        normalized = dict(chip)
        for key in ("reportId", "noteId", "studyId", "fileId"):
            if key in normalized:
                normalized[key] = uuid_id(normalized[key])
        if "jsonPointer" in chip:
            pointer(chip["jsonPointer"])
        if kind in {"report", "section"} and "reportId" not in chip:
            raise fail("invalid_request")
        if kind == "section" and not any(
            key in chip for key in ("jsonPointer", "sectionId", "nodeId")
        ):
            raise fail("invalid_request")
        if kind == "local_file" and "fileId" not in chip:
            raise fail("invalid_request")
        if kind == "note" and "noteId" not in chip:
            raise fail("invalid_request")
        if kind == "daily_report" and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:-]{0,299}", chip.get("dailyReportId", "")
        ):
            raise fail("invalid_request")
        result.append(normalized)
    return result


class ReferenceResolver:
    def __init__(self, service):
        self.service = service

    @staticmethod
    def _argument_targets(tool, arguments):
        if tool in {"decompose_report", "report_section_reader"} and any(
            key in arguments for key in ("reportId", "resourceId")
        ):
            fields = {
                "reportId": "report_id",
                "resourceId": "resource_id",
                "reportVersion": "version",
                "jsonPointer": "json_pointer",
                "sectionId": "section_id",
            }
            return [{fields[key]: value for key, value in arguments.items() if key in fields}]
        if tool == "compare_reports":
            if "reportIds" in arguments and "resourceIds" in arguments:
                raise fail("invalid_request")
            for key, field in (("reportIds", "report_id"), ("resourceIds", "resource_id")):
                if key in arguments:
                    identities = arguments[key]
                    if type(identities) is not list or not 2 <= len(identities) <= 16:
                        raise fail("invalid_request")
                    return [{field: identity} for identity in identities]
        return []

    def snapshot_arguments(self, owner, tool, arguments):
        """Capture direct tool identities before reservation, only for private metadata."""
        snapshots = []
        for target in self._argument_targets(tool, arguments):
            resolved = self.report(owner, **target)
            snapshots.append(
                dict(
                    target=target,
                    reportId=resolved["report"]["report_id"],
                    reportVersion=resolved["report"]["report_version"],
                )
            )
        return snapshots

    def revalidate_arguments(self, owner, tool, arguments, snapshots, *, context=None):
        targets = self._argument_targets(tool, arguments)
        if not targets:
            return
        # Legacy requests without original version evidence must be edited again.
        if type(snapshots) is not list or len(snapshots) != len(targets):
            raise fail("not_found")
        for target, snapshot in zip(targets, snapshots, strict=True):
            if (
                type(snapshot) is not dict
                or snapshot.get("target") != target
                or not isinstance(snapshot.get("reportVersion"), str)
                or not snapshot["reportVersion"]
            ):
                raise fail("not_found")
            resolved = self.report(
                owner, **(target | {"version": snapshot["reportVersion"]}), context=context
            )
            if resolved["report"]["report_id"] != snapshot.get("reportId"):
                raise fail("not_found")

    def public_selection(self, chip):
        """Reconstruct a public quote from sealed artifacts, never from client text."""
        resolver = self.service.public_source_resolver
        if resolver is None:
            raise fail("not_found")
        try:
            return resolver.resolve({key: chip[key] for key in ("dailyReportId", "anchor")})
        except SourceResolutionError:
            raise fail("not_found") from None

    def _catalog(self, owner, report_id):
        with self.service.control_store.connection() as db:
            row = db.execute(
                "SELECT * FROM wb_research_reports WHERE report_id=? AND owner_user_id=?",
                (report_id, owner),
            ).fetchone()
            if row is None:
                raise fail("not_found")
            tomb = db.execute(
                "SELECT 1 FROM wb_research_tombstones WHERE (kind IN ('report','job') AND object_id=?) OR (kind='study' AND object_id=?)",
                (report_id, row["study_id"]),
            ).fetchone()
            job = db.execute(
                "SELECT owner_user_id FROM wb_research_jobs WHERE id=?", (row["job_id"],)
            ).fetchone()
            study = db.execute(
                "SELECT 1 FROM wb_research_studies WHERE id=? AND owner_user_id=?",
                (row["study_id"], owner),
            ).fetchone()
        cutoff = row["user_readable_until"]
        if (
            tomb
            or study is None
            or (job and job[0] != owner)
            or row["delete_requested_at"] is not None
            or row["content_state"] != "ready"
            or row["archive_state"] != "online"
            or type(cutoff) not in (int, float)
            or not math.isfinite(cutoff)
            or cutoff <= self.service.clock()
        ):
            raise fail("not_found")
        return dict(row)

    def _document(self, report):
        research = self.service.research_store
        if research is None:
            return None
        with self.service.control_store.connection() as db:
            artifact = db.execute(
                "SELECT * FROM wb_research_artifacts WHERE report_id=? AND format='json' AND state='ready'",
                (report["report_id"],),
            ).fetchone()
        if artifact is None or not 0 < artifact["byte_length"] <= MAX_REPORT_BYTES:
            raise fail("not_found")
        try:
            with research.files.open(
                artifact["storage_key"],
                {"bytes": artifact["byte_length"], "sha256": artifact["sha256"]},
                report_id=report["report_id"],
                fmt="json",
                verify=True,
                strict=research.config.strict_artifact_verification,
            ) as stream:
                raw = stream.read(MAX_REPORT_BYTES + 1)
            if len(raw) > MAX_REPORT_BYTES:
                raise ValueError()
            return json.loads(raw)
        except Exception:
            raise fail("not_found") from None

    def _tree(self, report):
        document = self._document(report)
        if document is None:
            return None
        try:
            return build_report_tree(
                document,
                report_id=report["report_id"],
                report_version=report["report_version"],
                study_id=report["study_id"],
                space_id=f"space:report:{report['report_id']}",
                space_title=report["study_name_snapshot"],
            )
        except Exception:
            raise fail("not_found") from None

    def private_selection(self, owner, chip, *, context=None, found=None):
        path, start, end = private_selection_position(chip["anchor"])
        found = found or self.report(
            owner,
            report_id=chip["reportId"],
            version=chip["reportVersion"],
            json_pointer=path,
            context=context,
        )
        expected = {
            node.node_id
            for node in found["metadata"].values()
            if node.level == 3 and node.source_path == path
        }
        authorized = {node["node_id"] for node in found["selected"]}
        if not expected or not expected <= authorized:
            raise fail("not_found")
        try:
            text = report_selection_text(self._document(found["report"]), path)
            if end > len(text):
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise fail("not_found") from None
        # Prevent a concurrent lifecycle transition from releasing a fresh excerpt.
        if self._catalog(owner, chip["reportId"])["report_version"] != chip["reportVersion"]:
            raise fail("version_conflict")
        return {
            "target": {key: chip[key] for key in ("reportId", "reportVersion", "anchor")},
            "highlightText": text[start:end],
            "nodeIds": sorted(expected),
        }

    def report(
        self,
        owner,
        *,
        report_id=None,
        resource_id=None,
        version=None,
        json_pointer=None,
        section_id=None,
        node_id=None,
        study_id=None,
        context=None,
    ):
        service = self.service
        if resource_id is not None:
            clean_string(resource_id)
            with service.kb_store.connection(owner) as db:
                source = db.execute(
                    "SELECT s.source_id,n.node_id FROM kb_sources s LEFT JOIN kb_nodes n ON n.source_id=s.source_key AND n.node_id=? WHERE s.source_type='report' AND (s.source_key=? OR s.source_id=? OR n.node_id=?)",
                    (resource_id,) * 4,
                ).fetchone()
            if source is None:
                raise fail("not_found")
            if report_id is not None and report_id != source["source_id"]:
                raise fail("invalid_request")
            report_id = source["source_id"]
            if source["node_id"] is not None:
                if node_id is not None and node_id != source["node_id"]:
                    raise fail("invalid_request")
                node_id = source["node_id"]
        report_id = uuid_id(report_id)
        if version is not None:
            clean_string(version, 200)
        if json_pointer is not None:
            pointer(json_pointer)
        for value in (node_id, section_id):
            if value is not None:
                clean_string(value)
        report = self._catalog(owner, report_id)
        if study_id is not None and study_id != report["study_id"]:
            raise fail("not_found")
        if version is not None and version != report["report_version"]:
            raise fail("version_conflict")
        with service.kb_store.connection(owner) as db:
            source = db.execute(
                "SELECT * FROM kb_sources WHERE source_type='report' AND source_id=?", (report_id,)
            ).fetchone()
            if source is None:
                raise fail("not_found")
            try:
                service.journal.verify_sources(
                    owner,
                    (source["source_key"],),
                    db=db,
                    session_id=context.session_id if context else None,
                )
            except AgentRuntimeError:
                raise fail("not_found") from None
            if source["source_version"] != report["report_version"]:
                raise fail("version_conflict")
            rows = [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM kb_nodes WHERE source_id=? AND level BETWEEN 1 AND 3 AND memory_id IS NULL AND note_id IS NULL ORDER BY level,id,node_id",
                    (source["source_key"],),
                )
            ]
        tree = self._tree(report)
        metadata = tree.by_id if tree is not None else {}
        # Only generated report nodes are eligible when the authoritative tree is available.
        if tree is not None:
            rows = [row for row in rows if row["node_id"] in metadata]
        selected = rows
        if json_pointer is not None:
            selected = [
                row
                for row in selected
                if row["node_id"] in metadata
                and metadata[row["node_id"]].source_path == json_pointer
            ]
            if not selected:
                # RFC 6901 paths are encoded segments: the trailing slash is
                # essential to exclude siblings such as /0 versus /01.
                selected = [
                    row
                    for row in rows
                    if row["node_id"] in metadata
                    and metadata[row["node_id"]].source_path.startswith(json_pointer + "/")
                ]
        if node_id is not None:
            selected = [row for row in selected if row["node_id"] == node_id]
        # The reader repeats its subsection scope in both fields. The pointer
        # selection above already bounds descendants to that exact scope.
        if section_id is not None and section_id != json_pointer:
            selected = [
                row
                for row in selected
                if row["node_id"] == section_id
                or (
                    row["node_id"] in metadata
                    and section_id
                    in {
                        metadata[row["node_id"]].source_path,
                        metadata[row["node_id"]].anchor,
                        metadata[row["node_id"]].metadata.get("sectionId"),
                        metadata[row["node_id"]].metadata.get("section_id"),
                    }
                )
            ]
        if not selected:
            raise fail("not_found")
        # Recheck after artifact I/O; never trust an earlier lifecycle snapshot.
        current = self._catalog(owner, report_id)
        if current["report_version"] != report["report_version"]:
            raise fail("version_conflict")
        with service.kb_store.connection(owner) as db:
            try:
                service.journal.verify_sources(
                    owner,
                    (source["source_key"],),
                    db=db,
                    session_id=context.session_id if context else None,
                )
            except AgentRuntimeError:
                raise fail("not_found") from None
            authorized = []
            for row in selected:
                current_node = db.execute(
                    "SELECT * FROM kb_nodes WHERE node_id=? AND source_id=?",
                    (row["node_id"], source["source_key"]),
                ).fetchone()
                if (
                    current_node is None
                    or db.execute(
                        "SELECT 1 FROM kb_tombstones WHERE source_id IN (?,?) AND permanently_blocked=1",
                        (row["node_id"], "node:" + row["node_id"]),
                    ).fetchone()
                ):
                    continue
                row = dict(current_node)
                refs = {row["source_id"]} | {
                    ref[0]
                    for ref in db.execute(
                        "SELECT source_id FROM agent_source_refs WHERE target_type='node' AND target_id=?",
                        (row["node_id"],),
                    )
                }
                try:
                    service.journal.verify_sources(
                        owner,
                        refs,
                        db=db,
                        excerpt=row["retention_class"] == "source_excerpt",
                        session_id=context.session_id if context else None,
                    )
                    if context:
                        service.skills.authorize_node(context, db, row)
                except AgentRuntimeError:
                    continue
                authorized.append(row)
        selected = authorized
        if not selected:
            raise fail("not_found")
        return dict(
            report=report,
            source=dict(source),
            nodes=rows,
            selected=selected,
            node=selected[0],
            metadata=metadata,
        )

    def resolve(self, owner, chips, *, context=None, resolved=False):
        if resolved:
            # Only server-persisted chips carry nodeIds. Rebuild their membership
            # from the verified artifact instead of trusting a stale selection.
            chips = [
                {
                    key: value
                    for key, value in chip.items()
                    if key != "nodeIds"
                    and not (key == "nodeId" and "nodeIds" in chip and "jsonPointer" in chip)
                }
                for chip in chips
            ]
        resolved = []
        for chip in validate_chips(chips):
            if chip["kind"] == "public_selection":
                self.public_selection(chip)
            elif chip["kind"] in {"report", "section"}:
                found = self.report(
                    owner,
                    report_id=chip["reportId"],
                    version=chip.get("reportVersion"),
                    json_pointer=chip.get("jsonPointer"),
                    section_id=chip.get("sectionId"),
                    node_id=chip.get("nodeId"),
                    study_id=chip.get("studyId"),
                    context=context,
                )
                if "anchor" in chip:
                    self.private_selection(owner, chip, context=context, found=found)
                chip = dict(
                    chip,
                    nodeId=found["node"]["node_id"],
                    nodeIds=[row["node_id"] for row in found["selected"]],
                    reportVersion=found["report"]["report_version"],
                )
            elif chip["kind"] == "local_file":
                from types import SimpleNamespace

                from ..local_files.policy import allowed, verify_selected_versions

                with (
                    self.service.kb_store.connection(owner) as db,
                    self.service.control_store.connection() as control,
                ):
                    if context is not None:
                        verify_selected_versions(
                            db,
                            control,
                            SimpleNamespace(
                                references=[chip],
                                session_id=context.session_id,
                                owner_user_id=owner,
                            ),
                        )
                    file = db.execute(
                        "SELECT * FROM local_files WHERE file_id=? AND deleted_at IS NULL AND parse_version IS NOT NULL",
                        (chip["fileId"],),
                    ).fetchone()
                    if (
                        context is None
                        or file is None
                        or not allowed(
                            db, chip["fileId"], context.session_id, control=control, owner=owner
                        )
                    ):
                        raise fail("not_found")
                    chosen = chip.get("parseVersion", file["parse_version"])
                    if not db.execute(
                        "SELECT 1 FROM local_file_locations WHERE file_id=? AND parse_version=? LIMIT 1",
                        (chip["fileId"], chosen),
                    ).fetchone():
                        raise fail("version_conflict")
                    chip = dict(chip, label=file["filename"], parseVersion=chosen)
            elif chip["kind"] == "note":
                with self.service.kb_store.connection(owner) as db:
                    note = db.execute(
                        "SELECT * FROM highlight_notes WHERE note_id=? AND deleted_at IS NULL",
                        (chip["noteId"],),
                    ).fetchone()
                    if note is None:
                        raise fail("not_found")
                    source = db.execute(
                        "SELECT study_id FROM kb_sources WHERE source_key=?", (note["source_id"],)
                    ).fetchone()
                    if "studyId" in chip and (source is None or chip["studyId"] != source[0]):
                        raise fail("not_found")
                    try:
                        self.service.journal.verify_sources(
                            owner,
                            ("note:" + chip["noteId"],),
                            db=db,
                            session_id=context.session_id if context else None,
                        )
                    except AgentRuntimeError:
                        raise fail("not_found") from None
                    if (
                        "nodeId" in chip
                        and not db.execute(
                            "SELECT 1 FROM kb_nodes WHERE node_id=? AND note_id=?",
                            (chip["nodeId"], chip["noteId"]),
                        ).fetchone()
                    ):
                        raise fail("not_found")
            elif chip["kind"] == "daily_report":
                with self.service.kb_store.connection(owner) as db:
                    source = db.execute(
                        "SELECT source_key,study_id FROM kb_sources WHERE source_type='public_daily' AND (source_id=? OR source_key=?)",
                        (chip["dailyReportId"], chip["dailyReportId"]),
                    ).fetchone()
                    if source is None or (
                        "studyId" in chip and chip["studyId"] != source["study_id"]
                    ):
                        raise fail("not_found")
                    self.service.journal.verify_sources(
                        owner,
                        (source[0],),
                        db=db,
                        session_id=context.session_id if context else None,
                    )
            resolved.append(chip)
        return resolved
