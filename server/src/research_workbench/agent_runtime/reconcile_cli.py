"""Content-free, single-call administrative write-off; inspection is read-only."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from time import time

from ..agent_storage.control_schema import (
    AGENT_CALL_WRITE_OFF_PREFIX,
    ControlPlaneStore,
    _open_control,
    verify_control_plane_v4,
)
from ..agent_storage.user_kb_store import UserKBStore
from ..site_budget import SiteBudget
from .ledger import AgentLedgerManager
from .sse import AgentRuntimeError


class _ReconciliationStore(ControlPlaneStore):
    """Explicit maintenance binding: verify, never bootstrap or replay mutations."""

    def __init__(self, database_path, *, clock=time):
        self.database_path = Path(database_path).absolute()
        self.clock = clock
        verify_control_plane_v4(self.database_path)

    @contextmanager
    def connection(self):
        with _open_control(self.database_path) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db


class _RedactedParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2)

    def exit(self, status=0, message=None):
        if status:
            print(json.dumps(dict(ok=False, error_code="invalid_arguments")))
            raise SystemExit(status)
        super().exit(status, message)


def inspect_candidates(database_path, *, min_age_seconds=900, clock=time):
    """Return opaque digests and accounting fields only; no private DB is opened.

    Candidates still require the private terminal-state gate during apply. The
    digest is deliberately not an accepted apply target; use the known internal
    call ID from the approved incident record, never guess it from user content.
    """
    if min_age_seconds < 300:
        raise ValueError("minimum age must be at least 300 seconds")
    now = clock()
    with _open_control(Path(database_path).absolute(), readonly=True) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        rows = db.execute(
            "SELECT c.call_id,c.created_at,c.updated_at,l.state,"
            "EXISTS(SELECT 1 FROM wb_agent_stream_leases s WHERE s.turn_id=c.turn_id AND s.lease_until>?) "
            "FROM wb_agent_calls c JOIN wb_agent_usage_ledger l ON l.turn_id=c.turn_id "
            "WHERE c.state='sent_unknown' AND c.created_at<=? AND c.updated_at<=? "
            "AND NOT EXISTS(SELECT 1 FROM wb_runtime_meta w WHERE w.key=?||c.call_id) "
            "ORDER BY c.created_at,c.call_id",
            (now, now - min_age_seconds, now - min_age_seconds, AGENT_CALL_WRITE_OFF_PREFIX),
        ).fetchall()
        return dict(
            mode="inspect",
            min_age_seconds=min_age_seconds,
            candidates=[
                dict(
                    call_ref=hashlib.sha256(row[0].encode()).hexdigest(),
                    call_state="sent_unknown",
                    age_seconds=int(now - row[1]),
                    turn_state=row[3],
                    active_stream_lease=bool(row[4]),
                )
                for row in rows
            ],
            agentRunning=db.execute(
                "SELECT count(*) FROM wb_agent_usage_ledger WHERE state='running'"
            ).fetchone()[0],
        )


def main(argv=None):
    parser = _RedactedParser(prog="agent-reconcile", description=__doc__, allow_abbrev=False)
    parser.add_argument("--database", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--inspect", "--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--call-id")
    parser.add_argument("--approval-ref")
    parser.add_argument("--reason")
    parser.add_argument(
        "--confirm-upgraded-writers",
        action="store_true",
        help="Confirm all control-database writers are upgraded or stopped; keep old writers stopped",
    )
    parser.add_argument("--min-age-seconds", type=int, default=900)
    args = parser.parse_args(argv)
    if args.min_age_seconds < 300:
        parser.error("--min-age-seconds must be at least 300")
    if args.apply:
        if not all(
            (
                args.data_dir,
                args.call_id,
                args.approval_ref,
                args.reason,
                args.confirm_upgraded_writers,
            )
        ):
            parser.error("apply prerequisites missing")
    elif any(
        (args.call_id, args.approval_ref, args.reason, args.data_dir, args.confirm_upgraded_writers)
    ):
        parser.error("write-off parameters require --apply")
    try:
        if args.apply:
            store = _ReconciliationStore(args.database)
            store.site_budget = SiteBudget(store)
            ledger = AgentLedgerManager(store, UserKBStore(args.data_dir.absolute()))
            result = ledger.write_off_unverifiable_cancelled_call(
                args.call_id,
                approval_ref=args.approval_ref,
                reason=args.reason,
                min_age_seconds=args.min_age_seconds,
            )
            result = dict(mode="apply", **result)
        else:
            result = inspect_candidates(args.database, min_age_seconds=args.min_age_seconds)
    except (AgentRuntimeError, ValueError, sqlite3.Error, OSError) as exc:
        # Never echo a path, SQL, identity, operator reason, or database content.
        code = exc.code if isinstance(exc, AgentRuntimeError) else "reconciliation_refused"
        print(json.dumps(dict(error=code)))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
