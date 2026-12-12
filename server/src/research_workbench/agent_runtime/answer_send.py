"""Synchronous send admission, serialized with durable revocation and DB writers."""

import fcntl
import os
from contextlib import ExitStack, contextmanager

from ..agent_storage import revocation_log as revocations
from ..agent_storage.revocation_log import (
    _authority_lock,
    ensure_control_revocations_replayed,
    ensure_owner_revocations_replayed,
    resolve_recovery_layout,
)
from ..agent_storage.writer_metrics import writer_transaction
from .sse import TERMINAL_STATES, fail


def _legacy_paths(service, owner):
    store = service.kb_store
    paths = {(store.data_dir / "private-agents" / owner / "private-deletions.jsonl", owner)}
    for data in {store.data_dir, service.control_store.database_path.parent}:
        paths.update(revocations._legacy_paths(data, owner))
        # Lock the writer's stable filename even before its first append.
        paths.add((data / "research-deletions.jsonl", None))
        paths.add((data / "revocations" / "research-deletions.jsonl", None))
    if service.research_store is not None:
        paths.add((service.research_store.journal, None))
    return sorted(paths, key=lambda item: str(item[0]))


@contextmanager
def _legacy_send_fence(service, owner, paths):
    """Freeze compatibility writers without running any import under their locks."""
    with ExitStack() as stack:
        for path, source_owner in paths:
            directory = stack.enter_context(
                revocations._directory(path.parent, create=True, private=source_owner is not None)
            )
            # Private writers lock the journal inode; research writers lock the
            # stable sidecar, including for creation/atomic journal replacement.
            name = path.name if source_owner else path.name + ".lock"
            fd = revocations._file(directory, name, os.O_RDONLY | os.O_CREAT)
            stack.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                raise fail("stream_resume_unavailable") from None
        if _legacy_paths(service, owner) != paths:
            raise fail("stream_resume_unavailable")
        yield paths


def _legacy_cursors(paths):
    cursors = {}
    for path, source_owner in paths:
        try:
            with revocations._legacy_snapshot(path, owner=source_owner) as (_, cursor):
                cursors[path, source_owner] = cursor if cursor["bytes"] else None
        except FileNotFoundError:
            cursors[path, source_owner] = None
    return cursors


def _require_replayed_snapshot(service, owner, control, db, layout, legacy_before):
    """Read-only validation under the send fence; never import or apply records."""
    for data in {service.kb_store.data_dir, service.control_store.database_path.parent}:
        revocations.require_no_pending_restore(data)
    current = resolve_recovery_layout(
        service.kb_store.data_dir, revocation_dir=service.kb_store.revocation_dir
    )
    if current != layout:
        raise fail("stream_resume_unavailable")
    if layout["deployment_id"] is not None:
        for connection, private in ((control, False), (db, True)):
            with revocations._snapshot(layout, owner if private else None, adopt=False) as (
                spool,
                cursors,
            ):
                if revocations._applied(connection, cursors, spool, private=private) != cursors:
                    raise fail("stream_resume_unavailable")
    else:
        # Existing pre-enrollment expiry journals need no permanent-revocation
        # authority. Preserve that public replay rule while rejecting lost logs.
        if revocations._markers_require_authority(
            control, service.control_store.database_path.parent
        ) or revocations._markers_require_authority(
            db, service.kb_store.data_dir, private=True, owner=owner
        ):
            raise fail("stream_resume_unavailable")
    # Capture before full replay, then compare each path under its writer lock.
    # No append during/after replay can be acknowledged without being checked;
    # use full paths since legacy DB cursor keys can share a basename.
    if _legacy_cursors(legacy_before) != legacy_before:
        raise fail("stream_resume_unavailable")


def authorize_answer_send(service, state, call_id):
    """Grant this producer permission immediately before HTTP dispatch.

    Revocations committed before the grant deny it. Later revocations concern an
    admitted in-flight request and remain checked at output/save/replay. No lock
    or SQLite transaction crosses an await or the network operation.
    """
    store, owner = service.kb_store, state.owner_user_id
    root = resolve_recovery_layout(store.data_dir, revocation_dir=store.revocation_dir)[
        "revocation_dir"
    ]
    if (
        root
        != resolve_recovery_layout(
            service.control_store.database_path.parent,
            revocation_dir=service.control_store.revocation_dir,
        )["revocation_dir"]
    ):
        raise fail("stream_resume_unavailable")
    # Establish the same inode lock even for an unenrolled, empty authority.
    with _authority_lock(root):
        pass
    with service.control_store.connection() as control, store.connection(owner) as db:
        timeouts = [conn.execute("PRAGMA busy_timeout").fetchone()[0] for conn in (control, db)]
        try:
            # A competing writer might already hold a DB and be waiting to append
            # a revocation. Fail closed instead of waiting while holding authority.
            for conn in (control, db):
                conn.execute("PRAGMA busy_timeout=0")
            # Full replay can import compatibility facts and take LOCK_EX on
            # authority. Complete it before acquiring any shared send fence.
            paths = _legacy_paths(service, owner)
            legacy_before = _legacy_cursors(paths)
            ensure_control_revocations_replayed(
                service.control_store.database_path.parent,
                connection=control,
                revocation_dir=service.control_store.revocation_dir,
                research_journal=(
                    service.research_store.journal if service.research_store is not None else None
                ),
            )
            ensure_owner_revocations_replayed(
                store.data_dir, owner, connection=db, revocation_dir=store.revocation_dir
            )
            layout = resolve_recovery_layout(store.data_dir, revocation_dir=store.revocation_dir)
            with _legacy_send_fence(service, owner, paths), _authority_lock(root, shared=True):
                with writer_transaction(control), writer_transaction(db):
                    # A revocation appended since replay denies this admission;
                    # it is never imported while holding the shared authority lock.
                    _require_replayed_snapshot(service, owner, control, db, layout, legacy_before)
                    service.ledger.authorize(
                        owner,
                        state.authz_version,
                        write=True,
                        auth_session_hash=state.auth_session_hash,
                        db=control,
                    )
                    store._session(db, state.session_id)
                    turn = db.execute(
                        "SELECT state FROM agent_turns WHERE turn_id=? AND session_id=?",
                        (state.turn_id, state.session_id),
                    ).fetchone()
                    meta = service.journal.metadata(db, state.turn_id)
                    if (
                        turn is None
                        or turn[0] in TERMINAL_STATES
                        or meta.get("cancelRequested")
                        or state.terminal
                        or state.cancelled
                        or state.cancel_event.is_set()
                    ):
                        raise fail("cancelled")
                    service.streams._apply_execution_connection(
                        state,
                        control.execute(
                            "SELECT * FROM wb_agent_stream_leases WHERE turn_id=?",
                            (state.turn_id,),
                        ).fetchone(),
                    )
                    if not state.allow_new_side_effects:
                        raise fail("stream_conflict")
                    from ..local_files.policy import verify_selected_versions

                    verify_selected_versions(db, control, state)
                    service.journal.verify_sources(
                        owner,
                        state.source_ids,
                        retained_source_ids=state.retained_source_ids,
                        session_id=state.session_id,
                        db=db,
                        control=control,
                    )
                    service.journal.update_metadata(owner, state.turn_id, answerSendGrant=call_id)
        finally:
            for conn, timeout in zip((control, db), timeouts):
                conn.execute(f"PRAGMA busy_timeout={timeout}")
