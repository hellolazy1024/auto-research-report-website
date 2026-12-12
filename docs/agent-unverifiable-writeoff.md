# Unverifiable cancelled-call accounting

Run from an installed backend environment with the existing control database and
private data directory. Inspection is the default and uses SQLite `mode=ro` plus
`PRAGMA query_only=ON`; it does not instantiate the application, migrate schemas,
replay revocations, create private databases, or read prompts and messages.

```sh
python -m research_workbench.agent_runtime.reconcile_cli --database /approved/copy/workbench.sqlite3 --check
python -m research_workbench.agent_runtime.reconcile_cli --database /approved/copy/workbench.sqlite3 --apply --confirm-upgraded-writers --data-dir /approved/copy --call-id INTERNAL_CALL_ID --approval-ref OWNER_APPROVAL_EVENT --reason "Provider cannot recover usage for this cancelled request"
```

Inspection prints a SHA-256 call reference, age, ledger state and lease flag.
It is a candidate list, not an authorization or proof of private terminal state.
Apply requires the original internal call ID from the approved incident record;
the digest is not an apply target. Keep identities and user content out of reasons.
The default age is 900 seconds; the enforced minimum is 300 seconds. Both creation
and last state update must each be at least the selected threshold old.

Before the first apply, upgrade every process that writes this control database
to the patched version, or stop all writers for a maintenance window. Apply
requires `--confirm-upgraded-writers` as the operator's explicit confirmation of
that isolation; it does not discover or stop processes. After any write-off, never
restart an unpatched writer against this database, including during code rollback.
Keep writers stopped until the patched release is available. Direct API operators
must enforce the same prerequisite before calling the write-off method.

Argument parsing failures print only
`{"ok": false, "error_code": "invalid_arguments"}` and exit nonzero; neither
stdout nor stderr includes input values. `--help` remains available.

Apply validates a running accounting ledger, a terminal private turn, no active
stream lease, an attached wallet for the same database and an outstanding sent
agent reservation. It closes only the specified call. Other unresolved calls keep
the turn pending. Audit insertion, held release and eligible turn settlement share
one SQLite transaction; any rejection rolls them back. Repeating exactly the same
approval, reason and age threshold is safe. Different parameters are rejected.

The raw `wb_agent_calls.state` remains `sent_unknown`: its zeros are unverified
placeholders, not provider usage or proof that nothing was sent. The immutable
`wb_runtime_meta` entry `agent_call_writeoff:v1:<call_id>` records approval, reason,
timestamp, original call, turn reservation, site reservation and prior held/breach.
The wallet receipt becomes `settled` with `settlement_kind=unverifiable_write_off`
and `usage_verified=false`; zero recorded
usage excludes unknown usage and never claims it was measured. The system absorbs
the unknown liability. Measured usage from other calls remains unchanged, as does
any existing breach flag. Settlement uses `cancelled_usage_unverifiable` even when
the private terminal state was failed or completed.

There is no DDL migration, table rebuild or new CHECK enum. This preserves v4
schema readability, not old-writer safety. An unpatched `mark_call_provably_unsent`
can change a written-off raw call to `not_started`, contradicting its immutable
receipt; an old settlement query may also leave the turn pending. The writer
upgrade/isolation prerequisite is mandatory, including for maintenance tools.
Offline rollback replay preserves only the write-off and site-wallet accounting
namespaces, validates receipts, call/turn state, held and daily totals, and refuses
inconsistent snapshots; unrelated runtime settings retain their backup values.
Use the patched recovery tools and verify before releasing upgraded writers.
Provider reconciliation cannot overwrite a written-off call;
future provider adjustments require a separate reviewed accounting operation.
