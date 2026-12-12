"""Read-only source projections. Never fetch URLs or copy document text to pins."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date

from fastapi import HTTPException

from ..agent_storage.user_kb_store import SourceArchivedError, SourceDeletedError, UserKBStore
from ..local_files.policy import allowed
from ..public_content_source import SourceResolutionError, parse_source_identity
from ..research_contracts import EvidenceLocator, PaperIdentity, normalize_pr_key, parse_arxiv_id


def fail(status, code):
    return HTTPException(
        status,
        detail={
            "code": code,
            "message": {
                404: "The requested resource was not found.",
                409: "The source revision has changed.",
                422: "The request is invalid.",
            }.get(status, "The operation is unavailable."),
        },
    )


def empty_identity():
    return PaperIdentity(
        arxivId=None, version=None, prKey=None, baseSha=None, headSha=None, checkedAt=None
    )


@dataclass(frozen=True)
class Projection:
    kind: str
    identity: PaperIdentity
    locator: EvidenceLocator
    # Only these two fields may be materialized in kb_sources on first pin.
    source_type: str
    source_id: str
    limitations: tuple[str, ...] = ()


class EvidenceResolver:
    def __init__(self, kb_store, research_store, *, public_resolver=None, clock):
        self.kb = kb_store
        self.research = research_store
        self.public = public_resolver
        self.clock = clock

    def resolve(self, owner, project, db, control, source_key, revision, locator):
        """Fail closed on every read, even before asynchronous source cleanup runs."""
        try:
            source = UserKBStore._live_source(db, source_key)
            if source is not None:
                UserKBStore._source(db, source_key, self.clock(), excerpt=True)
            if source is not None and source["source_type"] == "local_file":
                return self._local(owner, project, db, control, source, revision, locator)
            if source is not None and source["source_type"] == "report":
                return self._report(owner, control, source, revision, locator)
            if source is not None and source["source_type"] == "public_daily":
                return self._public(source_key, revision, locator, source)
            if source_key.startswith(("daily:", "topic:", "page:")):
                return self._public(source_key, revision, locator)
            if source_key.startswith("mod:"):
                return self._mod(source_key, revision, locator)
            if source_key.startswith("arxiv:"):
                return self._arxiv(source_key, revision, locator)
        except (
            SourceDeletedError,
            SourceArchivedError,
            SourceResolutionError,
            KeyError,
            TypeError,
        ):
            raise fail(404, "not_found") from None
        except ValueError:
            raise fail(404, "not_found") from None
        raise fail(404, "not_found")

    def _mod(self, key, revision, locator):
        match = re.fullmatch(r"mod:([a-f0-9]{64}):([a-f0-9]{64})", key)
        if not match or self.public is None:
            raise fail(404, "not_found")
        snapshot_id, digest = match.groups()
        with self.public.snapshot(website_asset=True) as (root, files):
            index = self.public.read_document(root, files, "group-research/index.json")
            if not any(
                row["snapshotId"] == snapshot_id and not row.get("withdrawn")
                for row in index["snapshots"]
            ):
                raise fail(404, "not_found")
            bundle = self.public.read_document(
                root, files, f"group-research/versions/{snapshot_id}/bundle.json"
            )
        if bundle["payloadSha256"] != snapshot_id:
            raise fail(404, "not_found")
        rows = [
            row for row in bundle["payload"]["sourceSnapshots"] if row["contentSha256"] == digest
        ]
        if len(rows) != 1:
            raise fail(404, "not_found")
        source = rows[0]
        if source["id"] not in bundle["payload"].get("activeSourceIds", [source["id"]]):
            raise fail(404, "not_found")
        if revision != digest:
            raise fail(409, "version_conflict")
        if (
            locator.page is not None
            or locator.locationId is not None
            or locator.parseVersion is not None
            or locator.section not in {None, source.get("locator", {}).get("jsonPointer")}
        ):
            raise fail(422, "locator_mismatch")
        identity = empty_identity()
        if source["kind"] == "pr":
            version = source["version"]
            identity = PaperIdentity(
                arxivId=None,
                version=None,
                prKey=normalize_pr_key(source["url"]),
                baseSha=version.get("baseSha"),
                headSha=version.get("headSha"),
                checkedAt=date.fromisoformat(source["observedOn"]).isoformat() + "T00:00:00Z",
            )
        elif source["kind"] == "paper":
            identity = PaperIdentity.from_arxiv(source["url"])
        limitations = (source["reviewScope"],)
        if identity.prKey:
            limitations += ("PR 核查仅记录日期；checkedAt 使用当日 00:00 UTC 表示。",)
        return Projection("topic", identity, locator, "mod", key, limitations)

    @staticmethod
    def _arxiv(key, revision, locator):
        identity = PaperIdentity.from_arxiv(key[6:])
        if locator.locationId is not None or locator.parseVersion is not None:
            raise fail(422, "locator_mismatch")
        match = re.fullmatch(r"v([1-9][0-9]{0,9})", revision)
        if not match or int(match[1]) > 2_147_483_647:
            raise fail(422, "fixed_arxiv_version_required")
        version = int(match[1])
        if identity.version is not None and identity.version != version:
            raise fail(409, "version_conflict")
        identity = identity.model_copy(update={"version": version})
        return Projection("arxiv", identity, locator, "arxiv", key[6:])

    @staticmethod
    def _local(owner, project, db, control, source, revision, locator):
        file_id = source["source_id"]
        if not allowed(db, file_id, study_id=project, control=control, owner=owner):
            raise fail(404, "not_found")
        if not db.execute(
            "SELECT 1 FROM local_file_versions WHERE file_id=? AND parse_version=?",
            (file_id, revision),
        ).fetchone():
            raise fail(409, "version_conflict")
        if locator.parseVersion != revision:
            raise fail(409, "version_conflict")
        if locator.locationId:
            row = db.execute(
                "SELECT page_number FROM local_file_locations WHERE location_id=? "
                "AND file_id=? AND parse_version=?",
                (locator.locationId, file_id, revision),
            ).fetchone()
            if row is None or (locator.page is not None and row[0] != locator.page):
                raise fail(404, "not_found")
        elif (
            locator.page is not None
            and not db.execute(
                "SELECT 1 FROM local_file_pages WHERE file_id=? AND parse_version=? AND page_number=?",
                (file_id, revision, locator.page),
            ).fetchone()
        ):
            raise fail(404, "not_found")
        elif locator.section is not None:
            # Section labels alone are not stable local-file coordinates.
            raise fail(422, "location_required")
        return Projection("local_file", empty_identity(), locator, "local_file", file_id)

    def _report(self, owner, control, source, revision, locator):
        if locator.locationId is not None or locator.parseVersion is not None:
            raise fail(422, "locator_mismatch")
        row = self.research._report(control, source["source_id"])
        # Deliberately no admin override; cold report access is not inherited.
        if (
            row["owner_user_id"] != owner
            or row["archive_state"] != "online"
            or row["content_state"] != "ready"
            or row["user_readable_until"] <= self.clock()
        ):
            raise fail(404, "not_found")
        self.research._study(control, owner, row["study_id"])
        if row["report_version"] != revision:
            raise fail(409, "version_conflict")
        return Projection(
            "report_excerpt", empty_identity(), locator, "report", source["source_id"]
        )

    def _public(self, key, revision, locator, source=None):
        if self.public is None:
            raise fail(404, "not_found")
        if (
            locator.page is not None
            or locator.locationId is not None
            or locator.parseVersion is not None
        ):
            raise fail(422, "locator_mismatch")
        if source is not None:
            target = json.loads(source["source_id"])
            if set(target) != {"dailyReportId", "anchor"}:
                raise fail(404, "not_found")
            if locator.section != target["anchor"]:
                raise fail(422, "locator_mismatch")
        else:
            target = {"dailyReportId": key, "anchor": locator.section}
        kind, _, version = parse_source_identity(target["dailyReportId"])
        resolved = self.public.resolve(target)
        expected = (
            hashlib.sha256(resolved["highlightText"].encode()).hexdigest() if source else version
        )
        if revision != expected or (source and revision != source["source_version"]):
            raise fail(409, "version_conflict")
        identity = self._public_identity(target, resolved)
        return Projection(
            "daily" if kind == "daily" else "topic",
            identity,
            locator,
            source["source_type"] if source else kind,
            source["source_id"] if source else key,
        )

    def _public_identity(self, target, resolved):
        """Read links from this sealed entry, never deduplicate by its title."""
        kind, key, version = parse_source_identity(target["dailyReportId"])
        pointer = resolved["blockPointer"]
        analysis = kind == "topic" and pointer.startswith("/analysis/")
        path = (
            f"feedback-pages/documents/{version}.json"
            if kind == "page"
            else f"analysis-text/{key}/{version}.json"
            if analysis
            else f"word-reports/{key if kind == 'daily' else 'topic-reports/' + key}/{version}/report.json"
        )
        with self.public.snapshot(website_asset=analysis or kind == "page") as (root, files):
            document = self.public.read_document(root, files, path)
        if kind == "daily" and "/blocks/" in pointer:
            parts = pointer.split("/")
            entry = document["sections"][int(parts[2])]["blocks"][int(parts[4])]
        elif kind == "page":
            entry = document["blocks"][int(pointer.split("/")[2])]
        else:
            # A topic selection can have many references; ambiguity stays unknown.
            entry = resolved["highlightText"]
        text = json.dumps(entry, ensure_ascii=False)
        arxiv, prs = set(), set()
        for url in re.findall(r'https?://[^\s"<>\\)\]]+', text):
            try:
                arxiv.add(parse_arxiv_id(url.rstrip(".,;")))
            except ValueError:
                try:
                    prs.add(normalize_pr_key(url.rstrip(".,;")))
                except ValueError:
                    pass
        identity = empty_identity()
        if len(arxiv) == 1:
            arxiv_id, version = arxiv.pop()
            identity = identity.model_copy(update={"arxivId": arxiv_id, "version": version})
        if len(prs) == 1:
            identity = identity.model_copy(update={"prKey": prs.pop()})
        return identity
