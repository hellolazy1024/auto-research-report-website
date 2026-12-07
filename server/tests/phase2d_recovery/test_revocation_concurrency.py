"""Deterministic authority-lock, replay-gate and SQLite snapshot regressions."""

import errno
import hashlib
import io
import os
import shutil
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
from uuid import uuid4

import pytest
from test_agent_v4_storage_and_kb import OWNER

from research_workbench.agent_storage import revocation_log as log
from research_workbench.agent_storage.replay_scan import CELL_BYTES
from research_workbench.research.journal import frame


class CommitAfterSizes:
    """Commit on a second WAL connection after sizes, before the payload SELECT."""

    def __init__(self, db, after_sizes):
        self.db = db
        self.after_sizes = after_sizes
        self.committed = False
        self.payload_selects = 0

    def __getattr__(self, name):
        return getattr(self.db, name)

    def execute(self, sql, params=()):
        cursor = self.db.execute(sql, params)
        if not sql.startswith("SELECT rowid,"):
            return cursor
        if "length(CAST(" not in sql.partition(" FROM ")[0]:
            self.payload_selects += 1
            return cursor
        if self.committed:
            return cursor
        wrapper = self

        class Sizes:
            def fetchall(self):
                rows = cursor.fetchall()
                if rows and not wrapper.committed:
                    wrapper.committed = True
                    wrapper.after_sizes()
                return rows

        return Sizes()


@pytest.fixture
def wal(tmp_path):
    path = tmp_path / "snapshot.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        writer.executescript(
            "CREATE TABLE wb_runtime_meta(key TEXT PRIMARY KEY,value TEXT);"
            "CREATE TABLE note_sync_cursors(source_app TEXT PRIMARY KEY,cursor TEXT,updated_at REAL);"
        )
        with closing(sqlite3.connect(path, isolation_level=None)) as reader:
            yield reader, writer, path


@pytest.fixture(params=[False, True], ids=["control", "owner"])
def replay_gate(request):
    private = request.param
    store = request.getfixturevalue("private" if private else "control")
    if private:
        with store.connection(OWNER):
            pass
        data = store.data_dir
        path = data / "private-agents" / OWNER / "agent_kb.sqlite3"
    else:
        path = store.database_path
        data = path.parent
    with closing(sqlite3.connect(path, isolation_level=None)) as db:

        def replay():
            if private:
                return log.ensure_owner_revocations_replayed(data, OWNER, connection=db)
            return log.ensure_control_revocations_replayed(data, connection=db)

        yield data, db, private, replay


def save_revocation_cursor(data, db, *, private):
    cursor = log.record_revocation(
        data,
        kind="memory" if private else "report",
        owner_user_id=OWNER,
        target_id=str(uuid4()),
    )["cursor"]
    log._meta_put(db, log.PREFIX + "cursor:" + cursor["stream_id"], cursor, private=private)


def write_legacy_journal(data, *, private, nonempty, reason="deleted"):
    path = (
        data / "private-agents" / OWNER / "private-deletions.jsonl"
        if private
        else data / "research-deletions.jsonl"
    )
    raw = b""
    if nonempty:
        fact = dict(ownerUserId=OWNER, kind="report", objectId=str(uuid4()), at=1)
        if private:
            value = dict(
                privateJournalVersion=1,
                bytes=len(log._json(fact)),
                sha256=hashlib.sha256(log._json(fact)).hexdigest(),
                fact=fact,
            )
        else:
            value = dict(fact, studyId=str(uuid4()), reason=reason)
        raw = log._json(value) + b"\n"
    path.write_bytes(raw)
    path.chmod(0o600)
    with log._legacy_snapshot(path, owner=OWNER if private else None) as (_, cursor):
        assert cursor["count"] == int(nonempty)
    return path


@contextmanager
def paused_no_state_reader(monkeypatch, read):
    observed, resume = threading.Event(), threading.Event()
    local = threading.local()
    states = []
    original = log._has_state

    def has_state(*args, **kwargs):
        layout, required = original(*args, **kwargs)
        if getattr(local, "reader", False):
            states.append(required)
            if not required and not observed.is_set():
                observed.set()
                assert resume.wait(10), "writer did not finish"
        return layout, required

    def reader():
        local.reader = True
        return read()

    with monkeypatch.context() as patch:
        patch.setattr(log, "_has_state", has_state)
        with ThreadPoolExecutor(max_workers=1) as workers:
            future = workers.submit(reader)
            try:
                assert observed.wait(10), "reader did not observe the uninitialized layout"
                yield resume, future, states
            finally:
                resume.set()


def test_resolve_keeps_missing_check_under_authority_lock(tmp_path, monkeypatch):
    root = tmp_path / "revocations"
    root.mkdir(mode=0o700)
    unlocked, initialized = threading.Event(), threading.Event()
    original = log._authority_lock

    @contextmanager
    def initialize_after_unlock(path, *, shared=False):
        try:
            with original(path, shared=shared) as directory:
                yield directory
        finally:
            if shared and not unlocked.is_set():
                unlocked.set()
                assert initialized.wait(10), "initializer did not finish"

    def initialize():
        try:
            assert unlocked.wait(10), "reader did not release its shared lock"
            return log.initialize_revocation_root(root)
        finally:
            initialized.set()

    monkeypatch.setattr(log, "_authority_lock", initialize_after_unlock)
    with ThreadPoolExecutor(max_workers=1) as workers:
        future = workers.submit(initialize)
        try:
            before = log.resolve_recovery_layout(tmp_path)
        finally:
            unlocked.set()
            metadata = future.result(timeout=10)
    assert before == dict(
        schema_version=1,
        deployment_id=None,
        revocation_dir=root,
        artifact_root=tmp_path / "report-artifacts",
        enrolled=False,
    )
    assert log.resolve_recovery_layout(tmp_path)["deployment_id"] == metadata["deployment_id"]


@pytest.mark.parametrize("entry", ["control", ".tmp", "stray", "binding"])
def test_resolve_still_rejects_partial_or_bound_missing_deployment(tmp_path, entry):
    root = tmp_path / "revocations"
    root.mkdir(mode=0o700)
    if entry == "binding":
        binding = dict(
            schema_version=1,
            deployment_id=str(uuid4()),
            revocation_dir=str(root),
            artifact_root=str(tmp_path / "report-artifacts"),
        )
        path = tmp_path / "recovery-layout.json"
        path.write_bytes(log._json(binding) + b"\n")
        path.chmod(0o600)
    elif entry == "control":
        (root / entry).mkdir(mode=0o700)
    else:
        (root / entry).touch(mode=0o600)
    with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
        log.resolve_recovery_layout(tmp_path)


@pytest.mark.parametrize(
    "error",
    [FileNotFoundError(), PermissionError(), NotADirectoryError(), log.RevocationIntegrityError()],
)
def test_resolve_does_not_swallow_authority_lock_errors(tmp_path, monkeypatch, error):
    (tmp_path / "revocations").mkdir(mode=0o700)

    def fail_lock(*args, **kwargs):
        raise error

    monkeypatch.setattr(log, "_authority_lock", fail_lock)
    with pytest.raises(type(error)) as caught:
        log.resolve_recovery_layout(tmp_path)
    assert caught.value is error


@pytest.mark.parametrize("shared,exists", [(False, False), (False, True), (True, True)])
@pytest.mark.parametrize("fail", [False, True])
def test_authority_lock_yields_live_fd_and_unlocks_before_close(
    tmp_path, monkeypatch, shared, exists, fail
):
    root = tmp_path / "revocations"
    if exists:
        root.mkdir(mode=0o700)
    original = log.fcntl.flock
    operations = []

    def flock(fd, operation):
        os.fstat(fd)  # Unlock must happen before the descriptor is closed.
        operations.append((fd, operation))
        return original(fd, operation)

    monkeypatch.setattr(log.fcntl, "flock", flock)
    with pytest.raises(RuntimeError, match="injected") if fail else nullcontext():
        with log._authority_lock(root, shared=shared) as directory:
            assert os.path.samestat(os.fstat(directory), root.stat())
            if fail:
                raise RuntimeError("injected")
    assert operations[-1] == (directory, log.fcntl.LOCK_UN)
    with pytest.raises(OSError) as caught:
        os.fstat(directory)
    assert caught.value.errno == errno.EBADF


def test_authority_lock_without_create_leaves_missing_root_and_parent_absent(tmp_path, monkeypatch):
    root = tmp_path / "missing-parent" / "revocations"

    def reject_mkdir(*args, **kwargs):
        pytest.fail("a replay lock must never create a missing authority")

    monkeypatch.setattr(log.os, "mkdir", reject_mkdir)
    with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
        with log._authority_lock(root, shared=False, create=False):
            pytest.fail("missing authority was locked")
    assert not root.parent.exists()


@pytest.mark.parametrize("change", ["deleted-root", "missing-deployment", "replaced-deployment"])
def test_record_checks_expected_deployment_under_noncreating_lock(tmp_path, monkeypatch, change):
    root = tmp_path / "revocations"
    deployment = log.initialize_revocation_root(root)["deployment_id"]
    original = log._authority_lock
    locks = []

    @contextmanager
    def change_before_exclusive_lock(path, *, shared=False, create=True):
        if not shared:
            locks.append(create)
            if change == "deleted-root":
                shutil.rmtree(root)
            elif change == "missing-deployment":
                (root / "deployment.json").unlink()
            else:
                (root / "deployment.json").write_bytes(
                    log._json(dict(schema_version=1, deployment_id=str(uuid4()))) + b"\n"
                )
        with original(path, shared=shared, create=create) as directory:
            yield directory

    def reject_initialize(*args, **kwargs):
        pytest.fail("a pinned deployment must never initialize an authority")

    monkeypatch.setattr(log, "_authority_lock", change_before_exclusive_lock)
    monkeypatch.setattr(log, "initialize_revocation_root", reject_initialize)
    with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
        log.record_revocation(
            tmp_path,
            kind="report",
            owner_user_id=OWNER,
            target_id=str(uuid4()),
            expected_deployment_id=deployment,
        )
    assert locks == [False]
    if change == "deleted-root":
        assert not root.exists()


def test_no_state_gate_rechecks_new_authority(control, monkeypatch):
    with paused_no_state_reader(monkeypatch, lambda: control.get_member_authz(OWNER)) as (
        resume,
        future,
        states,
    ):
        assert control.set_member_role(OWNER, "viewer") == 2
        assert control.get_member_authz(OWNER)["role"] == "viewer"  # Commit replay markers.
        with control.connection() as db:
            assert db.execute(
                "SELECT 1 FROM wb_runtime_meta WHERE key GLOB ?", (log.PREFIX + "cursor:*",)
            ).fetchone()
        # Leave a newer witnessed event pending so an early return cannot pass.
        assert control.set_member_role(OWNER, "maintainer") == 3
        resume.set()
        member = future.result(timeout=10)
    assert member["role"] == "maintainer" and member["authz_version"] == 3
    assert states == [False, True]
    with closing(sqlite3.connect(control.database_path, isolation_level=None)) as db:
        assert log._meta_get(db, log.control_denial_key("role_epoch", OWNER))["min_epoch"] == 3


def test_owner_no_state_gate_rechecks_new_authority(private, monkeypatch):
    session = private.create_session(OWNER, title="private session")
    memory = str(uuid4())
    path = private.data_dir / "private-agents" / OWNER / "agent_kb.sqlite3"

    def read():
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            log.ensure_owner_revocations_replayed(private.data_dir, OWNER, connection=db)
            row = db.execute(
                "SELECT title,deleted_at FROM agent_sessions WHERE session_id=?", (session,)
            ).fetchone()
            assert log.private_identity_denied(db, "memory", memory)
            return row

    with paused_no_state_reader(monkeypatch, read) as (resume, future, states):
        log.record_revocation(
            private.data_dir, kind="session", owner_user_id=OWNER, target_id=session
        )
        with private.connection(OWNER) as db:
            assert db.execute(
                "SELECT 1 FROM note_sync_cursors WHERE source_app GLOB ?",
                (log.PREFIX + "cursor:*",),
            ).fetchone()
        log.record_revocation(
            private.data_dir, kind="memory", owner_user_id=OWNER, target_id=memory
        )
        resume.set()
        title, deleted = future.result(timeout=10)
    assert title == "" and deleted is not None
    assert states == [False, True, True]


@pytest.mark.parametrize("private", [False, True])
def test_no_state_gate_still_rejects_deleted_authority(tmp_path, wal, private):
    reader, writer, _ = wal
    receipt = log.record_revocation(
        tmp_path, kind="memory", owner_user_id=OWNER, target_id=str(uuid4())
    )
    cursor = receipt["cursor"]
    log._meta_put(writer, log.PREFIX + "cursor:" + cursor["stream_id"], cursor, private=private)
    shutil.rmtree(tmp_path / "revocations")
    with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
        if private:
            log.ensure_owner_revocations_replayed(tmp_path, OWNER, connection=reader)
        else:
            log.ensure_control_revocations_replayed(tmp_path, connection=reader)
    assert not (tmp_path / "revocations").exists()


@pytest.mark.parametrize("nonempty", [False, True], ids=["empty", "nonempty"])
def test_no_state_recheck_rejects_legacy_journal_without_authority(
    replay_gate, monkeypatch, nonempty
):
    data, db, private, replay = replay_gate
    save_revocation_cursor(data, db, private=private)
    shutil.rmtree(data / "revocations")
    original = log._has_state
    states = []

    def expose_legacy_after_first_check(*args, **kwargs):
        layout, required = original(*args, **kwargs)
        states.append(required)
        assert layout["deployment_id"] is None
        if len(states) == 1:
            assert not required
            write_legacy_journal(data, private=private, nonempty=nonempty)
        return layout, required

    monkeypatch.setattr(log, "_has_state", expose_legacy_after_first_check)
    with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
        replay()
    assert states == [False, True]
    assert not (data / "revocations").exists()
    assert not db.in_transaction


@pytest.mark.parametrize("nonempty", [False, True], ids=["empty", "nonempty"])
def test_legacy_import_requires_authority_for_existing_cursors(replay_gate, nonempty):
    data, db, private, replay = replay_gate
    save_revocation_cursor(data, db, private=private)
    shutil.rmtree(data / "revocations")
    write_legacy_journal(data, private=private, nonempty=nonempty)
    with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
        replay()
    assert not (data / "revocations").exists()
    assert not db.in_transaction


@pytest.mark.parametrize("boundary", ["state-check", "record"])
def test_legacy_import_does_not_recreate_deleted_authority(replay_gate, monkeypatch, boundary):
    data, db, private, replay = replay_gate
    save_revocation_cursor(data, db, private=private)
    write_legacy_journal(data, private=private, nonempty=True)
    root = data / "revocations"
    deployment = log.resolve_recovery_layout(data)["deployment_id"]
    original_state = log._has_state
    original_initialize = log.initialize_revocation_root
    original_record = log.record_revocation
    states, initializations, records = [], [], []
    before_import = 2 if private else 1  # Owner replay rechecks under its replay lock.

    def delete_after_state_check(*args, **kwargs):
        layout, required = original_state(*args, **kwargs)
        states.append((layout["deployment_id"], required))
        if boundary == "state-check" and len(states) == before_import:
            shutil.rmtree(root)
        return layout, required

    def track_initialize(*args, **kwargs):
        initializations.append(args)
        return original_initialize(*args, **kwargs)

    def delete_before_record(*args, **kwargs):
        records.append(kwargs.get("expected_deployment_id"))
        if boundary == "record":
            shutil.rmtree(root)
        return original_record(*args, **kwargs)

    monkeypatch.setattr(log, "_has_state", delete_after_state_check)
    monkeypatch.setattr(log, "initialize_revocation_root", track_initialize)
    monkeypatch.setattr(log, "record_revocation", delete_before_record)
    with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
        replay()
    assert states == [(deployment, True)] * before_import
    assert records == ([deployment] if boundary == "record" else [])
    assert initializations == []
    assert not root.exists()
    assert not db.in_transaction


def test_replay_rejects_import_created_authority_deleted_before_layout_check(
    replay_gate, monkeypatch
):
    data, db, private, replay = replay_gate
    root = data / "revocations"
    journal = write_legacy_journal(data, private=private, nonempty=True)
    key = log._legacy_key(journal, OWNER if private else None)
    assert log.resolve_recovery_layout(data)["deployment_id"] is None
    original_import = log._import_legacy_journals
    original_initialize = log.initialize_revocation_root
    imports, initializations = [], []

    def track_initialize(*args, **kwargs):
        assert not imports, "replay must not replace the authority created by import"
        metadata = original_initialize(*args, **kwargs)
        initializations.append(metadata["deployment_id"])
        return metadata

    def delete_after_import(*args, **kwargs):
        assert kwargs["expected_deployment_id"] is None
        result = original_import(*args, **kwargs)
        imported, deployment = result
        assert imported == 1 and deployment is not None
        assert log.resolve_recovery_layout(data)["deployment_id"] == deployment
        assert log._meta_get(db, key, private=private) is None
        imports.append(deployment)
        shutil.rmtree(root)
        return result

    monkeypatch.setattr(log, "_import_legacy_journals", delete_after_import)
    monkeypatch.setattr(log, "initialize_revocation_root", track_initialize)
    with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
        replay()
    assert len(imports) == 1 and initializations == imports
    assert not root.exists()
    assert log._meta_get(db, key, private=private) is None
    assert not db.in_transaction


def test_legacy_import_keeps_created_deployment_for_subsequent_records(replay_gate, monkeypatch):
    data, db, private, _ = replay_gate
    root = data / "revocations"
    journal = write_legacy_journal(data, private=private, nonempty=True)
    journal.write_bytes(journal.read_bytes() * 2)
    original = log.record_revocation
    deployments, expected = [], []

    def delete_after_first_record(*args, **kwargs):
        expected.append(kwargs["expected_deployment_id"])
        receipt = original(*args, **kwargs)
        deployments.append(receipt["deployment_id"])
        shutil.rmtree(root)
        return receipt

    monkeypatch.setattr(log, "record_revocation", delete_after_first_record)
    with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
        log.import_legacy_journals(data, owner_user_id=OWNER if private else None)
    assert len(deployments) == 1 and expected == [None, deployments[0]]
    assert not root.exists()
    assert (
        log._meta_get(db, log._legacy_key(journal, OWNER if private else None), private=private)
        is None
    )
    assert not db.in_transaction


def test_control_legacy_apply_rejects_authority_deleted_after_import(control, monkeypatch):
    data = control.database_path.parent
    root = data / "revocations"
    deployment = log.initialize_revocation_root(root)["deployment_id"]
    journal = write_legacy_journal(data, private=False, nonempty=True)
    original_import, original_record = log._import_legacy_journals, log.record_revocation
    imports, records = [], []

    def delete_after_import(*args, **kwargs):
        assert kwargs["expected_deployment_id"] == deployment
        result = original_import(*args, **kwargs)
        assert log._meta_get(kwargs["connection"], log._legacy_key(journal, None)) is None
        imports.append(result[0])
        shutil.rmtree(root)
        return result

    def track_apply_record(*args, **kwargs):
        if imports:
            records.append(kwargs.get("expected_deployment_id"))
        return original_record(*args, **kwargs)

    def reject_initialize(*args, **kwargs):
        pytest.fail("legacy control apply must not replace a deleted authority")

    monkeypatch.setattr(log, "_import_legacy_journals", delete_after_import)
    monkeypatch.setattr(log, "record_revocation", track_apply_record)
    monkeypatch.setattr(log, "initialize_revocation_root", reject_initialize)
    with closing(sqlite3.connect(control.database_path, isolation_level=None)) as db:
        with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
            log._replay_control(data, connection=db)
        assert not db.in_transaction
        assert log._meta_get(db, log._legacy_key(journal, None)) is None
    assert imports == [1] and records == [deployment]
    assert not root.exists()


@pytest.mark.parametrize("preexisting", [False, True], ids=["imported", "existing"])
def test_control_legacy_apply_uses_noncreating_lock_for_imported_deployment(
    control, monkeypatch, preexisting
):
    data = control.database_path.parent
    root = data / "revocations"
    if preexisting:
        log.initialize_revocation_root(root)
    write_legacy_journal(data, private=False, nonempty=True)
    original_import = log._import_legacy_journals
    original_lock = log._authority_lock
    original_initialize = log.initialize_revocation_root
    imported, initializations, locks = [], [], []

    def finish_import(*args, **kwargs):
        result = original_import(*args, **kwargs)
        imported.append(log.resolve_recovery_layout(data)["deployment_id"])
        return result

    def track_initialize(*args, **kwargs):
        assert not imported, "legacy apply must not initialize after import"
        metadata = original_initialize(*args, **kwargs)
        initializations.append(metadata["deployment_id"])
        return metadata

    @contextmanager
    def delete_before_apply_lock(path, *, shared=False, create=True):
        if imported and not shared:
            locks.append(create)
            shutil.rmtree(root)
        with original_lock(path, shared=shared, create=create) as directory:
            yield directory

    monkeypatch.setattr(log, "_import_legacy_journals", finish_import)
    monkeypatch.setattr(log, "initialize_revocation_root", track_initialize)
    monkeypatch.setattr(log, "_authority_lock", delete_before_apply_lock)
    with closing(sqlite3.connect(control.database_path, isolation_level=None)) as db:
        with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
            log._replay_control(data, connection=db)
        assert not db.in_transaction
    assert len(imported) == 1 and imported[0] is not None
    assert initializations == ([] if preexisting else imported)
    assert locks == [False]
    assert not root.exists()


@pytest.mark.parametrize("legacy", [False, True], ids=["no-legacy", "private-legacy"])
def test_owner_replay_keeps_deployment_across_lock_without_saved_cursor(
    private, monkeypatch, legacy
):
    data = private.data_dir
    with private.connection(OWNER):
        pass
    path = data / "private-agents" / OWNER / "agent_kb.sqlite3"
    root = data / "revocations"
    deployment = log.initialize_revocation_root(root)["deployment_id"]
    if legacy:
        write_legacy_journal(data, private=True, nonempty=True)
    original_state, original_file = log._has_state, log._file
    states, deleted = [], []

    def track_state(*args, **kwargs):
        layout, required = original_state(*args, **kwargs)
        states.append((layout["deployment_id"], required))
        return layout, required

    def delete_before_replay_lock(directory, name, flags):
        fd = original_file(directory, name, flags)
        if name == ".revocation-replay.lock":
            assert states == [(deployment, True)]
            shutil.rmtree(root)
            deleted.append(True)
        return fd

    def reject_initialize(*args, **kwargs):
        pytest.fail("owner replay must retain the deployment observed before its lock")

    monkeypatch.setattr(log, "_has_state", track_state)
    monkeypatch.setattr(log, "_file", delete_before_replay_lock)
    monkeypatch.setattr(log, "initialize_revocation_root", reject_initialize)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        assert not db.execute(
            "SELECT 1 FROM note_sync_cursors WHERE source_app GLOB ?", (log.PREFIX + "*",)
        ).fetchone()
        with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
            log._replay_owner(data, OWNER, connection=db)
        assert not db.in_transaction
    assert states == [(deployment, True), (None, legacy)] and deleted == [True]
    assert not root.exists()


def test_checkpointed_control_legacy_deletion_requires_authority_on_every_retry(
    control, monkeypatch
):
    data = control.database_path.parent
    journal = write_legacy_journal(data, private=False, nonempty=True)
    key = log._legacy_key(journal, None)
    with closing(sqlite3.connect(control.database_path, isolation_level=None)) as db:
        log.ensure_control_revocations_replayed(data, connection=db)
        with log._legacy_snapshot(journal) as (_, checkpoint):
            assert checkpoint["count"] == 1 and checkpoint["bytes"] > 0
        assert log._meta_get(db, key) == checkpoint
        # Isolate the retained legacy checkpoint: a saved cursor cannot mask this bug.
        db.execute(
            "DELETE FROM wb_runtime_meta WHERE key GLOB ? AND key!=?", (log.PREFIX + "*", key)
        )
        shutil.rmtree(data / "revocations")

        def reject_initialize(*args, **kwargs):
            pytest.fail("a checkpointed deletion must never enroll a replacement authority")

        monkeypatch.setattr(log, "initialize_revocation_root", reject_initialize)
        for _ in range(2):
            with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
                log.ensure_control_revocations_replayed(data, connection=db)
            assert log._meta_get(db, key) == checkpoint
            assert not (data / "revocations").exists()
            assert not db.in_transaction


def test_checkpointed_private_legacy_deletion_requires_authority_on_every_retry(
    replay_gate, monkeypatch
):
    data, db, private, replay = replay_gate
    private_root = data / "private-agents"
    private_root.mkdir(mode=0o700, exist_ok=True)
    (private_root / OWNER).mkdir(mode=0o700, exist_ok=True)
    journal = write_legacy_journal(data, private=True, nonempty=True)
    key = log._legacy_key(journal, OWNER)
    replay()
    with log._legacy_snapshot(journal, owner=OWNER) as (_, checkpoint):
        assert checkpoint["count"] == 1 and checkpoint["bytes"] > 0
    assert log._meta_get(db, key, private=private) == checkpoint
    table, column = ("note_sync_cursors", "source_app") if private else ("wb_runtime_meta", "key")
    db.execute(
        f"DELETE FROM {table} WHERE {column} GLOB ? AND {column}!=?", (log.PREFIX + "*", key)
    )
    shutil.rmtree(data / "revocations")

    def reject_initialize(*args, **kwargs):
        pytest.fail("a nonempty private checkpoint always requires its original authority")

    monkeypatch.setattr(log, "initialize_revocation_root", reject_initialize)
    for _ in range(2):
        with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
            replay()
        assert log._meta_get(db, key, private=private) == checkpoint
        assert not (data / "revocations").exists()
        assert not db.in_transaction


@pytest.mark.parametrize("damage", ["missing", "shrunk", "replaced-with-expiry", "wrong-count"])
def test_legacy_expiry_exemption_requires_original_checkpointed_prefix(control, damage):
    data = control.database_path.parent
    journal = write_legacy_journal(data, private=False, nonempty=True)
    deletion = journal.read_bytes()
    expiry = deletion.replace(b'"reason":"deleted"', b'"reason":"expired"')
    assert expiry != deletion and len(expiry) == len(deletion)
    journal.write_bytes(deletion + expiry)
    with log._legacy_snapshot(journal) as (_, checkpoint):
        assert checkpoint["count"] == 2
    if damage == "missing":
        journal.unlink()
    elif damage == "shrunk":
        journal.write_bytes(expiry)
    elif damage == "replaced-with-expiry":
        journal.write_bytes(expiry + expiry)
    else:
        journal.write_bytes(expiry + expiry)
        with log._legacy_snapshot(journal) as (_, checkpoint):
            checkpoint["count"] -= 1
    with closing(sqlite3.connect(control.database_path, isolation_level=None)) as db:
        log._meta_put(db, log._legacy_key(journal, None), checkpoint)
        for _ in range(2):
            with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
                log.ensure_control_revocations_replayed(data, connection=db)
            assert not (data / "revocations").exists()
            assert not db.in_transaction


def test_expiry_only_legacy_checkpoint_survives_consecutive_control_replays(control):
    data = control.database_path.parent
    journal = write_legacy_journal(data, private=False, nonempty=True, reason="expired")
    with log._legacy_snapshot(journal) as (_, checkpoint):
        assert checkpoint["count"] == 1 and checkpoint["bytes"] > 0
    key = log._legacy_key(journal, None)
    with closing(sqlite3.connect(control.database_path, isolation_level=None)) as db:
        for append in (False, False, True):
            if append:
                with journal.open("ab") as stream:
                    stream.write(
                        frame(
                            dict(
                                ownerUserId=OWNER,
                                kind="report",
                                objectId=str(uuid4()),
                                studyId=str(uuid4()),
                                at=2,
                                reason="expired",
                            )
                        )
                    )
                with log._legacy_snapshot(journal) as (_, checkpoint):
                    assert checkpoint["count"] == 2
            log.ensure_control_revocations_replayed(data, connection=db)
            assert log._meta_get(db, key) == checkpoint
            assert not (data / "revocations").exists()
            assert not db.in_transaction
        journal.unlink()
        with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
            log.ensure_control_revocations_replayed(data, connection=db)


@pytest.mark.parametrize("boundary", ["state-check", "post-legacy"])
def test_empty_legacy_gate_rechecks_concurrently_created_authority(
    replay_gate, monkeypatch, boundary
):
    data, db, private, replay = replay_gate
    write_legacy_journal(data, private=private, nonempty=False)
    database = db.execute("PRAGMA database_list").fetchone()[2]
    original = log._has_state
    original_import = log._import_legacy_journals
    original_resolve = log.resolve_recovery_layout
    states, committed = [], []
    imported = created = False
    before_import = 2 if private else 1
    target = str(uuid4())

    def create_authority():
        nonlocal created
        created = True
        with closing(sqlite3.connect(database, isolation_level=None)) as writer:
            save_revocation_cursor(data, writer, private=private)
        # A newer event must be applied, so returning early cannot pass.
        committed.append(
            log.record_revocation(
                data,
                kind="memory" if private else "report",
                owner_user_id=OWNER,
                target_id=target,
            )
        )

    def create_after_state_check(*args, **kwargs):
        layout, required = original(*args, **kwargs)
        states.append((layout["deployment_id"], required))
        if boundary == "state-check" and len(states) == before_import:
            assert layout["deployment_id"] is None and required
            create_authority()
        return layout, required

    def finish_import(*args, **kwargs):
        nonlocal imported
        result = original_import(*args, **kwargs)
        imported = True
        return result

    def create_after_legacy_layout(*args, **kwargs):
        layout = original_resolve(*args, **kwargs)
        if boundary == "post-legacy" and imported and not created:
            assert layout["deployment_id"] is None
            create_authority()
        return layout

    monkeypatch.setattr(log, "_has_state", create_after_state_check)
    monkeypatch.setattr(log, "_import_legacy_journals", finish_import)
    monkeypatch.setattr(log, "resolve_recovery_layout", create_after_legacy_layout)
    replay()
    assert states == [(None, True)] * before_import
    assert len(committed) == 1
    cursor = committed[0]["cursor"]
    assert (
        log._meta_get(db, log.PREFIX + "cursor:" + cursor["stream_id"], private=private) == cursor
    )
    if private:
        assert log.private_identity_denied(db, "memory", target)
    else:
        assert log._meta_get(db, log.control_denial_key("report", target))
    assert log.resolve_recovery_layout(data)["deployment_id"] is not None
    assert not db.in_transaction


def test_control_artifact_override_keeps_deployment_seen_by_state_check(control, monkeypatch):
    data = control.database_path.parent
    root = data / "revocations"
    deployment = log.initialize_revocation_root(root)["deployment_id"]
    write_legacy_journal(data, private=False, nonempty=True)
    original = log._has_state

    def delete_after_state_check(*args, **kwargs):
        layout, required = original(*args, **kwargs)
        assert layout["deployment_id"] == deployment and required
        shutil.rmtree(root)
        return layout, required

    def reject_initialize(*args, **kwargs):
        pytest.fail("an artifact override must not forget the witnessed deployment")

    monkeypatch.setattr(log, "_has_state", delete_after_state_check)
    monkeypatch.setattr(log, "initialize_revocation_root", reject_initialize)
    with closing(sqlite3.connect(control.database_path, isolation_level=None)) as db:
        with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
            log.ensure_control_revocations_replayed(
                data, connection=db, artifact_root=data / "report-artifacts"
            )
        assert not db.in_transaction
    assert not root.exists()


@pytest.mark.parametrize("legacy", [False, True], ids=["no-legacy", "retained-legacy"])
def test_owner_locked_recheck_rejects_disappeared_authority(private, monkeypatch, legacy):
    data = private.data_dir
    with private.connection(OWNER):
        pass
    path = data / "private-agents" / OWNER / "agent_kb.sqlite3"
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        save_revocation_cursor(data, db, private=True)
        root = data / "revocations"
        retained = data / "retained-authority"
        root.rename(retained)
        original = log._has_state
        states = []

        def delete_before_locked_check(*args, **kwargs):
            layout, required = original(*args, **kwargs)
            states.append(required)
            if len(states) == 1:
                retained.rename(root)
            elif len(states) == 2:
                shutil.rmtree(root)
                if legacy:
                    write_legacy_journal(data, private=True, nonempty=True)
            return layout, required

        def reject_import(*args, **kwargs):
            pytest.fail("lost authority must be rejected before importing legacy records")

        monkeypatch.setattr(log, "_has_state", delete_before_locked_check)
        monkeypatch.setattr(log, "_import_legacy_journals", reject_import)
        with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
            log.ensure_owner_revocations_replayed(data, OWNER, connection=db)
        assert states == [False, True, legacy]
        assert not root.exists()
        assert not db.in_transaction


def test_replay_rejects_authority_deleted_before_resolving_layout(replay_gate, monkeypatch):
    data, db, private, replay = replay_gate
    save_revocation_cursor(data, db, private=private)
    original = log._import_legacy_journals
    imports = []

    def delete_after_import(*args, **kwargs):
        result = original(*args, **kwargs)
        imports.append(result[0])
        shutil.rmtree(data / "revocations")
        return result

    monkeypatch.setattr(log, "_import_legacy_journals", delete_after_import)
    with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
        replay()
    assert imports == [0]
    assert log.resolve_recovery_layout(data)["deployment_id"] is None
    assert not db.in_transaction


def test_replay_rejects_replaced_deployment_even_without_saved_cursors(replay_gate, monkeypatch):
    data, db, _, replay = replay_gate
    root = data / "revocations"
    expected = log.initialize_revocation_root(root)["deployment_id"]
    original = log._import_legacy_journals
    deployments = []

    def replace_after_import(*args, **kwargs):
        assert kwargs["expected_deployment_id"] == expected
        result = original(*args, **kwargs)
        shutil.rmtree(root)
        deployments.append(log.initialize_revocation_root(root)["deployment_id"])
        return result

    monkeypatch.setattr(log, "_import_legacy_journals", replace_after_import)
    with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
        replay()
    assert len(deployments) == 1 and deployments[0] != expected
    assert not db.in_transaction


@pytest.mark.parametrize("recheck", [False, True], ids=["initial-check", "recheck"])
def test_pre_enrollment_empty_legacy_markers_remain_valid(replay_gate, monkeypatch, recheck):
    data, db, private, replay = replay_gate
    journal = write_legacy_journal(data, private=private, nonempty=False)
    empty = dict(bytes=0, count=0, sha256=hashlib.sha256(b"").hexdigest())
    log._meta_put(db, log._legacy_key(journal, OWNER if private else None), empty, private=private)
    original = log._has_state
    states = []
    if recheck:
        journal.unlink()

    def expose_empty_legacy_after_check(*args, **kwargs):
        layout, required = original(*args, **kwargs)
        states.append(required)
        if recheck and len(states) == 1:
            write_legacy_journal(data, private=private, nonempty=False)
        return layout, required

    monkeypatch.setattr(log, "_has_state", expose_empty_legacy_after_check)
    for _ in range(2):
        assert replay() == ((0, 0) if private else None)
        assert not db.in_transaction
        assert not (data / "revocations").exists()
    assert states[:2] == ([False, True] if recheck else [True, True])


def test_whitespace_only_legacy_checkpoint_survives_consecutive_replays(replay_gate):
    data, db, private, replay = replay_gate
    journal = write_legacy_journal(data, private=private, nonempty=False)
    journal.write_bytes(b"\n")
    journal.chmod(0o600)
    key = log._legacy_key(journal, OWNER if private else None)
    checkpoint = dict(bytes=1, count=0, sha256=hashlib.sha256(b"\n").hexdigest())
    assert log.resolve_recovery_layout(data)["deployment_id"] is None
    for _ in range(2):
        assert replay() == ((0, 0) if private else None)
        assert log._meta_get(db, key, private=private) == checkpoint
        assert not (data / "revocations").exists()
        assert not db.in_transaction


def test_control_replay_accepts_whitespace_only_private_legacy_checkpoint(control):
    data = control.database_path.parent
    private_root = data / "private-agents"
    private_root.mkdir(mode=0o700, exist_ok=True)
    private_root.chmod(0o700)
    owner_dir = private_root / OWNER
    owner_dir.mkdir(mode=0o700, exist_ok=True)
    owner_dir.chmod(0o700)
    journal = owner_dir / "private-deletions.jsonl"
    journal.write_bytes(b"\n")
    journal.chmod(0o600)
    key = log._legacy_key(journal, OWNER)
    checkpoint = dict(bytes=1, count=0, sha256=hashlib.sha256(b"\n").hexdigest())
    assert not log.resolve_recovery_layout(data)["enrolled"]
    assert not (data / "revocations").exists()
    with closing(sqlite3.connect(control.database_path, isolation_level=None)) as db:
        for _ in range(2):
            log.ensure_control_revocations_replayed(data, connection=db)
            saved = db.execute("SELECT value FROM wb_runtime_meta WHERE key=?", (key,)).fetchone()
            assert saved is not None and log._decode(saved[0]) == checkpoint
            assert not (data / "revocations").exists()
            assert not db.in_transaction


@pytest.mark.parametrize("damage", ["missing", "changed", "invalid", "wrong-count", "wrong-hash"])
def test_control_private_whitespace_checkpoint_requires_verified_prefix(control, damage):
    data = control.database_path.parent
    private_root = data / "private-agents"
    private_root.mkdir(mode=0o700, exist_ok=True)
    private_root.chmod(0o700)
    owner_dir = private_root / OWNER
    owner_dir.mkdir(mode=0o700, exist_ok=True)
    owner_dir.chmod(0o700)
    journal = owner_dir / "private-deletions.jsonl"
    journal.write_bytes(b"\n")
    journal.chmod(0o600)
    key = log._legacy_key(journal, OWNER)
    checkpoint = dict(bytes=1, count=0, sha256=hashlib.sha256(b"\n").hexdigest())
    with closing(sqlite3.connect(control.database_path, isolation_level=None)) as db:
        log.ensure_control_revocations_replayed(data, connection=db)
        assert log._meta_get(db, key) == checkpoint
        assert not (data / "revocations").exists()
        assert not db.in_transaction
        if damage == "missing":
            journal.unlink()
        elif damage == "changed":
            journal.write_bytes(b" \n")
        elif damage == "invalid":
            journal.write_bytes(b"{\n")
        elif damage == "wrong-count":
            checkpoint["count"] = 1
            log._meta_put(db, key, checkpoint)
        else:
            checkpoint["sha256"] = "0" * 64
            log._meta_put(db, key, checkpoint)
        for _ in range(2):
            with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
                log.ensure_control_revocations_replayed(data, connection=db)
            assert log._meta_get(db, key) == checkpoint
            assert not (data / "revocations").exists()
            assert not db.in_transaction


@pytest.mark.parametrize("damage", ["missing", "changed", "wrong-count", "wrong-hash"])
def test_whitespace_legacy_checkpoint_requires_verified_prefix(replay_gate, damage):
    data, db, private, replay = replay_gate
    journal = write_legacy_journal(data, private=private, nonempty=False)
    journal.write_bytes(b"\n")
    key = log._legacy_key(journal, OWNER if private else None)
    checkpoint = dict(bytes=1, count=0, sha256=hashlib.sha256(b"\n").hexdigest())
    if damage == "missing":
        journal.unlink()
    elif damage == "changed":
        journal.write_bytes(b" \n")
    elif damage == "wrong-count":
        checkpoint["count"] = 1
    else:
        checkpoint["sha256"] = "0" * 64
    log._meta_put(db, key, checkpoint, private=private)
    for _ in range(2):
        with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
            replay()
        assert log._meta_get(db, key, private=private) == checkpoint
        assert not (data / "revocations").exists()
        assert not db.in_transaction


@pytest.mark.parametrize("error", ["malformed", "oversized", "sqlite"])
def test_no_state_recheck_marker_errors_fail_closed_without_leaking_transactions(
    replay_gate, monkeypatch, error
):
    data, db, private, replay = replay_gate
    key = log.PREFIX + "legacy:test"
    log._meta_put(db, key, "x" * CELL_BYTES if error == "oversized" else {}, private=private)
    expected = log.RevocationReplayError
    if error == "malformed":
        table, column, value = (
            ("note_sync_cursors", "source_app", "cursor")
            if private
            else ("wb_runtime_meta", "key", "value")
        )
        db.execute(f"UPDATE {table} SET {value}=? WHERE {column}=?", ("{", key))
        expected = log.RevocationIntegrityError
    elif error == "sqlite":

        def fail_marker_read(*args, **kwargs):
            raise sqlite3.OperationalError("injected marker read failure")

        monkeypatch.setattr(log, "_require_authority_for_markers", fail_marker_read)
    original = log._has_state
    states = []

    def expose_legacy_after_check(*args, **kwargs):
        layout, required = original(*args, **kwargs)
        states.append(required)
        if len(states) == 1:
            write_legacy_journal(data, private=private, nonempty=False)
        return layout, required

    monkeypatch.setattr(log, "_has_state", expose_legacy_after_check)
    with pytest.raises(expected):
        replay()
    assert states == [False, True]
    assert not (data / "revocations").exists()
    assert not db.in_transaction


def test_authority_marker_query_errors_fail_closed(replay_gate, monkeypatch):
    data, db, private, replay = replay_gate
    write_legacy_journal(data, private=private, nonempty=False)

    def fail_marker_read(*args, **kwargs):
        raise sqlite3.OperationalError("injected marker read failure")

    monkeypatch.setattr(log, "_markers_require_authority", fail_marker_read)
    with pytest.raises(log.RevocationReplayError, match="^replay_failed$"):
        replay()
    assert not (data / "revocations").exists()
    assert not db.in_transaction


@pytest.mark.parametrize("private,kind", [(False, "cursor"), (False, "denial"), (True, "cursor")])
def test_meta_get_survives_commit_between_size_and_payload(wal, private, kind):
    reader, writer, _ = wal
    stream_id = str(uuid4())
    if kind == "cursor":
        key = log.PREFIX + "cursor:" + stream_id
        old = dict(stream_id=stream_id, seq=9, sha256="a" * 64)
        new = {**old, "seq": 10}
    else:
        key = log.control_denial_key("role_epoch", OWNER)
        old = dict(min_epoch=9, role="viewer", status="disabled")
        new = {**old, "min_epoch": 10}
    assert len(log._json(old)) != len(log._json(new))
    log._meta_put(writer, key, old, private=private)
    wrapped = CommitAfterSizes(reader, lambda: log._meta_put(writer, key, new, private=private))
    assert log._meta_get(wrapped, key, private=private) == old
    assert wrapped.committed and wrapped.payload_selects == 1
    assert not reader.in_transaction
    assert log._meta_get(reader, key, private=private) == new
    assert not reader.in_transaction


def test_applied_snapshot_consistent_across_cursor_and_member_update(control, monkeypatch):
    assert control.reconcile_authz_version_floor(OWNER, 9) == 9
    assert control.get_member_authz(OWNER)["authz_version"] == 9
    data = control.database_path.parent
    layout = log.resolve_recovery_layout(data)
    with (
        closing(sqlite3.connect(control.database_path, isolation_level=None)) as reader,
        log._snapshot(layout) as (spool, cursors),
    ):
        assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        frame = next(f for f in log._frames(spool) if f["event"]["kind"] == "role_epoch")
        key = log.PREFIX + "cursor:" + frame["stream_id"]
        original = log._meta_get
        committed = False
        seen = {}

        def commit_after_cursor(db, marker, **kwargs):
            nonlocal committed
            value = original(db, marker, **kwargs)
            if db is reader:
                seen[marker] = value
                if marker == key and not committed:
                    committed = True
                    assert control.set_member_role(OWNER, "maintainer") == 10
                    assert control.get_member_authz(OWNER)["authz_version"] == 10
            return value

        monkeypatch.setattr(log, "_meta_get", commit_after_cursor)
        assert log._applied(reader, cursors, spool) == cursors
        assert committed and not reader.in_transaction
        denial = log.control_denial_key("role_epoch", frame["event"]["target_id"])
        assert seen[denial]["min_epoch"] == 9
        assert original(reader, denial)["min_epoch"] == 10
        assert original(reader, key)["seq"] == cursors[frame["stream_id"]]["seq"] + 1
        assert not reader.in_transaction


def test_control_snapshot_releases_read_before_writer(control):
    assert control.set_member_role(OWNER, "viewer") == 2
    data = control.database_path.parent
    layout = log.resolve_recovery_layout(data)
    with (
        closing(sqlite3.connect(control.database_path, isolation_level=None)) as reader,
        log._snapshot(layout) as (spool, cursors),
    ):
        statements = []
        reader.set_trace_callback(statements.append)
        applied, _ = log._control_snapshot_apply(
            reader, spool, cursors, data, layout["artifact_root"], layout=layout
        )
        assert applied == 1 and not reader.in_transaction
        assert statements.index("ROLLBACK") < statements.index("BEGIN IMMEDIATE")


def test_private_targets_are_read_inside_the_bound_writer_transaction(private, monkeypatch):
    session = private.create_session(OWNER, title="private session")
    original = log._private_targets
    reads = []
    with private.connection(OWNER) as db:
        log.record_revocation(
            private.data_dir, kind="session", owner_user_id=OWNER, target_id=session
        )
        layout = log.resolve_recovery_layout(private.data_dir)
        with log._snapshot(layout, OWNER) as (spool, _):
            event = next(f["event"] for f in log._frames(spool) if f["event"]["kind"] == "session")

        def targets(connection, fact):
            assert connection is db and connection.in_transaction
            reads.append(fact)
            return original(connection, fact)

        monkeypatch.setattr(log, "_private_targets", targets)
        log._apply_private(db, event, private.data_dir)
        assert reads == [event]
        assert not db.in_transaction
        assert db.execute(
            "SELECT title,deleted_at IS NOT NULL FROM agent_sessions WHERE session_id=?", (session,)
        ).fetchone()[:] == ("", 1)


@pytest.mark.parametrize("private", [False, True])
def test_meta_get_rejects_oversized_cell_before_payload(wal, private):
    reader, writer, _ = wal
    key = log.PREFIX + "legacy:test"
    log._meta_put(writer, key, "x" * CELL_BYTES, private=private)
    wrapped = CommitAfterSizes(reader, lambda: None)
    with pytest.raises(log.RevocationReplayError, match="^replay_failed$"):
        log._meta_get(wrapped, key, private=private)
    assert wrapped.payload_selects == 0
    assert not reader.in_transaction


@pytest.mark.parametrize("private", [False, True])
def test_meta_get_rejects_enlarged_cell_on_next_snapshot(wal, private):
    reader, writer, _ = wal
    key, old = log.PREFIX + "legacy:test", {"seq": 9}
    log._meta_put(writer, key, old, private=private)
    wrapped = CommitAfterSizes(
        reader, lambda: log._meta_put(writer, key, "x" * CELL_BYTES, private=private)
    )
    assert log._meta_get(wrapped, key, private=private) == old
    assert wrapped.committed and wrapped.payload_selects == 1
    assert not reader.in_transaction
    wrapped.payload_selects = 0
    with pytest.raises(log.RevocationReplayError, match="^replay_failed$"):
        log._meta_get(wrapped, key, private=private)
    assert wrapped.payload_selects == 0
    assert not reader.in_transaction


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("probe", [False, True], ids=["require", "probe"])
def test_authority_marker_scan_uses_one_snapshot(wal, tmp_path, private, probe):
    reader, writer, _ = wal
    key = log.PREFIX + "legacy:test"
    empty = dict(bytes=0, count=0, sha256=hashlib.sha256(b"").hexdigest())
    log._meta_put(writer, key, empty, private=private)
    wrapped = CommitAfterSizes(
        reader, lambda: log._meta_put(writer, key, {**empty, "count": 10}, private=private)
    )
    layout = {"deployment_id": None}
    if probe:
        assert not log._markers_require_authority(wrapped, tmp_path, private=private)
    else:
        log._require_authority_for_markers(wrapped, layout, private=private)
    assert wrapped.committed and not reader.in_transaction
    if probe:
        assert log._markers_require_authority(reader, tmp_path, private=private)
    else:
        with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
            log._require_authority_for_markers(reader, layout, private=private)
    assert not reader.in_transaction


@pytest.mark.parametrize("private", [False, True])
def test_authority_marker_probe_exempts_only_verified_legacy_checkpoints(wal, tmp_path, private):
    reader, writer, _ = wal
    table, column = ("note_sync_cursors", "source_app") if private else ("wb_runtime_meta", "key")
    log._meta_put(writer, "unrelated", True, private=private)
    key = log.PREFIX + "legacy:test"
    empty = dict(bytes=0, count=0, sha256=hashlib.sha256(b"").hexdigest())
    log._meta_put(writer, key, empty, private=private)
    assert not log._markers_require_authority(reader, tmp_path, private=private)
    assert not reader.in_transaction
    log._meta_put(writer, log.PREFIX + "legacy:test", {"count": 1}, private=private)
    assert log._markers_require_authority(reader, tmp_path, private=private)
    assert not reader.in_transaction
    log._meta_put(writer, key, empty, private=private)
    for suffix in ("cursor:test", "deny:test", "session:test", "unknown:test"):
        key = log.PREFIX + suffix
        log._meta_put(writer, key, True, private=private)
        assert log._markers_require_authority(reader, tmp_path, private=private)
        assert not reader.in_transaction
        writer.execute(f"DELETE FROM {table} WHERE {column}=?", (key,))
    assert not log._markers_require_authority(reader, tmp_path, private=private)
    assert not reader.in_transaction


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("damage", ["malformed", "oversized"])
def test_authority_marker_probe_rejects_invalid_metadata(wal, tmp_path, private, damage):
    reader, writer, _ = wal
    key = log.PREFIX + "legacy:test"
    log._meta_put(writer, key, "x" * CELL_BYTES if damage == "oversized" else {}, private=private)
    expected = log.RevocationReplayError
    if damage == "malformed":
        table, column, value = (
            ("note_sync_cursors", "source_app", "cursor")
            if private
            else ("wb_runtime_meta", "key", "value")
        )
        writer.execute(f"UPDATE {table} SET {value}=? WHERE {column}=?", ("{", key))
        expected = log.RevocationIntegrityError
    wrapped = CommitAfterSizes(reader, lambda: None)
    with pytest.raises(expected):
        log._markers_require_authority(wrapped, tmp_path, private=private)
    assert wrapped.payload_selects == (0 if damage == "oversized" else 1)
    assert not reader.in_transaction


@pytest.mark.parametrize("private", [False, True])
def test_read_snapshots_work_on_mode_ro_connections(wal, tmp_path, private):
    _, writer, path = wal
    key = log.PREFIX + "legacy:test"
    empty = dict(bytes=0, count=0, sha256=hashlib.sha256(b"").hexdigest())
    log._meta_put(writer, key, empty, private=private)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, isolation_level=None)) as db:
        with log._read_snapshot(db):
            assert db.in_transaction
            assert log._meta_get(db, key, private=private) == empty
        assert not db.in_transaction
        assert log._meta_get(db, key, private=private) == empty
        assert not db.in_transaction
        assert log._applied(db, {}, io.BytesIO(), private=private) == {}
        assert not db.in_transaction
        log._require_authority_for_markers(db, {"deployment_id": None}, private=private)
        assert not db.in_transaction
        assert not log._markers_require_authority(db, tmp_path, private=private)
        assert not db.in_transaction
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            log._meta_put(db, key, True, private=private)


@pytest.mark.parametrize("begin", ["BEGIN DEFERRED", "SAVEPOINT caller"])
@pytest.mark.parametrize("fail", [False, True])
def test_read_snapshot_preserves_caller_transaction_and_savepoint(wal, begin, fail):
    reader, writer, _ = wal
    key, value = log.PREFIX + "legacy:test", {"seq": 9}
    reader.execute(begin)
    log._meta_put(reader, key, value)
    with pytest.raises(RuntimeError, match="injected") if fail else nullcontext():
        with log._read_snapshot(reader):
            assert log._meta_get(reader, key) == value
            log._meta_put(reader, key, {"seq": 10})
            if fail:
                raise RuntimeError("injected")
    assert reader.in_transaction
    assert log._meta_get(reader, key) == {"seq": 10}
    assert log._meta_get(writer, key) is None  # The helper never committed the caller's writes.
    if begin.startswith("SAVEPOINT"):
        reader.execute("ROLLBACK TO caller")
        assert log._meta_get(reader, key) is None
        reader.execute("RELEASE caller")
    else:
        reader.rollback()
    assert not reader.in_transaction
    assert log._meta_get(reader, key) is None


@pytest.mark.parametrize("begin", ["BEGIN DEFERRED", "SAVEPOINT caller"])
@pytest.mark.parametrize("private", [False, True])
def test_meta_get_error_preserves_caller_transaction(wal, begin, private):
    reader, writer, _ = wal
    key = log.PREFIX + "legacy:test"
    reader.execute(begin)
    log._meta_put(reader, key, "x" * CELL_BYTES, private=private)
    with pytest.raises(log.RevocationReplayError, match="^replay_failed$"):
        log._meta_get(reader, key, private=private)
    assert reader.in_transaction
    assert log._meta_get(writer, key, private=private) is None
    if begin.startswith("SAVEPOINT"):
        reader.execute("ROLLBACK TO caller")
        reader.execute("RELEASE caller")
    else:
        reader.rollback()
    assert log._meta_get(reader, key, private=private) is None


@pytest.mark.parametrize("private", [False, True])
def test_applied_error_closes_its_owned_snapshot(wal, private):
    reader, writer, _ = wal
    stream_id = str(uuid4())
    log._meta_put(
        writer, log.PREFIX + "cursor:" + stream_id, log._empty_cursor(stream_id), private=private
    )
    with pytest.raises(log.RecoveryRequiredError, match="^revocation_missing$"):
        log._applied(reader, {}, io.BytesIO(), private=private)
    assert not reader.in_transaction


@pytest.mark.parametrize("fail", [False, True])
def test_read_snapshot_closes_only_its_owned_transaction(wal, fail):
    reader, _, _ = wal
    with pytest.raises(RuntimeError, match="injected") if fail else nullcontext():
        with log._read_snapshot(reader):
            assert reader.in_transaction
            assert log._meta_get(reader, "absent") is None
            assert reader.in_transaction
            if fail:
                raise RuntimeError("injected")
    assert not reader.in_transaction
