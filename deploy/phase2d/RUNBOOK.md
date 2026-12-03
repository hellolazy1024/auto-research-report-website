# Phase 2D controlled deployment and recovery

This bundle is a reviewable patch set against the sanitized production snapshot
`p2d-runtime-prod-ref.txt`. It does not apply patches or operate production services.
Apply from `/root/workbench` with `patch --dry-run --fuzz=0 -p1` first, then `patch --fuzz=0 -p1` during
an offline maintenance window. Preserve the previous release, config and bundle.
Never paste site.json, environment dumps, HTTP headers, request bodies or exception
tracebacks into tickets or terminal transcripts.

## Contracts and deployment prerequisites

* The actual recovery marker is `data/recovery-block-generations.json`, imported
  by `archive_backup.py` from `archive_contract.py`. Its presence blocks generation;
  it is **not a substitute for stopping every writer or denying ingress**.
* The production v3 fixture has 20 tables. Workspace adds four and Control Plane
  adds twelve: the candidate must have the exact 36-table set. Migration uses
  `migrate_control_plane_to_v4`, which retains Archive v3 and Auth v3 identities.
* `wb_agent_meta` is keyed by owner, not configuration key. Six quota **columns**
  are seeded with INSERT OR IGNORE for every existing member: 100 turns/day,
  `daily_turn_limit = 100`, `daily_token_limit = 1_000_000`,
  `daily_cost_nusd_limit = 5_000_000_000`, `execution_limit = 1`,
  `stream_limit = 2`, `burst_60s_limit = 30`. Seed only active members;
  existing custom rows remain authoritative. Verification checks all six exact
  values for newly seeded owners and validates custom rows without replacing them.
* Python wrappers are stdlib; migration and private replay require the reviewed
  release's installed `research_workbench` package or its `server/src` on PYTHONPATH.
  CLI help is checked before `migrate-v4`, `backup-v4`, `restore-v4`, and `verify-v4`.
  Native failures never trigger a standalone retry. Every native call validates
  the single-line JSON envelope: `schema_version`, `operation`, `ok`, `dry_run`,
  `changed`, `code`, `recovery_ready`, and `result`. Native exit statuses propagate:
  0 success, 2 arguments, 3 unsafe paths/permissions/conflicts, 4 SQLite/schema/FK/FTS,
  5 manifest/hash/revocation integrity, 6 lock/quiescence, 7 recovery pending,
  8 I/O/resource failure. Standalone wrapper failures use exit 1.
  The portable `phase2d-multidb-v1` bundle contains config and a `native-v4/`
  snapshot when available. Its manifest pins the native manifest digest; restore
  passes that SHA-256 with `--manifest-sha256` and checks `manifest.sha256` when
  present. A portable-only older bundle uses standalone restore. Native restore
  always targets a fresh private directory before the wrapper replaces live files.
* Run offline as the authorized operator or as the DB owner, `workbenchapi` in
  this deployment. Root execution preserves existing destination file ownership
  and gives new private data directories/files their destination parent ownership.
  A non-root operator must be able to replace the selected config/release entries.
  Alternatively stop/start supervisor as a privileged operator and run the data
  wrappers as `workbenchapi` with `--skip-service-control`. Arrange a dedicated private backup
  and receipt directory owned by that identity. The existing root-owned `backups/`
  directory is not directly writable by it.
* Existing config ancestors use execute-only ACLs; do not remove those ACLs.
  Existing execute-only config parents are accepted without changing their ACL.
  If the service identity cannot replace site.json there, use an explicitly staged
  private directory and install the verified file atomically as the operator, with owner
  `workbenchapi:workbenchapi` and mode 0600. No secret literals belong in supervisor.
* The rollback target release must understand v4 authorization fences and the
  recovery block. Rolling back application code must not downgrade authorization
  columns or erase accounting. A pre-v4 DB is explicitly migrated before latest
  facts are replayed; an incompatible old release is not a supported rollback.
* Stop API, background workers, cron writers and ingress before a live drill.
  `--skip-service-control` is an operator assertion that this has already happened.
  Multi-DB consistency relies on this offline boundary. Remote Engine reconciliation
  and fencing must be completed before reopening external generation ingress.

## Bundle changes and startup self-healing

1. `bootstrap-pod-runtime.sh.patch` uses the existing `plain_dir` helper to create
   `data/private-agents` with owner `workbenchapi:workbenchapi`, mode 0700 and the
   same ACL policy as data/revocations. Existing offline `private_tree "$WB/data"`
   repairs descendant modes/owners; the already-running path avoids recursive
   mutation. Install `check_v4_startup.py` under `/root/workbench/scripts/` as reviewed
   code, root-owned and not writable by the service. After migration, create the
   empty root-owned `config/phase2d-v4-required` marker to activate the startup gate.
   The gate uses release Python and reads schema metadata only. `--no-start` repairs
   metadata; a subsequent normal start runs the v4 gate.
2. `workbench_rootfs.py` already binds `data` and `revocations` writable and binds
   releases, scripts, bin and config read-only. No nested private-agents bind is
   needed. `run_workbench_network.py.patch` checks the inherited mount flags and
   creates/removes a private probe under both paths **as workbenchapi after chroot**.
   Existing read-only code and host isolation checks remain in place.
3. The network patch permits API loopback connections to the engine (8768),
   bridge (18081), and connection replies before rejecting other API IP traffic. The baseline
   firewall allowed general public web access; a CONNECT allowlist alone did not
   prevent bypass. API HTTPS now must use `http://127.0.0.1:18081`, the existing
   bridge to `/root/workbench/run/egress/github-oauth.sock`. Engine/tunnel rules are
   unchanged. The API needs no DNS: the host-side gateway runs as workbenchegress
   outside this namespace and resolves destinations there. The namespace DNS
   allowance explicitly excludes the API UID. All UID-specific accept rules
   precede that UID's reject rule. The rootfs check expects direct API GitHub access to fail; test proxy
   connectivity separately after the bridge starts.
4. `egress-and-supervisord.patch` keeps only GitHub authorities by default. Add
   `--enable-answer-llm-egress` and/or `--enable-decisionrag-egress` to the **outer**
   gateway command when enabling a provider. Both providers use `opencode.ai:443`.
   The complete allowlist is exactly `github.com:443,api.github.com:443,opencode.ai:443`
   when either provider is enabled. No wildcard, raw IP or alternate port is accepted.
   The gateway rejects numeric client authorities, resolves each allowed hostname
   once, rejects any non-public/multicast answer (including mixed DNS answers),
   then sends a pinned numeric CONNECT authority to its trusted upstream proxy.
   TLS still uses the original hostname end to end. The upstream at 18080 must
   support numeric CONNECT authorities; validate this during the offline canary.
   The inner bridge remains transport-only. Reload/restart
   the outer gateway for flag changes. Never add a fallback direct connection.
5. Outer isolation shutdown remains 660 seconds, inner API/engine 270, gateway
   and bridge 15. The runner's 240-second graceful drain fits the inner budget.
   Keep TERM, group shutdown, bounded rotated stdout/stderr files, `env -i`, and
   runner access logging disabled. The comments patch documents these verified
   settings without replacing already-correct values.

The snapshot does not include the original site.json itself, so its precise
16-key inventory cannot be independently reconstructed. `site.v4.example.json`
contains baseline options and the frozen Phase 2D production keys. Public endpoint,
model and proxy values are explicit; private values use `<SET_IN_PRIVATE_SITE_JSON>`.
It is a key reference: copy intended settings, replace private placeholders, and
remove unused options. Use the merged release's `runner --check` before activation.

Owner decision #246 uses the shared `OPENCODE_GO_API_KEY` for both providers:

| Provider | Configuration | Production value |
| --- | --- | --- |
| Answer LLM | `WORKBENCH_ANSWER_LLM_BASE_URL` | `https://opencode.ai/inference/go/openai/v1` |
| Answer LLM | `WORKBENCH_ANSWER_LLM_MODEL` | `deepseek-v4.1-flash` |
| DecisionRAG | `WORKBENCH_SYSTEMONE_ENDPOINT` | `https://opencode.ai/inference/go/systemone/v1/systemone` |
| DecisionRAG | `WORKBENCH_SYSTEMONE_MODEL` | `jev-1.14` |

Leave the provider-specific API key overrides unset so both clients reuse
`OPENCODE_GO_API_KEY`; site.json values do not perform shell variable expansion.
The merged Answer LLM must send the `x-opencode-session` opaque random UUID and
enforce the Go billing source guard. Verify that guard with a synthetic provider response
before reopening generation ingress. The session UUID is metadata, not a secret.

Set `WORKBENCH_SYSTEMONE_PROXY` and `WORKBENCH_ANSWER_LLM_PROXY` explicitly to
`http://127.0.0.1:18081`. The runtime passes each value as the HTTP client's
`proxy` parameter. CONNECT flows through the local bridge, the Unix gateway,
and its upstream at `127.0.0.1:18080`. `HTTPS_PROXY` alone does not wire these clients.
The firewall blocks direct API egress; the gateway permits only the three named
authorities and never falls back to a direct connection.

Track 3 Notes (#244) uses `WORKBENCH_NOTES_SECRETS_FILE` for a private HMAC file,
or `WORKBENCH_NOTES_SECRETS_JSON` for inline secret JSON. Use the file for production
and remove the unused inline placeholder. Set `WORKBENCH_NOTES_PULL_ENABLED = "0"`
by default and `WORKBENCH_NOTES_PULL_PROVIDERS_JSON = "[]"`; configure bounded polling
with `WORKBENCH_NOTES_PULL_INTERVAL_SECONDS` when enabling a reviewed provider.

## Controlled upgrade and canary sequence

From the reviewed repository/release, use explicit absolute paths. The variables
below are operator-selected private staging/backup paths, not secret values:

```sh
umask 077
python3 scripts/phase2d/upgrade.py \
  --data-dir "$DATA" --config "$CONFIG" --revocation-dir "$REVOCATIONS" \
  --backup-dir "$BACKUP" --python "$RELEASE_PYTHON" \
  --artifact-root "$ARTIFACTS" \
  --dry-run --skip-service-control --receipt "$RECEIPTS/upgrade-drill.json"
```

The receipt names the retained 0700 drill workspace. Data, journals and config
are cloned; SQLite main/WAL are snapshotted together, SHM is rebuilt only in the
clone, and changed sources abort the drill. No service or HTTP request runs in a
dry run. Inspect the clone with verify_candidate, then securely retire it under
normal private-backup retention. Drill receipts are the only writes outside staging.
Native commands use `--execute` against this private clone so the drill exercises
real migration, backup and replay. The adapter also supports native `--dry-run`
and validates its `changed=false` and `result.candidate_ready` semantics.
`--artifact-root` defaults to the private config's `WORKBENCH_ARTIFACT_ROOT` when set;
artifacts are cloned and backed up with the data. `--source-commit` accepts the
reviewed 40-hex release commit for native backup provenance.

After the drill passes, deny ingress and stop all writers, verify supervisor shows
STOPPED, and repeat without `--dry-run`, using a fresh backup destination. Optional
`--release-dir` selects candidate source; `--python` selects its installed venv.
The wrapper prepares/migrates/verifies the candidate; it does **not** switch a live
release symlink. Activate the reviewed release and staged config only after success.
Keep ingress closed until health and reconciliation pass. On failure the generation
block remains. Do not delete it merely to make a readiness check green.

```sh
python3 scripts/phase2d/verify_candidate.py \
  --data-dir "$DATA" --config "$CONFIG" --revocation-dir "$REVOCATIONS" \
  --expected-members 4 --expected-admins 4 --expected-local-creds 1 \
  --expected-audit-rows 32 --runner-check --receipt "$RECEIPTS/verified.json"
```

Replace example baseline counts with the preflight inventory. `--runner-check`
validates the full installed runtime config/assets; normal verification validates
runner key contracts when importable. Both keep child output private. After start,
use `--check-http-url http://127.0.0.1:8767` for /healthz and /readyz status checks.

Enable in this order, checking readiness and rollback evidence between stages:

1. v4 schema, roles/authz fences and default quota rows; all optional workers disabled.
2. Agent/FTS5 for one test owner; check indexing, owner isolation, budget enforcement
   and `/api/admin/workers/health` with an authorized admin client. Do not log its PAT.
3. Optional Answer LLM with approved model/key, strict ZDR policy and explicit proxy;
   enable its gateway flag. Test a synthetic prompt and watch only status/latency.
4. Optional DecisionRAG/SystemOne with the same `OPENCODE_GO_API_KEY`, the frozen
   endpoint/model and explicit proxy. Its gateway flag enables the same authority.
5. Optional Notes Pull Sync with scoped credentials, private HMAC secret file,
   replay-safe source identity and bounded polling. Its HTTPS host needs a separate
   reviewed gateway rule; this bundle does not permit arbitrary notes hosts.

Monitor /readyz, authenticated worker health, error counters, disk headroom,
private directory modes, usage/charge counts and backup completion. Run the
sentinel against API, supervisor, uvicorn stdout/stderr and saved JSON health
payloads using **synthetic**, never real private content as test canaries:

```sh
python3 scripts/phase2d/log_sentinel.py --self-test
python3 scripts/phase2d/log_sentinel.py --logs "$LOG1" "$LOG2" "$HEALTH_JSON" \
  --canary-file "$CANARIES" --receipt "$RECEIPTS/log-scan.json"
```

Exit 1 means a leak or an unreadable/invalid input; it never means success.
Findings contain only path, line, fixed rule name and canary-ID digest. Generic
patterns cannot identify every possible private sentence; canary coverage is required.
Rotate files larger than 128 MiB before scanning. Keep canary files 0600.
The sentinel detects inline `WORKBENCH_NOTES_SECRETS_JSON`, legacy
`WORKBENCH_NOTES_HMAC_SECRETS`, `OPENCODE_GO_API_KEY`, Authorization bearer headers,
`X-Notes-Signature`, PATs and Cookies. Note bodies, prompts and responses require
synthetic content canaries. An `x-opencode-session` UUID alone is allowed metadata.

For pod recreation, first use bootstrap `--no-start`, inspect owner/modes without
reading file contents, then start normally with the v4-required gate. Run
`run_workbench_network.py --check-rootfs`, recheck 36 tables, private owner DB
access and both health endpoints. Confirm code/config mounts are still read-only,
unknown proxy CONNECT authorities return 403, and direct API egress is denied.

## Nine-step emergency rollback

Run the exact command first with `--dry-run`, using a fresh immutable receipt name:

```sh
python3 scripts/phase2d/rollback.py \
  --data-dir "$DATA" --config "$CONFIG" --revocation-dir "$REVOCATIONS" \
  --backup-dir "$BACKUP" --previous-release "$PREVIOUS_RELEASE" \
  --artifact-root "$ARTIFACTS" \
  --current-link "$CURRENT_LINK" --skip-service-control \
  --dry-run --receipt "$RECEIPTS/rollback-drill.json"
```

After stopping writers and closing ingress, remove `--dry-run` for execution.
Omit both release arguments for a data-only drill. The current-link entry is the
only deliberate symlink exception; its parent and target are validated. Restore
writes use explicit roots, atomic per-file replacement and the generation block;
there is no claim of cross-filesystem atomicity.

1. Quiesce writes and persist both `recovery-block-generations.json` and
   `restore-pending.json`; the latter also prevents application startup. A
   directory lock prevents concurrent rollback invocations.
2. Snapshot latest control/private DBs, cold files and every deletion/revocation
   journal into a retained private preservation directory **before restore**.
   Validate complete journal framing/checksums; a damaged tail stops the rollback.
   Fsync the snapshot files, directory entries, and SHA-256 manifest. Atomically
   publish `data/.rollback-state.json` (0600) with the rollback ID, absolute 0700
   preservation path, snapshot manifest hash, backup path/hash, target roots,
   phase, and start time. Keep this authoritative pointer throughout replacement.
   On retry, validate it and resume from that original snapshot without taking a
   new one. Missing, corrupted, linked, or hash-mismatched evidence, or a different
   target, causes refusal with both fences retained. Do not delete the journal.
3. Validate the complete backup manifest: every file digest, required DB/config,
   no unlisted files, traversal, links, duplicate entries or WAL/SHM artifacts.
   Exercise full replay on disposable copies and verify integrity/FKs before
   changing the release, config, or any live DB; incompatible dependencies fail here.
4. Atomically switch the explicitly supplied prior-release link and restore site.json.
5. Restore the consistent multi-DB/files set, removing newer WAL/SHM/journal files
   before replacing each database. The recovery block remains throughout.
6. Union journals without deleting or reordering existing facts. Replay current
   member parent rows first (including post-backup accounts), then current
   roles, disabled members, monotonic authz epochs, credential revocations and
   latest accounting/job/delivery records. Missing current auth sessions/PATs are
   revoked, OAuth state is discarded, rotated local credentials stay current.
   Replay explicit permanent deletions with `purge_deleted_report` and rebuild
   FTS. Retention expiries remain separate: `reason='expired'` invokes
   `apply_report_cold_archive` / `sweep_expired_reports`, removes raw excerpts,
   and preserves permitted user notes, memories and summaries. In this schema,
   cold report state is `archive_state='archived', content_state='unavailable'`
   and private source state is `summary_only`; expiry never becomes `deleting`.
   An absent catalog row alone blocks content access without inventing a
   permanent deletion or purging retained notes. Cold files follow the latest preserved snapshot, never stale backup
   payloads. Unknown journal kinds/schema differences fail closed for operator review.
   Native restore receives `--current-data-dir` pointing to the latest preserved
   data and repeatable `--preserve-revocations-from` roots, including the preserved
   authority. Supply additional retained authorities with the wrapper's repeatable
   flag. Chained `revocations.jsonl` logs belong to Track 1's merge/replay helpers;
   standalone journal merging handles retained legacy journals only. When installed,
   `revocation_log.replay_revocations()` and `recovery_ready()` gate completion.
7. Enforce data/revocation/private directory 0700 and file/config/journal/archive 0600.
8. Check every DB integrity/FK, checkpoint and close SQLite, verify no WAL/SHM remains,
   verify authorization floors and revocations. Mark the journal `verified`.
   Remove both fences after these
   checks, then optionally start/probe services (/readyz intentionally rejects
   requests while blocked). A start/probe failure reinstates the block and stops
   the service. Ingress remains operator-fenced until external reconciliation completes.
9. Publish the 0600 write-once JSON receipt. A publication failure reinstates
   the generation block and stops the service. All nine steps are present; failure marks subsequent steps skipped.
   Remove the active rollback journal only after successful verification and receipt
   publication; preserve both source backup and latest-fact snapshots until retention
   permits cleanup. Failed receipt publication retains the journal and both fences.

A failed rollback never automatically resumes writes. Its receipt uses fixed error
codes, not exception messages. Inspect metadata and the retained evidence privately,
repair the cause, and repeat the same target with a new receipt path. The original
preservation snapshot remains authoritative across retries, including interruptions
after database replacement. Do not mix individual databases
from different backups or discard newer revocation facts to force a successful run.
