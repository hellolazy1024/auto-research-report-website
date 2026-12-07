# Phase 2D Track 1 storage and recovery contract

The public import surface is `research_workbench.agent_storage`. It includes the
quota policy and seeder, revocation types, receipts and errors, `record_revocation`,
`replay_revocations`, `recovery_ready`, `note_revocation_identity`, writer metrics,
`ColdArchiveError`, `PrivateJournalError`, `ColdSessionRecords`,
`iter_cold_session`, `load_cold_session`, `archive_inactive_sessions`, `verify_v4`
and `OperationReceipt`. Existing storage exports remain available.

## Permanent facts and read gates

The seven revocation kinds are `report`, `note`, `memory`, `session`, `kb_node`,
`pat` and `role_epoch`. Authorization and optimistic version validation precede
the durable append. Append precedes the deletion or authorization transaction's
commit. `record_revocation` does not open a control or private business database,
so callers may use it inside an already owned transaction. An identical event ID and fact returns
`appended=False`; conflicting reuse fails with `RevocationConflictError`.

Frames are canonical, checksummed JSONL, bounded to 16 KiB and chained to a durable
head. Opaque selectors protect external note IDs and caller event keys. Frames
contain no note content, report content, PAT secrets or credential material.
A valid fsynced tail can be adopted after an interrupted head update. Corruption,
truncation, inconsistent deployment identity and lost enrolled logs fail closed.
Existing private v1 journals and research study/job/report/conversation journals
remain authoritative and are imported idempotently. Natural expiry remains
distinct from permanent deletion.

Private pool open and every outer checkout replay facts before exposing the
connection. Transactional `@revocation-v1:` cursors detect same-inode rollback;
denial-effect checks also detect old content accompanied by a copied cursor.
Control-plane, auth and research entry points use the control read gate. Replay
applies control effects first, then private SQL, FTS, cold files and report
artifacts. Full role/status snapshots and authorization epochs are enforced after
control DB rollback. Permanent tombstones prevent later higher-version upserts.
`recovery_ready` verifies without repairing. Every public control/auth/research
connection and private pool open/checkout rejects any `restore-pending.json`
directory entry, including a dangling symlink, with `recovery_pending`. Offline
replay uses internal connections; `verify-v4 --replay --execute` clears a regular
pending marker only after verification and source-stability checks succeed.

Each authority contains an append-only enrollment stream, `streams.jsonl`, and
its atomically replaced/fsynced `streams.head.json`. Enrollment uses the same
canonical 16 KiB SHA-256 frame envelope as revocations: stream UUID, gapless
sequence starting at 1, genesis zero digest, previous digest, payload byte count,
event and frame digest. Each fact binds the deployment, stream name (`control`
or `owners/<uuid>`) and enrolled stream UUID. Names and stream UUIDs cannot be
reused. `streams.json` is only a checked materialization of this history; its
generation and digest must correspond to a verified prefix. History is never
overwritten. Missing files on an existing deployment require recovery.

The control `head.json` independently retains the enrollment cursor under
`enrollment` (stream UUID, sequence and digest). Every snapshot verifies both
heads against the enrollment chain, and validates every enrolled stream even
outside the requested owner scope. A newer control anchor rejects an older or
forked registry before replay or restore can expose data. A complete fsynced
crash tail may advance the enrollment head, control anchor and materialization;
read-only readiness instead reports recovery pending. Partial tails fail closed.

Control `wb_runtime_meta` and owner `note_sync_cursors` also persist the applied
enrollment stream cursor under `@revocation-v1:cursor:<stream UUID>`. Database
cursors and backup manifests therefore witness enrollment independently of its
files. A shorter or divergent chain fails with `checkpoint_mismatch`; a missing
witnessed stream fails closed. Merge validates every input before importing its
facts, rejects forks sharing a stream UUID, preserves the destination history,
and appends missing enrollments, including empty streams. It never drops an
enrolled stream. The authority must remain outside the DB rollback set.

Logout-all, both administrator CLIs (including legacy `bootstrap --rotate`),
administrator disable/password rotation, member role/status edits and
epoch reconciliation share the same authorization-snapshot helper. After guards
and SQL changes succeed, it durably appends `(min_epoch, role, status)` before the
SQLite writer commits, resolving the authority through `recovery-layout.json`.
Denied and absent-member mutations append no new facts.

Erasure follows exact typed provenance, foreign keys and structured JSON identity
fields. A target ID appearing in prose or an arbitrary JSON string is not evidence
of a copy. Opaque selectors are compared against the same domain-separated hash
of structured reference identities, including after the original object is gone.
Source references resolve through source keys and explicit source types; a URL
source key `a` never aliases report ID `a`. Hot and cold provenance joins retain
these types. Tainted turn/message/tool/event targets resolve to sessions in SQL
through indexed keys and temporary tables. Unrelated turns are never collected
in Python; only affected session IDs are returned. Expired report scans and
node deletion are paged, and legacy journal validation spools to disk.
Python JSON inspection uses rowid keyset pages of at most 100 rows, checks cell
sizes in SQL before fetching (256 KiB maximum), and limits fetched payload pages
to 4 MiB. Oversized structured cells fail with `RevocationReplayError`; free-text
bodies are erased in SQL without being materialized. Cold rewrites use the shared
256 MiB streaming budget.

## Offline operations and receipts

`migrate_v4`, `backup_v4`, `restore_v4` and `verify_v4` default to `dry_run=True`.
The CLI is `python -m research_workbench.operations` with `migrate-v4`,
`backup-v4`, `restore-v4` and `verify-v4`. Mutations require `--execute`.
`backup-v4` requires `--source-commit` with a full lowercase 40-hex commit;
`restore-v4` requires the trusted `--manifest-sha256` and `--revocation-dir`.
`--quota-defaults` requires `--seed-default-quotas`.

Every v4 CLI outcome emits one UTF-8 canonical JSON line, with exactly these keys:

```text
schema_version operation ok dry_run changed code recovery_ready result
```

`schema_version` is 1. Failure `result` is `{}`. `changed` is false for dry runs.
Dry-run `recovery_ready` describes the original destination/source, while
`result.candidate_ready` describes the isolated rehearsal. Dry runs exercise real
migration/replay/backup/restore on scratch copies without changing source DB,
WAL, SHM, journals, quotas or independent versions. `verify-v4` is read-only unless
both `--replay` and `--execute` are present.

| Exit | Meaning |
| --- | --- |
| 0 | Success; executed restore additionally completed replay and readiness |
| 2 | Invalid arguments, quota defaults or receipt syntax |
| 3 | Unsafe path, permissions, target conflict or deployment mismatch |
| 4 | SQLite schema, integrity, FK or FTS failure |
| 5 | Manifest/file checksum or revocation integrity/conflict failure |
| 6 | Instance/storage lock or writer-quiescence failure |
| 7 | Recovery pending, replay incomplete or required authority missing |
| 8 | Other bounded I/O/resource failure |

Backup holds offline instance/storage and publication fences. SQLite backup
captures committed WAL state for the control DB and every existing private owner,
including disabled and orphan owners. Bundles contain referenced cold archives,
report artifacts, authority logs/heads and stream registry, legacy journals, a canonical
`manifest.json` and `manifest.sha256`; they contain no SQLite sidecars. Directory
and file modes are respectively `0700` and `0600`. Enrollment `streams.jsonl`
is a `revocation_log`, `streams.head.json` is a `revocation_head`, and the checked
`streams.json` materialization is `deployment_metadata`. All three are required
manifest entries; `revocation_cursors` includes the enrollment cursor.

Restore validates inventory, trusted digest, sizes, hashes and path safety before
accessing the target. Copies hash/count bytes while writing pinned staging file
descriptors, fsync, and recheck regular-file status, one link, mode `0600`, size
and SHA-256 from staging before any metadata rebinding or SQLite open. Directory
walks use `O_DIRECTORY | O_NOFOLLOW` with `dir_fd` for source and destination.
Existing databases or foreign sidecars are refused. Current
authorities can be retained through `--preserve-revocations-from`,
`--current-data-dir` and the explicit authority root; authoritative facts survive
failed restore attempts. Browser sessions and transient handshakes are invalidated.
Local credentials are reconciled from current state or disabled when no current
credential source exists. `generation_blocked=True` remains until engine/provider
reconciliation. `restore-pending.json` is removed only after candidate readiness.

Existing `backup`, `inventory`, `local-admin` and archive commands retain their
existing grammar and receipts.

## Quotas, cold payloads and metrics

`AgentQuotaDefaults` is frozen and contains exactly six integer fields. Defaults
are 100 daily turns, 1,000,000 daily tokens, 5,000,000,000 daily nano-USD, one
execution, two streams and a 60-second burst of 30. Consumption limits may be
zero; concurrency and burst limits must be positive. Booleans are rejected.
The seeder accepts a dataclass, complete mapping or `None`, covers every active
member including viewers, skips disabled members, and preserves existing custom,
zero and blocked policies. A caller-owned transaction is protected by a savepoint.

Cold writing streams bounded SQLite rows through redaction and gzip. Limits are
256 KiB per line, 64 MiB decompressed and 16 MiB compressed. Oversized SQLite cells
are rejected before Python fetch. Public corruption/resource errors normalize to
`ColdArchiveError` with the frozen `.code` and content-free messages. The shared
weighted limiter defaults to 256 MiB.

Consume streams inside their context and close materialized payloads promptly:

```python
with iter_cold_session(store, owner, session_id) as records:
    for record in records:
        consume(record)

with load_cold_session(store, owner, session_id) as records:
    consume_all(records)
```

`ColdSessionRecords.close()` clears records and releases capacity idempotently;
context exit and GC finalization also release it. Exceptions and early stream
exit release parser reservations. Caller-created copies are caller-owned memory.

Writer snapshots expose exactly `count`, `busy_count`, `busy_rate`,
`wait_ms_p50`, `wait_ms_p95`, `wait_ms_max`. Outermost write acquisition attempts
count once, including failed acquisitions and rolled-back transactions. Exposed
SQLite BUSY/LOCKED errors count once per transaction; internal busy-handler waits
do not imply an exposed busy error. Quantiles use the latest 4,096 waits; maximum
wait spans the reset generation. Pre-reset transactions cannot repopulate metrics.
Snapshots contain no SQL or content.

## Schema and acceptance coverage

The exact table names and independent markers are in
[the v5 addendum](personal-agent-v5-addendum.md#51-精确表集合与独立版本命名空间):
20-table legacy / 24-table workspace baselines, 36 control-plane v4 tables, and
19 private business tables (the original 15 plus four versioned silent-memory v2 tables),
plus one FTS5 virtual and four shadow tables. The memory migration has its own
`agent_memory_schema` marker; see [silent-memory v2](../silent-auto-memory-v2.md).
Research/archive remains 3, auth 3, workspace 1, workbench `"4"`, private KB 1;
database-wide `user_version` is preserved.

All new Track 1 tests live in `server/tests/phase2d_recovery/`, organized by
migration baselines, sessions/quotas, CLI receipts, frames/legacy journals,
replay/read gates, backup/restore, cold streaming/budget and metrics/schema counts.
The suite uses real SQLite locks, subprocess CLI calls, controlled fault injection
and thread synchronization without timing sleeps. Run it and the storage/auth/
archive/migration/research/notes regressions with `-W error::ResourceWarning`.
