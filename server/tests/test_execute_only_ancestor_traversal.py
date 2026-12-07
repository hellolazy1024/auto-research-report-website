"""Real Linux DAC, inotify, durability and lock coverage for execute-only traversal."""

import errno
import fcntl
import gc
import hashlib
import json
import os
import pwd
import runpy
import sqlite3
import struct
import subprocess
import sys
import tempfile
import traceback
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_agent_v4_storage_and_kb import OWNER, REPORT, current_baseline

from research_workbench.agent_notes.secret_resolver import (
    EnvOrFileIntegrationSecretResolver,
    SecretNotFoundError,
)
from research_workbench.agent_storage import (
    ControlPlaneStore,
    UserKBConnectionPool,
    migrate_control_plane_to_v4,
)
from research_workbench.agent_storage import control_schema as control
from research_workbench.agent_storage import recovery as ops
from research_workbench.agent_storage import revocation_log as log
from research_workbench.agent_storage import user_kb_store as kb_module
from research_workbench.archive_backup import backup_v4
from research_workbench.report_release import SafeDirectory
from research_workbench.research import files as artifact_files
from research_workbench.research.files import MIMES, ReportFiles
from research_workbench.runner import load_configuration, read_private_file
from research_workbench.runtime import InstanceLock, open_private_directory

REPOSITORY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY))
from scripts.phase2d import _common as c  # noqa: E402
from scripts.phase2d import log_sentinel  # noqa: E402

STARTUP = runpy.run_path(str(REPOSITORY / "deploy/phase2d/check_v4_startup.py"))
pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not hasattr(os, "O_PATH"), reason="Linux O_PATH regression"
)


@pytest.fixture(params=[True, False], ids=["proc", "no-proc"])
def proc_mode(request, monkeypatch):
    monkeypatch.setattr(control, "_proc_fd_available", lambda: request.param)
    monkeypatch.setattr(kb_module, "_proc_fd_available", lambda: request.param)
    return request.param


@pytest.fixture
def unprivileged():
    """Run directly in non-root CI, or fork and permanently drop root privileges.

    Imports happen before the fork because this checkout may be inside /root.
    Every data inode is in a disposable /tmp directory, never a production path.
    """

    def checked_case(case, root):
        # Fork children exit without pytest's normal teardown. Surface any
        # ResourceWarning raised by finalizers there, and count every live fd.
        control._control_path_watch.cache_clear()
        gc.collect()
        before = len(os.listdir("/proc/self/fd"))
        unraisable = []
        previous = sys.unraisablehook
        sys.unraisablehook = unraisable.append
        try:
            case(root)
        finally:
            try:
                control._control_path_watch.cache_clear()
                gc.collect()
            finally:
                sys.unraisablehook = previous
        assert not unraisable, [event.exc_value for event in unraisable]
        assert len(os.listdir("/proc/self/fd")) == before

    def run(case, *, prepare=None):
        account = None
        if os.geteuid() == 0:
            for name in ("nobody", "workbenchapi"):
                try:
                    account = pwd.getpwnam(name)
                except KeyError:
                    continue
                if account.pw_uid:
                    break
            if account is None or not account.pw_uid:
                pytest.skip("no unprivileged test account available")
        with tempfile.TemporaryDirectory(prefix="opath-regression-", dir="/tmp") as temporary:
            root = Path(temporary)
            if account is not None:
                os.chown(root, account.pw_uid, account.pw_gid)
            if prepare is not None:
                prepare(root, account)
            if account is None:
                checked_case(case, root)
                return
            reader, writer = os.pipe()
            child = os.fork()
            if child == 0:
                os.close(reader)
                try:
                    os.setgroups([])
                    os.setgid(account.pw_gid)
                    os.setuid(account.pw_uid)
                    assert os.geteuid() != 0
                    checked_case(case, root)
                except BaseException:
                    os.write(writer, traceback.format_exc().encode()[:60000])
                    os._exit(1)
                os._exit(0)
            os.close(writer)
            try:
                with os.fdopen(reader, "rb") as stream:
                    errors = stream.read().decode()
            finally:
                _, status = os.waitpid(child, 0)
            assert os.waitstatus_to_exitcode(status) == 0, errors

    return run


@contextmanager
def execute_only(path, mode=0o111):
    before = path.stat().st_mode & 0o7777
    path.chmod(mode)
    try:
        with pytest.raises(PermissionError) as rejected:
            os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        assert rejected.value.errno == errno.EACCES
        descriptor = os.open(path, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            assert os.fstat(descriptor).st_ino == path.stat().st_ino
        finally:
            os.close(descriptor)
        yield path
    finally:
        path.chmod(before)


def private(path, raw=b"private"):
    path.write_bytes(raw)
    path.chmod(0o600)
    return path


def database(root):
    data = root / "data"
    data.mkdir(mode=0o700)
    (data / "private-agents").mkdir(mode=0o700)
    path = data / "workbench.sqlite3"
    current_baseline(path)
    path.chmod(0o600)
    migrate_control_plane_to_v4(path)
    return path


@pytest.mark.parametrize(
    "damage", [None, "parent_link", "leaf_link", "dotdot", "mode_0644", "mode_0640", "hardlink"]
)
def test_runner_configuration_through_execute_only_ancestors(unprivileged, damage):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        settings = {"WORKBENCH_WEB_DIR": "/reviewed/web"}
        path = private(ancestor / "config.json", json.dumps(settings).encode())
        selected = path
        if damage == "parent_link":
            (root / "alias").symlink_to(ancestor, target_is_directory=True)
            selected = root / "alias" / path.name
        elif damage == "leaf_link":
            selected = ancestor / "alias.json"
            selected.symlink_to(path)
        elif damage == "dotdot":
            selected = ancestor / ".." / ancestor.name / path.name
        elif damage in {"mode_0644", "mode_0640"}:
            path.chmod(int(damage[-4:], 8))
        elif damage == "hardlink":
            os.link(path, root / "linked")
        with execute_only(ancestor):
            if damage:
                with pytest.raises(ValueError):
                    read_private_file(selected, max_bytes=4096)
                with pytest.raises(ValueError):
                    load_configuration(selected)
            else:
                assert read_private_file(path, max_bytes=4096) == json.dumps(settings).encode()
                assert load_configuration(path) == settings
                with pytest.raises(ValueError):
                    read_private_file(path, max_bytes=1)

    unprivileged(case)


@pytest.mark.parametrize("damage", [None, "parent_link", "leaf_link"])
def test_secret_resolver_through_execute_only_ancestors(unprivileged, damage):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        secret = "synthetic-secret-value"
        path = private(ancestor / "secrets.json", json.dumps({"notes": {"key": secret}}).encode())
        selected = path
        if damage == "parent_link":
            (root / "alias").symlink_to(ancestor, target_is_directory=True)
            selected = root / "alias" / path.name
        elif damage == "leaf_link":
            selected = ancestor / "alias.json"
            selected.symlink_to(path)
        with execute_only(ancestor):
            env = {"WORKBENCH_NOTES_SECRETS_FILE": str(selected)}
            if damage:
                with pytest.raises(SecretNotFoundError):
                    EnvOrFileIntegrationSecretResolver.from_env(env)
            else:
                resolver = EnvOrFileIntegrationSecretResolver.from_env(env)
                assert resolver.resolve("notes", "key") == secret.encode()

    unprivileged(case)


def test_control_verification_store_and_startup_through_execute_only(unprivileged, proc_mode):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        path = database(ancestor)
        with execute_only(ancestor):
            assert len(control.verify_control_plane_v4(path).tables) == 36
            with ControlPlaneStore(path).connection() as db:
                assert db.execute("PRAGMA schema_version").fetchone()[0] > 0
            with pytest.MonkeyPatch.context() as patch:
                patch.setitem(STARTUP["main"].__globals__, "Path", lambda _: path.parent)
                assert STARTUP["main"]() == 0

    unprivileged(case)


def test_control_rejects_nested_nonroot_execute_only_ancestors(unprivileged, proc_mode):
    def case(root):
        outer = root / "outer"
        outer.mkdir(mode=0o700)
        inner = outer / "inner"
        inner.mkdir(mode=0o700)
        path = database(inner)
        assert outer.stat().st_uid == inner.stat().st_uid == os.geteuid() != 0
        with execute_only(outer), execute_only(inner):
            with pytest.raises(
                control.ControlSchemaError, match="unsafe Control-Plane database path"
            ) as rejected:
                with control._open_control(path):
                    pytest.fail("nested non-root execute-only ancestors accepted")
            assert rejected.value.__cause__.errno == errno.EACCES
        with control._open_control(path) as db:
            assert db.execute("SELECT 1").fetchone() == (1,)

    unprivileged(case)


@pytest.mark.parametrize("readonly", [False, True])
def test_execute_only_ancestor_rename_restore_still_triggers_watch(
    unprivileged, readonly, proc_mode
):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        path = database(ancestor)
        original = sqlite3.connect
        moved = root / "moved"
        observed = []

        def race(*args, **kwargs):
            ancestor.rename(moved)
            moved.rename(ancestor)
            db = original(*args, **kwargs)
            observed.append(db)
            return db

        with execute_only(ancestor), pytest.MonkeyPatch.context() as patch:
            patch.setattr(control.sqlite3, "connect", race)
            with pytest.raises(control.ControlSchemaError, match="path changed during open"):
                with control._open_control(path, readonly=readonly):
                    pytest.fail("rename-away/restore reached caller")
            assert len(observed) == 1
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                observed[0].execute("SELECT 1")
        with control._open_control(path, readonly=readonly) as db:
            assert db.execute("SELECT 1").fetchone() == (1,)

    unprivileged(case)


@pytest.mark.parametrize(
    "damage", ["writable_execute_only", "parent_link", "leaf_unreadable", "writable_parent"]
)
def test_control_unsafe_paths_remain_rejected(unprivileged, damage, proc_mode):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        path = database(ancestor)
        if damage == "parent_link":
            (root / "alias").symlink_to(ancestor, target_is_directory=True)
            path = root / "alias" / "data" / path.name
        with execute_only(ancestor, 0o311 if damage == "writable_execute_only" else 0o111):
            if damage == "leaf_unreadable":
                path.parent.chmod(0o111)
            elif damage == "writable_parent":
                path.parent.chmod(0o770)
            try:
                with pytest.raises(control.ControlSchemaError):
                    with control._open_control(path):
                        pytest.fail("unsafe database path accepted")
            finally:
                if damage in {"leaf_unreadable", "writable_parent"}:
                    path.parent.chmod(0o700)

    unprivileged(case)


def test_root_owned_execute_only_chain_can_skip_unwatchable_ancestors(unprivileged, proc_mode):
    if os.geteuid() != 0:
        pytest.skip("root ownership fixture requires root")

    def prepare(root, account):
        ancestor = root / "root-owned"
        ancestor.mkdir(mode=0o711)
        inner = ancestor / "root-owned-inner"
        inner.mkdir(mode=0o711)
        data = inner / "data"
        data.mkdir(mode=0o700)
        os.chown(data, account.pw_uid, account.pw_gid)

    def case(root):
        inner = root / "root-owned" / "root-owned-inner"
        with pytest.raises(PermissionError):
            os.open(inner, os.O_RDONLY | os.O_DIRECTORY)
        path = inner / "data" / "workbench.sqlite3"
        current_baseline(path)
        path.chmod(0o600)
        migrate_control_plane_to_v4(path)
        assert len(control.verify_control_plane_v4(path).tables) == 36
        pool = UserKBConnectionPool(path.parent)
        try:
            with pool.acquire(OWNER):
                pass
            with pool.acquire(OWNER):
                pass
        finally:
            pool.close_all()

    unprivileged(case, prepare=prepare)


def test_entry_watch_filters_are_per_descriptor_and_preserve_masks(unprivileged):
    def case(root):
        watched, sibling = root / "watched", root / "sibling"
        watched.mkdir(mode=0o700)
        sibling.mkdir(mode=0o700)
        descriptors = [os.open(p, os.O_RDONLY | os.O_DIRECTORY) for p in (watched, sibling)]
        watch = control._ControlPathWatch()
        try:
            with watch:
                wd = watch.add(descriptors[0])
                assert watch.add(descriptors[0], entries=True, entry_name="ancestor") == wd
                watch.add(descriptors[1], entries=True)
                private(watched / "database")
                private(sibling / "ancestor")
                watch.check("database")
                private(watched / "ancestor")
                with pytest.raises(control.ControlSchemaError, match="path changed"):
                    watch.check("database")
            assert not watch._entry_names and not watch._watches
            with watch:
                watch.add(descriptors[0])
                watch.add(descriptors[0], entries=True, entry_name="ancestor")
                watched.rename(root / "renamed")
                with pytest.raises(control.ControlSchemaError, match="path changed"):
                    watch.check("database")
        finally:
            watch._finalize()
            for descriptor in descriptors:
                os.close(descriptor)

    unprivileged(case)


def test_recovery_directories_files_and_lock_probe_through_execute_only(unprivileged):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        data = ancestor / "data"
        data.mkdir(mode=0o700)
        path = private(data / "private.json")
        with execute_only(ancestor):
            assert ops.safe_path(path) == path
            with ops.directory(data, create=True) as descriptor:
                os.fsync(descriptor)
                assert os.listdir(descriptor) == [path.name]
                fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
            with ops.private_file(path) as descriptor:
                assert os.read(descriptor, 100) == b"private"
            with ops.directory(data / "new" / "nested", create=True) as descriptor:
                os.fsync(descriptor)
            info = path.stat()
            result = subprocess.run(
                ["/usr/bin/python3", "-W", "error::ResourceWarning", "-c", ops._LOCK_PROBE],
                input=json.dumps([[str(path), [info.st_dev, info.st_ino], []]]),
                capture_output=True,
                text=True,
                check=True,
            )
            assert result.stdout.strip() == "0" and not result.stderr
        with execute_only(data):
            assert ops.safe_path(path) == path
            with ops.directory(data, private=False, traverse=True) as descriptor:
                assert fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_PATH
            with ops.private_file(path, private=False) as descriptor:
                assert os.read(descriptor, 100) == b"private"

    unprivileged(case)


def test_revocation_authority_with_execute_only_immediate_parent(unprivileged):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        data = root / "data"
        data.mkdir(mode=0o700)
        authority = ancestor / "revocations"
        authority.mkdir(mode=0o700)
        with execute_only(ancestor):
            with log._directory(authority, create=True) as descriptor:
                os.fsync(descriptor)
                fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
            metadata = log.initialize_revocation_root(authority)
            assert metadata == log.initialize_revocation_root(authority)
            assert log.recovery_ready(data, revocation_dir=authority)["ready"]
            with log._authority_lock(authority):
                with pytest.raises(ops.OperationError, match="lock_unavailable"):
                    with ops.authority_fence(authority):
                        pytest.fail("authority fence failed to coordinate on root inode")
            with ops.authority_fence(authority), log._authority_lock(authority, shared=True):
                pass
            result = log.record_revocation(
                data, kind="report", owner_user_id=OWNER, target_id=REPORT, revocation_dir=authority
            )
            assert result["cursor"]["seq"] == 1 and result["appended"]

    unprivileged(case)


def test_authority_first_creation_is_serialized_and_shared_reads_create_nothing(unprivileged):
    def case(root):
        authority = root / "new-parent" / "revocations"
        with pytest.raises(FileNotFoundError):
            with log._authority_lock(authority, shared=True):
                pytest.fail("shared read created authority")
        assert not list(root.iterdir())
        assert log.recovery_ready(root, revocation_dir=authority)["ready"]
        assert not list(root.iterdir())
        with ThreadPoolExecutor(max_workers=8) as workers:
            results = list(
                workers.map(lambda _: log.initialize_revocation_root(authority), range(16))
            )
        assert all(result == results[0] for result in results)
        assert authority.stat().st_mode & 0o777 == 0o700

    unprivileged(case)


def test_real_v4_backup_and_verify_through_execute_only_ancestor(unprivileged):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        path = database(ancestor)
        authority = ancestor / "revocations"
        authority.mkdir(mode=0o700)
        log.write_recovery_layout(path.parent, revocation_dir=authority)
        assert log.replay_revocations(path.parent)["ready"]
        with execute_only(ancestor), pytest.MonkeyPatch.context() as patch:
            # The lock probe is stdlib-only; the release interpreter may be under /root.
            patch.setattr(ops.sys, "executable", "/usr/bin/python3")
            receipt = backup_v4(path.parent, root / "bundle", source_commit="a" * 40, dry_run=False)
            assert receipt["ok"] and receipt["recovery_ready"]
            verified = ops.verify_v4(path.parent)
            assert verified["ok"] and verified["recovery_ready"]

    unprivileged(case)


def test_safe_directory_read_stat_inventory_and_traverse_only_parents(unprivileged):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        leaf = ancestor / "reports"
        leaf.mkdir(mode=0o700)
        nested = leaf / "nested"
        nested.mkdir(mode=0o700)
        path = private(nested / "report.html", b"report")
        with execute_only(ancestor), SafeDirectory(leaf) as directory:
            assert directory.read("nested/report.html") == b"report"
            assert directory.stat("nested/report.html").st_ino == path.stat().st_ino
            assert directory.inventory() == {"nested/report.html"}
            os.fsync(directory.fd)
            with execute_only(nested):
                assert directory.read("nested/report.html") == b"report"
                assert directory.stat("nested/report.html").st_size == 6
            (leaf / "alias").symlink_to(nested, target_is_directory=True)
            with pytest.raises(OSError):
                directory.read("alias/report.html")
        (root / "alias").symlink_to(ancestor, target_is_directory=True)
        with pytest.raises(OSError):
            SafeDirectory(root / "alias" / "reports")

    unprivileged(case)


def test_artifact_store_stages_commits_and_reads_through_execute_only(unprivileged):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        readable = ancestor / "readable"
        readable.mkdir(mode=0o700)
        artifact_root = readable / "artifacts"
        contents = {"json": b'{"version":"v1"}', "html": b"<p>private report</p>"}
        manifest = {
            fmt: dict(
                bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
                version=1,
                contentType=MIMES[fmt],
            )
            for fmt, raw in contents.items()
        }
        with execute_only(ancestor):
            files = ReportFiles(artifact_root)
            committed, verified = [], []

            def commit(refs, metadata):
                committed.append((refs, metadata))
                return refs

            refs = files.publish(
                REPORT,
                OWNER,
                manifest,
                lambda fmt: [contents[fmt]],
                cancelled=lambda: False,
                verified=verified.append,
                commit=commit,
            )
            assert len(committed) == 1 and verified == ["v1"]
            for fmt, meta in manifest.items():
                with files.open(
                    refs[fmt]["storage_key"], meta, report_id=REPORT, fmt=fmt
                ) as stream:
                    assert stream.read() == contents[fmt]
            (root / "alias").symlink_to(ancestor, target_is_directory=True)
            with pytest.raises(OSError):
                ReportFiles(root / "alias" / "readable" / "artifacts")

    unprivileged(case)


def test_runtime_directory_and_instance_lock_keep_readable_leaf(unprivileged):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        leaf = ancestor / "runtime"
        leaf.mkdir(mode=0o700)
        with execute_only(ancestor):
            descriptor = open_private_directory(leaf, create=True)
            try:
                os.fsync(descriptor)
                assert not fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_PATH
            finally:
                os.close(descriptor)
            with InstanceLock(leaf):
                with pytest.raises(RuntimeError, match="already in use"):
                    with InstanceLock(leaf):
                        pytest.fail("duplicate instance lock")

    unprivileged(case)


@pytest.mark.parametrize("mode", [0o750, 0o770, 0o111])
def test_log_sentinel_read_only_capability_allows_log_modes(unprivileged, mode):
    def case(root):
        logs = root / "logs"
        logs.mkdir(mode=0o700)
        path = private(logs / "runtime.log", b"INFO runtime_event\n")
        before = logs.stat().st_mode & 0o777
        try:
            logs.chmod(mode)
            assert log_sentinel.scan([path])["ok"]
            if mode == 0o111:
                with pytest.raises(PermissionError):
                    os.open(logs, os.O_RDONLY | os.O_DIRECTORY)
            if mode == 0o770:
                for name in ("db.sqlite3", "config.json", "backup", "canary.json", "receipt.json"):
                    with pytest.raises(c.Refused, match="unsafe_ancestor"):
                        c.path(logs / name)
                with pytest.raises(c.Refused):
                    c.mode(path, 0o600)
                with pytest.raises(c.Refused):
                    c.emit({"ok": True}, logs / "receipt.json")
        finally:
            logs.chmod(before)

    unprivileged(case)


@pytest.mark.parametrize("directory_mode", [0o750, 0o770])
@pytest.mark.parametrize("file_mode", [0o666, 0o662, 0o772])
def test_log_sentinel_rejects_world_writable_log_in_safe_directory(
    unprivileged, directory_mode, file_mode
):
    def case(root):
        logs = root / "logs"
        logs.mkdir(mode=0o700)
        path = private(logs / "runtime.log", b"INFO runtime_event\n")
        logs.chmod(directory_mode)
        assert log_sentinel.scan([path])["ok"]
        path.chmod(file_mode)
        with pytest.raises(c.Refused, match="^unsafe_log_permissions$"):
            log_sentinel.scan([path])

    unprivileged(case)


@pytest.mark.parametrize(
    "damage",
    [
        "world_write",
        "world_write_group",
        "ancestor_link",
        "leaf_link",
        "hardlink",
        "fifo",
        "directory",
        "missing",
        "oversize",
    ],
)
def test_log_sentinel_rejects_unsafe_input(unprivileged, damage):
    def case(root):
        logs = root / "logs"
        logs.mkdir(mode=0o700)
        path = private(logs / "runtime.log", b"INFO runtime_event\n")
        selected = path
        if damage == "ancestor_link":
            (root / "alias").symlink_to(logs, target_is_directory=True)
            selected = root / "alias" / path.name
        elif damage == "leaf_link":
            selected = logs / "alias.log"
            selected.symlink_to(path)
        elif damage == "hardlink":
            os.link(path, root / "hardlink")
        elif damage == "fifo":
            path.unlink()
            os.mkfifo(path, 0o600)
        elif damage == "directory":
            path.unlink()
            path.mkdir(mode=0o700)
        elif damage == "missing":
            path.unlink()
        elif damage == "oversize":
            with path.open("r+b") as stream:
                stream.truncate(128 * 1024 * 1024 + 1)
        try:
            logs.chmod({"world_write": 0o777, "world_write_group": 0o772}.get(damage, 0o750))
            with pytest.raises(c.Refused):
                log_sentinel.scan([selected])
        finally:
            logs.chmod(0o700)

    unprivileged(case)


def test_log_reader_bounds_growth_and_handles_repeated_component_names(unprivileged):
    def case(root):
        logs = root / "repeat.log"
        logs.mkdir(mode=0o700)
        path = private(logs / "repeat.log", b"abcdef")
        with pytest.raises(c.Refused, match="log_too_large"):
            c.read_log_text(path, max_bytes=5)
        original = os.fstat

        def understated(descriptor):
            info = original(descriptor)
            if info.st_ino == path.stat().st_ino:
                values = list(info)
                values[6] = 0
                return os.stat_result(values)
            return info

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(c.os, "fstat", understated)
            with pytest.raises(c.Refused, match="log_too_large"):
                c.read_log_text(path, max_bytes=5)
        assert c.read_log_text(path, max_bytes=6) == "abcdef"

    unprivileged(case)


def test_repeated_success_and_failure_paths_leave_no_directory_or_file_fds(unprivileged, proc_mode):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        path = database(ancestor)
        config = private(ancestor / "config.json", b'{"WORKBENCH_WEB_DIR":"/reviewed/web"}')
        secret = private(ancestor / "secrets.json", b'{"notes":{"key":"synthetic-secret-value"}}')
        with execute_only(ancestor):
            # Prime the intentionally cached anonymous inotify queue.
            control.verify_control_plane_v4(path)
            before = len(os.listdir("/proc/self/fd"))
            for _ in range(20):
                load_configuration(config)
                EnvOrFileIntegrationSecretResolver.from_env(
                    {"WORKBENCH_NOTES_SECRETS_FILE": str(secret)}
                )
                c.read_log_text(config)
                control.verify_control_plane_v4(path)
                with pytest.raises(ValueError):
                    read_private_file(config, max_bytes=1)
                with pytest.raises(c.Refused):
                    c.read_log_text(ancestor / "absent")
                with pytest.raises(FileNotFoundError):
                    with ops.private_file(ancestor / "absent", private=False):
                        pass
            gc.collect()
            assert len(os.listdir("/proc/self/fd")) == before

    unprivileged(case)


@pytest.mark.parametrize("watch_error", [errno.EACCES, errno.EPERM, errno.ENOSPC])
@pytest.mark.parametrize("kind", ["control", "kb"])
def test_database_parent_entry_watch_is_mandatory(unprivileged, watch_error, proc_mode, kind):
    def case(root):
        if kind == "kb" and proc_mode:
            return  # Existing proc-mode KB opens do not use path watches.
        path = database(root)
        pool = UserKBConnectionPool(path.parent)
        if kind == "kb":
            with pool.acquire(OWNER):
                pass
            pool.evict(OWNER)
            path = path.parent / "private-agents" / OWNER / "agent_kb.sqlite3"
        original = control._ControlPathWatch.add
        parent_ino = path.parent.stat().st_ino

        def refused(watch, directory, **kwargs):
            if os.fstat(directory).st_ino == parent_ino and kwargs.get("entries"):
                raise OSError(watch_error, "injected leaf watch failure")
            return original(watch, directory, **kwargs)

        before = len(os.listdir("/proc/self/fd"))
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(control._ControlPathWatch, "add", refused)
            with pytest.raises((control.ControlSchemaError, OSError)) as rejected:
                with control._open_control(path) if kind == "control" else pool.acquire(OWNER):
                    pytest.fail("database parent watch failure was skipped")
            assert (rejected.value.__cause__ or rejected.value).errno == watch_error
        pool.close_all()
        assert len(os.listdir("/proc/self/fd")) == before
        if kind == "control":
            control.verify_control_plane_v4(path)

    unprivileged(case)


@pytest.mark.parametrize(
    "mask", [0x4000, 0x8000, None], ids=["overflow", "lost-watch", "lost-queue"]
)
def test_control_watch_loss_fails_closed_without_fd_leaks(unprivileged, proc_mode, mask):
    def case(root):
        path = database(root)
        original = os.read
        injected = []

        def check(watch, basename):
            def read(descriptor, size):
                if descriptor == watch.fd and not injected:
                    injected.append(True)
                    return b"" if mask is None else struct.pack("iIII", -1, mask, 0, 0)
                return original(descriptor, size)

            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(os, "read", read)
                return original_check(watch, basename)

        original_check = control._ControlPathWatch.check
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(control._ControlPathWatch, "check", check)
            with pytest.raises(control.ControlSchemaError, match="path (changed|watch lost)"):
                with control._open_control(path):
                    pytest.fail("watch loss reached caller")
        assert injected
        control.verify_control_plane_v4(path)

    unprivileged(case)


@pytest.mark.parametrize("kind", ["control", "kb"])
def test_proc_disappearance_never_switches_mode_and_closes_connection(unprivileged, kind):
    def case(root):
        path = database(root)
        pool = UserKBConnectionPool(path.parent)
        original_connect, original_readlink = sqlite3.connect, os.readlink
        probes, connections = [], []

        def probe():
            probes.append(True)
            return True

        def connect(*args, **kwargs):
            db = original_connect(*args, **kwargs)
            connections.append(db)
            return db

        def readlink(path, *args, **kwargs):
            if str(path).startswith("/proc/self/fd/"):
                raise FileNotFoundError(errno.ENOENT, "proc disappeared after connect")
            return original_readlink(path, *args, **kwargs)

        def forbidden(*args, **kwargs):
            pytest.fail("normal open silently switched to no-proc mode")

        try:
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(control, "_proc_fd_available", probe)
                patch.setattr(kb_module, "_proc_fd_available", probe)
                patch.setattr(control, "_ControlPathGuard", forbidden)
                patch.setattr(kb_module, "_ControlPathGuard", forbidden)
                patch.setattr(sqlite3, "connect", connect)
                patch.setattr(os, "readlink", readlink)
                with pytest.raises((ValueError, OSError)):
                    with control._open_control(path) if kind == "control" else pool.acquire(OWNER):
                        pytest.fail("open continued after proc disappeared")
            assert probes == [True] and len(connections) == 1
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                connections[0].execute("SELECT 1")
        finally:
            pool.close_all()

    unprivileged(case)


@pytest.mark.parametrize("unsafe", [False, True])
def test_kb_execute_only_ancestor_guard(unprivileged, proc_mode, unsafe):
    def case(root):
        ancestor = root / "ancestor"
        ancestor.mkdir(mode=0o700)
        data = ancestor / "data"
        data.mkdir(mode=0o700)
        pool = UserKBConnectionPool(data)
        try:
            with execute_only(ancestor, 0o311 if unsafe else 0o111):
                if unsafe and not proc_mode:
                    with pytest.raises((ValueError, OSError)):
                        with pool.acquire(OWNER):
                            pytest.fail("writable unwatchable ancestor accepted")
                else:
                    with pool.acquire(OWNER) as db:
                        assert (
                            db.execute("SELECT owner_user_id FROM agent_kb_meta").fetchone()[0]
                            == OWNER
                        )
                    with pool.acquire(OWNER):
                        pass
        finally:
            pool.close_all()

    unprivileged(case)


def test_no_proc_registration_and_mask_expansion_verify_pinned_directory(unprivileged):
    def case(root):
        leaf = root / "leaf"
        leaf.mkdir(mode=0o700)
        initialize, add, remove = control._inotify_functions()
        moved = root / "moved"
        masks = []

        def race(fd, name, mask):
            assert mask & 0x02000000  # IN_DONT_FOLLOW on every registration.
            masks.append(mask)
            if os.fsdecode(name) == str(leaf) and mask & 0x100:
                leaf.rename(moved)
                leaf.mkdir(mode=0o700)
            return add(fd, name, mask)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(control, "_inotify_functions", lambda: (initialize, race, remove))
            guard = control._ControlPathGuard(leaf)
            try:
                with pytest.raises(control.ControlSchemaError, match="path changed"):
                    guard.enable_entries()
            finally:
                guard.close()
        assert masks and not guard.chain and not guard.watch._finalize.alive

    unprivileged(case)


@pytest.mark.parametrize(
    "module", [ops, log, artifact_files], ids=["recovery", "revocations", "artifacts"]
)
def test_fsync_reopens_opath_inode_and_closes_on_failure(unprivileged, module):
    def case(root):
        descriptor = os.open(root, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            module._fsync_dir(descriptor)
            before = len(os.listdir("/proc/self/fd"))

            def failed(sync_fd):
                assert not fcntl.fcntl(sync_fd, fcntl.F_GETFL) & os.O_PATH
                assert os.fstat(sync_fd).st_ino == os.fstat(descriptor).st_ino
                raise OSError(errno.EIO, "injected durability failure")

            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(module.os, "fsync", failed)
                with pytest.raises(OSError) as rejected:
                    module._fsync_dir(descriptor)
                assert rejected.value.errno == errno.EIO
            assert len(os.listdir("/proc/self/fd")) == before
        finally:
            os.close(descriptor)

    unprivileged(case)


@pytest.mark.parametrize("module", [ops, log], ids=["recovery", "revocations"])
def test_directory_creation_race_falls_back_to_open_and_existing_paths_never_mkdir(
    unprivileged, module
):
    def case(root):
        opener = ops.directory if module is ops else log._directory
        original = os.mkdir
        created = []

        def raced(name, *args, **kwargs):
            original(name, *args, **kwargs)
            created.append(name)
            raise FileExistsError(errno.EEXIST, "concurrent creator")

        target = root / "new" / "nested"
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(module.os, "mkdir", raced)
            with opener(target, create=True) as descriptor:
                os.fsync(descriptor)
            assert created == ["new", "nested"]
            created.clear()
            with opener(target, create=True):
                pass
            assert created == []

    unprivileged(case)
