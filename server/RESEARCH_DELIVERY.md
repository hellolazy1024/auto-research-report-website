# Website-owned studies and reliable execution delivery (T02 / Archive v3)

The website owns study/job/report ownership, the one personal research usage
ledger, all browser access checks, the private file catalog, retention and
deletion. This repository also owns the separate execution service at
`engine/src/research_execution`, using the fixed unchanged daily research program
`intellistream/auto-research-report@7463944f8cb4f845ef70efeb6ce7c78c9485128b`.
The website package imports only website modules, standard libraries, FastAPI
and httpx; it has no local model, upstream workbench, ResearchWorker or run_query
fallback.

Historical source: upstream e485fd15571c5d7010518ff00352d37d8346ece4
(original T02 author commit 38e730a), website common skeleton
3c9ed52059a83e4b4ac7e9012970f632c16cb17a. Upstream PR85 remains history.
The sole evolution baseline is website PR88 (`feat/v4-integration`), including
the execution package migrated into this repository by `bc5b0ad8`. Upstream
PR87 is closed, unmerged historical provenance; see the
[Phase 0 convergence contract](../docs/contracts/baseline-and-convergence.md).
Internal execution follows only INTERNAL_EXECUTION_V1.md and the common
engine_protocol.request_digest. This document describes the composed Archive
v3 implementation, not evidence that a production migration has run.

Website and engine environments remain independent: CI installs `server[dev]`
in `.backend-venv`, and the pinned `.test-producer[api]` plus `./engine[dev]`
in `.engine-venv`, with separate `pip check`, producer verification and isolation
assertions. Actual dual-TCP integration uses `RESEARCH_ENGINE_PYTHON` pointing
to `.engine-venv/bin/python`. The standalone Website workflow excludes that
integration module; the optional [Engine Integration workflow](../.github/workflows/engine-integration.yml)
runs independently of [Pages CI](../.github/workflows/pages.yml).

## Production composition and compatibility

Exports remain ResearchConfig, ResearchStore, ResearchService, RemoteDispatcher.
The production receiver is
`research_workbench.research.artifact_client.EngineClient`.
`research_workbench.research.engine_client.EngineClient` remains an eager,
bounded compatibility helper; it materializes all formats and is not the
production file receiver. Shared app/config/lifecycle are owned by T04.

The following composition runs inside T04's process/data-directory lock and
private directory/configuration checks. The read-only schema/pending-marker
gate must run before auth/bootstrap, WAL, schema or maintenance writes. It
accepts a new empty deployment; existing v1/v2 requires offline migration.

~~~python
from time import time

from research_workbench.archive_contract import (
    ARCHIVE_MIGRATION_PENDING,
    require_archive_schema,
)
from research_workbench.auth import (
    AuthService, AuthStore, require_admin, require_member,
)
from research_workbench.config import authentication_config
from research_workbench.research import (
    RemoteDispatcher, ResearchConfig, ResearchService, ResearchStore,
)
from research_workbench.research.artifact_client import EngineClient

config = workbench_config
if (config.data_dir / ARCHIVE_MIGRATION_PENDING).exists():
    raise ValueError("offline archive candidate validation remains pending")
require_archive_schema(config.database, website=True)

auth_store = AuthStore(config.database, clock=time)
auth = AuthService(authentication_config(config), auth_store)
auth.initialize()
store = ResearchStore(
    config.database,
    member_resolver=auth_store.require_active_member,
    config=ResearchConfig(
        artifact_root=workbench_config.artifact_root,
        report_retention_seconds=workbench_config.report_days * 86400,
        study_retention_seconds=config.study_days * 86400,
        audit_retention_seconds=config.audit_days * 86400,
        max_active_jobs=config.global_active_limit,
        deletion_journal=config.revocation_dir / "research-deletions.jsonl",
    ),
    clock=time,
)
require_archive_schema(config.database, website=True)
store.prune()
store.process_artifact_operations(limit=20)
client = EngineClient(config.engine)  # None: history-only
dispatcher = RemoteDispatcher(store, client, clock=time)
service = ResearchService(
    store, member_dependency=require_member, admin_dependency=require_admin,
    worker=dispatcher,
)
app.include_router(auth.router)
app.include_router(service.router)
~~~

Initialize auth in the same website database first. The actual member resolver
uses the supplied connection, so current membership/limits are re-read inside
the same BEGIN IMMEDIATE transaction as job creation, quota reservation,
confirmation key and outbox insertion. HTTP auth/CSRF is mandatory; default
dependencies deny access. No request accepts a browser-supplied owner identity.
The dispatcher needs start/stop under the same instance lock. Startup and
periodic maintenance call prune() then process_artifact_operations(limit=20);
maintenance resumes cleanup without starting another research query.

## Owner access and explicit administrator supervision

Existing owner browser paths and DTOs are retained: studies and their jobs,
explicit retry, GET/HEAD report.html/pdf/json with download=1, personal usage,
admin queue and per-Beijing-acceptance-day usage. Ordinary routes always enforce
current membership, stable owner and parent checks; there is zero admin
write/delete bypass and no owner-route privilege shortcut.

Archive v3 additionally allows active administrators audited, read-only
inspection of undeleted retained questions and online/cold research reports
through explicit routes:

- `GET /api/admin/research/records` and
  `GET /api/admin/research/records/{job_id}`: retained question/job metadata.
- `GET /api/admin/research/reports` and
  `GET /api/admin/research/reports/{report_id}`: report metadata.
- `GET|HEAD /api/admin/research/reports/{report_id}/report.{html|json|pdf}`:
  the selected available format, including cold archives.

The target member may be disabled; the acting administrator must be active.
Audit actions are `job.admin_read` / `report.admin_read` with actual actor,
target owner and artifact format, never question/report bodies. Owner deletion
immediately denies all roles, before physical purge completes. No administrator
content mutation route exists. This research-only supervision does not extend
to Personal Agent conversations, scratchpads or memory; see the
[privacy contract](../docs/contracts/domain-auth-rbac-privacy.md).

Report quality, generation status and missing PDF remain separate. JSON/HTML/PDF
are formats of one report. JSON is served without reserializing archived engine
bytes. Public Pages/frontend files are outside this module's delivery surface.

## Acceptance, delivery and accounting

One website transaction stores an immutable execution identity (the job UUID),
common request digest, generation configuration and fixed expiresAt alongside
the job/charge. No network call happens inside that transaction. Duplicate
confirmation and in-flight merging stay within the same owner/study. A successful
report is never implicitly reused; explicit generation/retry is a new attempt.
New execution requests reserve a five-minute clock-skew margin (`787afd43`).

The durable outbox contains IDs, hashes and operational metadata, not another
copy of the question/report. Questions are read from their original owned jobs.
A persisted lease/token prevents stale dispatchers applying responses. Every
uncertain retry GETs the original ID before PUTting the same immutable request;
it never allocates another execution ID.

attempted is persisted before possible sending. Timeout, unavailable network,
malformed response or a lone 404 is not proof of non-execution and does not
refund. Only authenticated rejection or terminal proof of no start refunds
once. Confirmed failure after start stays charged. Deletion preserves charges
and confirmations. Creating a study costs no generation quota; personal daily
and concurrency limits aggregate all studies.

Metadata must match ID/digest/config and protocol version. revision and started
cannot regress; terminal states cannot become active again. Identical revisions
cannot change content. Repeated metadata does not invent progress timestamps.

## Streaming file publication

The production EngineClient uses only the fixed configured origin, no redirects,
ambient proxies or browser Cookie/Origin (including injected server cookies).
Artifacts use fixed execution ID/allowlisted format endpoints; returned arbitrary
paths/URLs are rejected. Protocol version, content type, Content-Length,
ETag/SHA-256 and actual bytes must match the accepted manifest. Each format is
bounded by the shared 64 MiB limit; HTML+JSON are required and PDF is optional.

`artifacts(snapshot)` returns a lazy selected-format source. Calling that source
with a format yields `artifact_chunks(snapshot, fmt)`, whose HTTP stream uses
`response.iter_bytes(chunk_size=65536)`. The adapter does not accept a
`chunk_size` keyword itself. Chunks stream directly to private staging files
under `artifact_root`, without a SQLite write lock or eagerly loading all
formats into memory.

Persist receive intent, stream/verify/fsync files and directories, then acquire
the shared `artifact_operation_lock` before immutable publication and the short
catalog transaction. Recheck owner/parent, lease, member/revocation, deletion,
execution/revision and original completion/cutoff. Commit catalog/artifact
references, job, ledger and delivery state before ACKing the same execution.
The file lock precedes the short catalog transaction; deletion commits durable
denial and releases the SQLite writer before waiting for physical purge.

Files are immutable, private and outside every static root:

    artifact_root/objects/<report_id>/<sha256(report_version)>/report.<format>

Hash report_version's UTF-8 bytes; never use raw version text as a path.
Directories are 0700, files 0600. Relative generated keys only; no symlink,
hardlink, traversal, external URL or compressed SQLite payload storage.
A catalog-commit failure leaves recoverable verified files with no ACK;
retry validates them under the same operation, without regeneration.

## Restart, cancellation, deletion and retention

Website restart resumes mapped work. recover_interrupted() is a compatibility
guard returning zero, not permission to fail/re-execute remote tasks. Engine
interruption is accepted only from an authenticated terminal snapshot.
ACK clears engine bytes while retaining an execution tombstone. Lost ACK is
retried after the website commit. An old backup missing an ACKed report must
not regenerate it.

Disable blocks access immediately, stops unsent dispatch and cancels/reconciles
in-flight work on the trusted internal interface. Re-enabling never reverses
cancellation. External calls stop at safe engine boundaries. Logout preserves
accepted jobs; session expiry affects access, not execution cancellation.

Late results recheck deletion/cancellation and current membership before commit.
Execution mappings survive content deletion to finish cancellation/ACK.
Study deletion requires terminal children and covers online/cold descendants.
Natural job/study-history cleanup never cascades the retained report catalog;
the independent owner archive directory preserves deletion rights.

Archive v3 has a fixed **30-day online window**: `ONLINE_REPORT_DAYS = 30`,
`30 * 86400` UTC seconds from verified engine `finishedAt`, policy
`report-online-30d-v1`. Owner GET/HEAD returns `410 report_archived` at or after
the cutoff, even before maintenance marks it archived. Download/read/re-enable
time never resets the clock. Undeleted cold reports remain available through
explicit read-only admin routes and remain deletable by the owner. Natural
expiry archives metadata; it does not purge cold report files.

`report_days` is only a compatibility config key constrained to `30`.
Other current defaults are `study_days=180`, `audit_days=90` and
`global_active_limit=10`. Study retention protects active work/readable reports;
capacity never evicts promised reports early. Due maintenance needs no browser.

## Archive Schema v3 migration and recovery

`wb_research_meta.version = 3`. The composed website has **19 tables**.
Historically v1 -> v2 added `wb_research_deliveries`; v2 -> v3 added
`wb_research_reports`, `wb_research_artifacts` and `wb_artifact_operations`.
Global `PRAGMA user_version` is untouched. IDs, ownership, unique research
ledger/confirmation facts, original file bytes and compatible auth sessions
are preserved; no second account/quota database is introduced.

Normal startup refuses schema v1/v2 and rejects
`<data_dir>/archive-migration-pending.json` before writes. An empty new
deployment initializes v3. Existing data uses only the offline isolated
candidate sequence `stage_legacy_catalog` -> `verify_legacy_catalog` ->
`finalize_legacy_catalog`: export surviving original bytes to private immutable
files, verify ownership/accounting/deletions and all format hashes, then clear
legacy SQLite `report_json/html/pdf` blob columns to `NULL` in the candidate.
T04 removes the pending marker only after complete permission/integrity checks.
Never remove the marker manually or migrate during application startup.

Drain legacy jobs/unfinalized deliveries, hold the quiescent source lock,
prevent automatic restart and take a fresh consistent backup before real
migration. Never run old/new schedulers against the same business database.
Pre-v3 and legacy local-worker binaries refuse schema v3 and are unsafe
rollbacks; do not point them at the v3 database or overwrite new work with a
pre-migration snapshot.

The fsynced private append-only deletion JSONL still accepts original v1 facts.
New facts may include execution ID/digest/config/expiresAt, hashed confirmation
identity and original accounting day/time/IDs/outcome, never question bodies.
Conflicts fail closed. Study deletion records child facts first. Replay the
latest independent journal for every restorable backup; do not replace it with
the old snapshot's journal. Unknown historical facts cannot be reconstructed.

Backups require a fixed SQLite catalog snapshot plus its referenced immutable
files/hashes, latest deletion/revocation and execution facts, using the shared
artifact lock. Restore applies newer deletion/member/ledger/execution facts
before making content readable. Disaster restore revokes sessions; normal
migration preserves them. Old cleared/deleted content stays absent.

Authoritative details: [ARCHIVE_STORAGE_V3.md](ARCHIVE_STORAGE_V3.md),
[RESEARCH_ARCHIVES_V3.md](RESEARCH_ARCHIVES_V3.md),
[ARCHIVE_MIGRATION.md](ARCHIVE_MIGRATION.md),
[ARCHIVE_BACKUP.md](ARCHIVE_BACKUP.md).

## Evidence and limits

Frozen synthetic v1 SQL fixtures and their hashes remain migration evidence,
not live member data. Controlled tests exercise real TCP/HTTP, separate website
and engine SQLite stores, exact 30d access, owner/admin/disabled/anonymous
GET/HEAD, streaming integrity, deletion/publish/backup races, recoverable purge,
old sessions/bytes/ledger and uncertain execution/refund/ACK semantics.

Module tests use a controlled v1 peer. Complete integration now runs the website
and the execution package installed from this repository over actual loopback TCP
in separate environments, using isolated synthetic identities and data. It retains
lost-receipt, restart, interruption, cancellation, integrity, accounting and cleanup
checks.
The additional installed-runner test invokes unchanged run_query, HTML and PDF;
only external source/model HTTP responses are controlled.
See ../engine/README.md and ../engine/MIGRATION.md for provenance and limits.
This does not certify real GitHub OAuth, model quality or a production transition.

The current Archive v3 GET verifies a selected file before sending it, so that
format is read twice with bounded memory; HEAD reads no payload. Single-pass
delivery, conditional ETag and Range are future work frozen in the
[storage contract](../docs/contracts/storage-and-agent-contracts.md), not a
claim about this implementation. Controlled tests do not certify real GitHub
OAuth, fixed-domain deployment, paid model behavior or production migration.
This document authorizes no live service, data, OAuth, DNS or deployment change.
