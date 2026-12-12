# Project evidence (PR-2)

The three routes live under `/api/agent/projects/{projectId}/evidence`. Project IDs
are existing research study IDs. All operations use the real session cookie;
POST and DELETE also require the existing CSRF header. No request accepts an owner.
Admin membership does not grant access to another owner's basket.

GET accepts `cursor`, `limit` (1–100), `kind`, `arxivId`, and `prKey`, returning
`{items, nextCursor}`. Cursors bind the owner, project, and normalized filters.
An arXiv filter without a version matches all pinned versions; an explicit version
matches only that version. Titles never participate in identity matching.

POST accepts `sourceKey`, `pinnedRevision`, and the PR-1 `EvidenceLocator`. Optional
annotations use the shared `kind`, `paperIdentity`, `readDepth`, `evidenceLevel`,
`conditions`, and `limitations` fields. The resolver supplies kind and identity;
client hints must match. Existing pins return the original item (HTTP 201), so
adding the same tuple cannot overwrite its annotations. The relationship stores
only the strict `ProjectEvidenceItem`, without source text, PDF bytes, or excerpts.
Request metadata is bounded to 16 KiB. An absent experimental condition remains
null/unknown.

Supported source coordinates:

| Source | `sourceKey` | `pinnedRevision` | Locator |
| --- | --- | --- | --- |
| arXiv identity | bare ID, arXiv prefix, or arxiv.org abs/PDF URL; stored as `arxiv:<canonical-id>` | explicit `vN`, required | optional paper coordinates |
| Local file | existing `local_file:<file UUID>` | existing parse version | `parseVersion` must match; `locationId` and/or page are checked against that immutable version |
| Deep report | existing `report:<report UUID>` | catalog `report_version` | report page/section metadata |
| Public daily/topic/ACL page | existing `daily:…@<version>`, `topic:…@<version>`, or `page:…@<version>` | public identity's version | existing `pub-sel` anchor in `section` |
| Existing runtime public selection | existing `sealed-public:<target hash>` | selected text SHA256 from `kb_sources.source_version` | the registered target's anchor in `section` |
| MOD source snapshot | `mod:<snapshot ID>:<source contentSha256>` | source `contentSha256` | optional source `locator.jsonPointer` in `section` |

arXiv identity resolution is offline metadata resolution. A bare identity never
implies v1, and this path cannot claim that the paper has been read. Public entry
identities come from sealed source links; ambiguous or absent identities remain
unknown. MOD projections use the current published snapshot directory, reject
withdrawn snapshots/inactive sources, and preserve PR base/head SHA. MOD's
`observedOn` is a calendar date: `checkedAt` represents it at UTC midnight, with
an explicit date-precision limitation. No network or model calls are made.

Each read resolves the source again. Local-file bindings and deletion, report
owner/deletion/30-day expiry/cold archive, source tombstones and ancestry, public
file hashes, and MOD withdrawal are checked before exposing a pin. Unavailable
pins are omitted; this also covers the interval before asynchronous cleanup.
Report source study authorization is separate from the basket's project.

DELETE requires a quoted or unquoted integer `If-Match` matching the item's
`revision`. Missing/wrong revisions return 409; a successful deletion returns 204.
Only this project's pin is removed. Related mechanism rows are detached, affected
judgment revisions are marked retracted and stripped of the removed evidence ID,
and project-local manifests/runs/artifacts are revoked. Other project pins and
their dependencies, original source rows, and file/report content remain intact.
When another locator of the same source still backs a consumer, its source
dependency is retained. Revoked run dependency revisions advance with the run.
This cleanup hook is independent of PR-4's future judgment editing API; unlink is
not a global source privacy purge.

`WorkbenchProjectEvidenceApi` reuses the shared cookie/CSRF/cancellation transport
and validates responses against the PR-1 generated JSON Schema.
`workbench-evidence-identity.ts` exposes typed ACL, daily, and MOD adapters without
loading or changing CommandSearchModal. `WorkbenchProjectEvidencePanel` is
controlled by props: the host owns list requests, cursor/filter state, auth loss,
and actual removal. It forwards the whole item (including revision) to `onRemove`.
Its local pending/error state resets on project changes. Workspace and command
search integration remain intentionally reserved for PR-6.
