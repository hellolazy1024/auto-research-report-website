# ruff: noqa: F811 -- reuse the real workbench and sealed-report pytest fixtures.
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from functools import partial
from threading import Event

import pytest
import test_notes_memory_and_rbac_api as harness
import test_phase2b_fault_matrix_e2e as workbench
from test_phase2b_fault_matrix_e2e import templates, worlds  # noqa: F401
from test_public_content_source import sealed  # noqa: F401
from test_static_cache_and_live_reports import web_build

from research_workbench.feedback_store import FeedbackError, FeedbackStore

BASE = "/api/feedback/v1"


@pytest.mark.parametrize("multiline", [False, True])
def test_session_scope_and_feedback_lifecycle(worlds, sealed, tmp_path, monkeypatch, multiline):
    _, target, file, static = sealed
    web = tmp_path / "published"
    web_build(web, {file.relative_to(static.directory).as_posix(): file.read_bytes()})
    monkeypatch.setattr(
        workbench,
        "WorkbenchConfig",
        partial(
            workbench.WorkbenchConfig, web_dir=web, feedback_reviewer_ids=frozenset({harness.OWNER})
        ),
    )
    api = worlds()
    store = FeedbackStore(api.path.parent)
    route = BASE + "/items"
    body = {
        "target": target,
        "highlightText": "😀",
        "rating": "problem",
        "reason": "other",
        "note": "原始说明",
    }
    if multiline:
        body["target"] = {
            **target,
            "anchor": "pub-sel:v2?ptr=%2Fintro%2F0&s=3&to=%2Fsections%2F0%2Fblocks%2F0%2Fparts&e=2",
        }
        body["highlightText"] = "保留换行\n普通"
    headers = {"Idempotency-Key": "client-request"}

    def submit(**changes):
        return api.request("POST", route, json=body | changes, headers=headers)

    assert api.client.get(route).status_code == 401
    guest = api.client.post(route, json=body, headers={"Origin": harness.ORIGIN, **headers})
    assert guest.status_code == 401
    assert store.browse(owner=harness.OWNER)["total"] == 0
    api.role("viewer", harness.OTHER)
    api.login(harness.OTHER)
    assert (
        api.request("POST", route, owner=harness.OTHER, json=body, headers=headers).status_code
        == 403
    )
    assert (
        submit(target={"dailyReportId": "private:report", "anchor": target["anchor"]}).status_code
        == 422
    )
    assert submit(highlightText="伪造").status_code == 422
    assert submit(note=" ").status_code == 422
    assert (
        api.client.post(route, json=body, headers=api.headers(csrf=False) | headers).status_code
        == 403
    )
    assert (
        api.client.post(
            route, json=body, headers=api.headers(origin="https://another.example") | headers
        ).status_code
        == 403
    )
    created = submit()
    assert created.status_code == 201, created.text
    fid = created.json()["id"]
    detail = route + "/" + fid
    receipt = BASE + "/receipt"
    assert api.request("GET", receipt, headers=headers).json() == created.json()
    assert api.request("GET", receipt, owner=harness.OTHER, headers=headers).status_code == 404
    assert api.client.get(receipt, headers=headers).status_code == 401
    assert submit().json() == created.json()
    assert submit(note="其他内容").status_code == 409
    assert api.request("GET", detail, owner=harness.OTHER).status_code == 404
    empty = {"items": [], "total": 0, "countsByState": {"active": 0, "withdrawn": 0}}
    assert (
        api.request("GET", route + "?owner=" + harness.OWNER, owner=harness.OTHER).json() == empty
    )
    assert api.request("GET", route + "?state=unknown").status_code == 422
    assert api.request("GET", route + "?state=withdrawn").json() == empty
    off_page = api.request("GET", route + "?limit=1&offset=1").json()
    assert off_page == {**empty, "total": 1, "countsByState": {"active": 1, "withdrawn": 0}}
    assert api.request("GET", BASE + "/review/items", owner=harness.ADMIN).status_code == 403
    assert api.request("GET", BASE + "/review/stats").json()["total"] == 1
    assert api.request("GET", BASE + "/review/stats?through=2000-01-01").json()["total"] == 0
    queue = api.request("GET", BASE + "/review/items?reason=other").json()
    assert queue["total"] == 1
    assert queue["groups"]["reason"] == [{"value": "other", "count": 1}]
    summary = {"id", "revision", "updated", "state", "source", "rating", "reason", "assessment"}
    assert set(queue["items"][0]) == summary
    assert set(api.request("GET", route).json()["items"][0]) == summary
    fields = (summary - {"source"}) | {
        "created",
        "note",
        "snapshot",
        "result",
        "historicalCorrection",
        "generationChange",
    }
    own = api.request("GET", detail).json()
    assert set(own) == fields
    assert own["snapshot"]["highlightText"] == body["highlightText"]
    assert set(own["snapshot"]) == ({"endBlockPointer"} if multiline else set()) | {
        "target",
        "highlightText",
        "projectionVersion",
        "blockPointer",
        "start",
        "end",
        "artifactSha256",
    }
    assert set(own["snapshot"]["target"]) == {"dailyReportId", "anchor"}
    assert set(api.request("GET", BASE + f"/review/items/{fid}").json()) == fields | {
        "owner",
        "internalNote",
        "decisionVersion",
        "category",
    }
    assessment = {
        "expectedRevision": 1,
        "status": "accepted",
        "result": "已核实",
        "internalNote": "内部说明",
    }
    assert (
        api.request("POST", BASE + f"/review/items/{fid}/decisions", json=assessment).status_code
        == 200
    )
    mine = api.request("GET", detail)
    assert (
        api.request("POST", BASE + f"/review/items/{fid}/decisions", json=assessment).status_code
        == 409
    )
    assert mine.json()["result"] == "已核实" and "内部说明" not in mine.text
    assert api.request("GET", BASE + f"/review/items/{fid}").json()["internalNote"] == "内部说明"
    change = {"expectedRevision": 1, "rating": "helpful"}
    assert api.request("PATCH", detail, json=change).json()["revision"] == 2
    assert api.request("PATCH", detail, json=change).status_code == 409
    assert api.request("GET", detail).json()["assessment"] == "pending"
    (web / file.relative_to(static.directory)).unlink()
    assert api.request("PATCH", detail, json=change | {"expectedRevision": 2}).status_code in (
        404,
        422,
    )
    assert (
        api.request("POST", detail + "/withdraw", json={"expectedRevision": 2}).status_code == 200
    )
    assert api.request("GET", BASE + "/review/stats").json()["total"] == 0
    withdrawn = api.request("GET", route + "?state=withdrawn").json()
    assert withdrawn["countsByState"] == {"active": 0, "withdrawn": 1}
    assert withdrawn["total"] == 1 and withdrawn["items"][0]["id"] == fid
    assert api.request("GET", route + "?state=active").json() == empty
    assert not store.is_current(fid, 2)
    assert api.request("GET", detail).json()["state"] == "withdrawn"
    assert api.request("DELETE", detail + "?expectedRevision=3").status_code == 204
    assert api.request("GET", route).json() == empty
    assert submit().status_code == 410
    assert api.request("GET", receipt, headers=headers).status_code == 410
    assert api.request("GET", detail).status_code == 404
    with store.transaction() as db:
        for table in ["feedback", "versions", "decisions"]:
            assert db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] == 0


def test_duplicate_and_concurrent_edits_survive_restart(tmp_path, sealed):
    resolver, target, _, _ = sealed
    store = FeedbackStore(tmp_path)

    def create(_):
        return store.create("owner", "stable-key", target, "😀", "helpful", None, "", resolver)

    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(create, range(4)))
    assert all(value == replies[0] for value in replies)
    fid = replies[0]["id"]
    store = FeedbackStore(tmp_path)

    def edit(note):
        try:
            return store.change(
                "owner", fid, 1, "edit", rating="helpful", note=note, resolver=resolver
            )["revision"]
        except FeedbackError as exc:
            assert exc.status == 409
            return None

    with ThreadPoolExecutor(2) as pool:
        assert set(pool.map(edit, ["first", "second"])) == {2, None}
    assert store.browse(owner="owner")["total"] == 1


def test_missing_initialized_database_requires_recovery(tmp_path):
    path = FeedbackStore(tmp_path).path
    path.rename(path.with_suffix(".backup"))
    try:
        FeedbackStore(tmp_path)
    except FileNotFoundError:
        assert not path.exists()
    else:
        raise AssertionError("missing feedback database was silently recreated")


@pytest.mark.parametrize("before_create", [False, True])
def test_restore_replays_deletion_and_blocks_old_request(tmp_path, sealed, before_create):
    resolver, target, _, _ = sealed
    live = tmp_path / "live"
    live.mkdir()
    store = FeedbackStore(live)

    def submit(key):
        return store.create(
            "owner", key, target, "😀", "helpful", None, "private-" + key, resolver
        )["id"]

    keep = submit("keep")
    backup = tmp_path / "backup"
    if before_create:
        shutil.copytree(live, backup)
    fid = submit("deleted")
    store.assess("reviewer", fid, 1, "accepted", "review-result", "sensitive-review", 0)
    if not before_create:
        shutil.copytree(live, backup)
    store.change("owner", fid, 1, "withdraw")
    store.change("owner", fid, 2, "delete")
    # Restore the entire data directory, including its old initialization marker.
    shutil.copytree(backup, live, dirs_exist_ok=True)
    with pytest.raises(ValueError, match="offline revocation replay"):
        store.is_current(fid, 1)
    store = FeedbackStore(live)
    assert store.is_current(keep, 1) and not store.is_current(fid, 1)
    assert store.browse(owner="owner")["total"] == 1
    assert store.browse(reviewer=True, stats=True)["total"] == 1
    with pytest.raises(FeedbackError) as hidden:
        store.detail(fid, owner="owner")
    assert hidden.value.status == 404
    with pytest.raises(FeedbackError) as replay:
        submit("deleted")
    assert replay.value.status == 410
    for secret in [b"private-deleted", b"sensitive-review", b"review-result"]:
        assert secret not in store.path.read_bytes()
        assert secret not in store.journal.read_bytes()


def test_restore_withdrawal_keeps_history_and_rejects_unusable_journals(tmp_path, sealed):
    resolver, target, _, _ = sealed
    store = FeedbackStore(tmp_path)
    fid = store.create("owner", "key", target, "😀", "helpful", None, "my note", resolver)["id"]
    backup = tmp_path / "earlier.sqlite3"
    shutil.copy2(store.path, backup)
    old_journal = tmp_path / "earlier-journal"
    shutil.copy2(store.journal, old_journal)
    store.change("owner", fid, 1, "withdraw")
    shutil.copy2(backup, store.path)
    restored = FeedbackStore(tmp_path)
    assert restored.browse(reviewer=True, include_groups=True)["items"] == []
    own = restored.detail(fid, owner="owner")
    assert (own["state"], own["revision"], own["note"]) == ("withdrawn", 2, "my note")
    assert not restored.is_current(fid, 1)
    with pytest.raises(FeedbackError):
        restored.assess("reviewer", fid, 1, "accepted", "result", "", 0)
    shutil.copy2(old_journal, store.journal)
    with pytest.raises(ValueError, match="matching current"):
        FeedbackStore(tmp_path)
    store.journal.unlink()
    with pytest.raises(FileNotFoundError):
        FeedbackStore(tmp_path)


def test_restore_missing_last_edit_stays_closed_until_deletion(tmp_path, sealed):
    resolver, target, _, _ = sealed
    store = FeedbackStore(tmp_path)
    fid = store.create("owner", "key", target, "😀", "helpful", None, "", resolver)["id"]
    old = tmp_path / "old"
    shutil.copy2(store.path, old)
    store.change("owner", fid, 1, "edit", rating="helpful", note="later", resolver=resolver)
    store.change("owner", fid, 2, "withdraw")
    current = tmp_path / "current"
    shutil.copy2(store.path, current)
    shutil.copy2(old, store.path)
    with pytest.raises(ValueError, match="last edit"):
        FeedbackStore(tmp_path)
    shutil.copy2(current, store.path)
    store.change("owner", fid, 3, "delete")
    shutil.copy2(old, store.path)
    assert FeedbackStore(tmp_path).browse(owner="owner")["total"] == 0


def test_migrate_verified_v1_only_once(tmp_path):
    from research_workbench.feedback_store import SCHEMA

    folder = tmp_path / "quality-feedback"
    folder.mkdir(mode=0o700)
    path = folder / "feedback.sqlite3"
    path.touch(mode=0o600)
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA + "PRAGMA user_version=1;")
        db.execute("INSERT INTO creation_receipts VALUES ('owner','old',NULL,'deleted')")
        db.commit()
    (tmp_path / ".quality-feedback-initialized").touch(mode=0o600)
    with pytest.raises(ValueError, match="verified offline"):
        FeedbackStore(tmp_path)
    old = tmp_path / "v1-backup"
    shutil.copy2(path, old)
    store = FeedbackStore(tmp_path, adopt_live_v1=True)
    with store.transaction() as db:
        assert (
            db.execute("SELECT action FROM barrier.events WHERE id='deleted'").fetchone()[0]
            == "delete"
        )
    shutil.copy2(old, path)
    with pytest.raises(FileExistsError):
        FeedbackStore(tmp_path, adopt_live_v1=True)


@pytest.mark.parametrize("operation", ["create", "withdraw"])
@pytest.mark.parametrize("reviewer", [False, True], ids=["owner", "reviewer"])
def test_list_snapshot_during_write(tmp_path, sealed, monkeypatch, operation, reviewer):
    resolver, target, _, _ = sealed
    store = FeedbackStore(tmp_path)

    def create(key):
        return store.create("owner", key, target, "😀", "helpful", None, "", resolver)["id"]

    fid = create("initial")
    create("another")
    writer_staged, inside_snapshot = Event(), Event()
    reader = FeedbackStore(tmp_path)
    transaction = reader.transaction

    write_transaction = store.transaction

    @contextmanager
    def observed_writer(*, write=False):
        with write_transaction(write=write) as db:
            yield db
            if write:
                writer_staged.set()

    @contextmanager
    def observed():
        with transaction() as db:

            def trace(sql):
                if "SELECT f.id,f.revision" in sql and not inside_snapshot.is_set():
                    inside_snapshot.set()
                    writer_staged.wait(5)

            db.set_trace_callback(trace)
            yield db

    monkeypatch.setattr(reader, "transaction", observed)
    monkeypatch.setattr(store, "transaction", observed_writer)

    def write():
        assert inside_snapshot.wait(5)
        if operation == "create":
            create("new")
        else:
            store.change("owner", fid, 1, "withdraw")

    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(write)
        scope = {"reviewer": True, "include_groups": True} if reviewer else {"owner": "owner"}
        page = reader.browse(**scope, filters={"rating": "helpful"})
        assert writer_staged.is_set()
        future.result(timeout=10)
    assert page["total"] == len(page["items"]) == 2
    assert {r["state"] for r in page["items"]} == {"active"}
    assert {r["rating"] for r in page["items"]} == {"helpful"}
    current = store.browse(**scope, limit=1, offset=1)
    if reviewer:
        assert all(
            sum(group["count"] for group in groups) == 2 for groups in page["groups"].values()
        )
        assert current["total"] == (3 if operation == "create" else 1)
        assert len(current["items"]) == (1 if operation == "create" else 0)
        assert current["groups"]["rating"] == [{"value": "helpful", "count": current["total"]}]
    else:
        assert page["countsByState"] == {"active": 2, "withdrawn": 0}
        assert current["countsByState"] == (
            {"active": 3, "withdrawn": 0}
            if operation == "create"
            else {"active": 1, "withdrawn": 1}
        )
        assert current["total"] == sum(current["countsByState"].values())
        assert len(current["items"]) == 1


def test_delete_failure_rolls_back_both_databases(tmp_path, sealed):
    resolver, target, _, _ = sealed
    store = FeedbackStore(tmp_path)
    fid = store.create("owner", "key", target, "😀", "helpful", None, "keep", resolver)["id"]
    with store.transaction(write=True) as db:
        db.execute("""CREATE TRIGGER fail_delete BEFORE DELETE ON feedback
                      BEGIN SELECT RAISE(ABORT,'injected failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        store.change("owner", fid, 1, "delete")
    reopened = FeedbackStore(tmp_path)
    assert reopened.detail(fid, owner="owner")["note"] == "keep"
    with reopened.transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM barrier.events").fetchone()[0] == 1


def test_journal_of_another_deployment_cannot_authorize_restore(tmp_path):
    live = tmp_path / "data"
    live.mkdir()
    journal_dir = tmp_path / "current"
    store = FeedbackStore(live, journal_dir)
    other = tmp_path / "other"
    other.mkdir()
    unrelated = FeedbackStore(other, tmp_path / "unrelated-journal")
    shutil.copy2(unrelated.journal, store.journal)
    with pytest.raises(ValueError, match="matching current"):
        FeedbackStore(live, journal_dir)


def test_review_batch_http_permissions_grouping_and_invalidation(
    worlds, sealed, tmp_path, monkeypatch
):
    _, target, file, static = sealed
    web = tmp_path / "published"
    artifact = file.relative_to(static.directory)
    web_build(web, {artifact.as_posix(): file.read_bytes()})
    monkeypatch.setattr(
        workbench,
        "WorkbenchConfig",
        partial(
            workbench.WorkbenchConfig, web_dir=web, feedback_reviewer_ids=frozenset({harness.OWNER})
        ),
    )
    api = worlds()
    batches = BASE + "/review/batches"
    batch = batches + "/c5675efc-a042-4b56-94b4-166a484b5879"
    another = batches + "/ff71c7e4-754e-4274-8857-d6b19e0171b2"
    assert api.client.get(batches).status_code == 401
    assert api.request("PUT", batch, owner=harness.ADMIN).status_code == 403
    assert api.request("PUT", batch).status_code == 409
    ids = []
    for n in range(3):
        response = api.request(
            "POST",
            BASE + "/items",
            headers={"Idempotency-Key": str(n)},
            json={
                "target": target,
                "highlightText": "😀",
                "rating": "problem",
                "reason": "factual_error",
                "note": "reader note",
            },
        )
        assert response.status_code == 201
        fid = response.json()["id"]
        ids.append(fid)
        decision = {
            "expectedRevision": 1,
            "status": "accepted",
            "result": "checked",
            "internalNote": "reviewer note",
        }
        if n < 2:
            decision["category"] = "content_error"
        assert (
            api.request(
                "POST", BASE + "/review/items/" + fid + "/decisions", json=decision
            ).status_code
            == 200
        )
        assert "category" not in api.request("GET", BASE + "/items/" + fid).json()
    assert api.request("PUT", batch).status_code == 200
    assert api.request("PUT", batch).status_code == 200
    assert api.request("PUT", another).status_code == 409
    assert api.request("GET", batches).json()["total"] == 1
    assert api.request("GET", batch, owner=harness.OTHER).status_code == 403
    report = api.request("GET", batch)
    data = report.json()
    assert data["originalCount"] == data["validCount"] == 2
    assert len(data["groups"]) == 1
    assert {r["id"] for r in data["groups"][0]["items"]} == set(ids[:2])
    assert "reader note" not in report.text and "reviewer note" not in report.text
    (web / artifact).unlink()
    assert api.request("GET", batch).json()["validCount"] == 0
    (web / artifact).write_bytes(file.read_bytes())
    assert api.request("GET", batch).json()["validCount"] == 2
    assert (
        api.request(
            "PATCH", BASE + "/items/" + ids[0], json={"expectedRevision": 1, "rating": "helpful"}
        ).status_code
        == 200
    )
    assert api.request("GET", batch).json()["validCount"] == 1
    assert (
        api.request(
            "POST", BASE + "/items/" + ids[1] + "/withdraw", json={"expectedRevision": 1}
        ).status_code
        == 200
    )
    assert api.request("GET", batch).json()["groups"] == []
    assert (
        api.request("DELETE", BASE + "/items/" + ids[1] + "?expectedRevision=2").status_code == 204
    )
    assert api.request("GET", batch).json()["originalCount"] == 2


def test_restoring_a_batch_cannot_undo_rerouting(tmp_path, sealed):
    resolver, target, _, _ = sealed
    store = FeedbackStore(tmp_path)
    fid = store.create("owner", "key", target, "😀", "helpful", None, "", resolver)["id"]
    store.assess("reviewer", fid, 1, "accepted", "result", "", 0, "quality_example", resolver)
    decision = store.detail(fid, reviewer=True)["decisionVersion"]
    store.freeze_batch("batch", resolver)
    backup = tmp_path / "before-rerouting.db"
    shutil.copyfile(store.path, backup)
    store.assess("reviewer", fid, 1, "accepted", "layout issue", "", decision)
    assert store.read_batch("batch", resolver)["validCount"] == 0
    shutil.copyfile(backup, store.path)
    restored = FeedbackStore(tmp_path)
    assert restored.read_batch("batch", resolver)["groups"] == []
    assert restored.detail(fid, reviewer=True)["category"] == "website"


def test_concurrent_freezes_and_v2_upgrade_preserve_existing_feedback(tmp_path, sealed):
    resolver, target, _, _ = sealed
    store = FeedbackStore(tmp_path)
    fid = store.create("owner", "key", target, "😀", "helpful", None, "", resolver)["id"]
    # Reconstruct a pre-batch v2 database, including its real recovery cursor and receipt.
    with store.transaction(write=True) as db:
        for table in [
            "feedback_improvements",
            "feedback_batch_members",
            "feedback_batches",
            "feedback_routes",
        ]:
            db.execute("DROP TABLE " + table)
        db.execute("PRAGMA user_version=2")
    store = FeedbackStore(tmp_path)
    assert store.detail(fid, reviewer=True)["category"] == "website"
    assert store.receipt("owner", "key")["id"] == fid
    with pytest.raises(FeedbackError):
        store.assess("reviewer", fid, 1, "accepted", "ok", "", 0, "content_error", resolver)
    store.assess("reviewer", fid, 1, "accepted", "ok", "", 0, "quality_example", resolver)
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: store.freeze_batch("batch", resolver), range(2)))
    assert responses == [{"id": "batch"}] * 2
    assert store.list_batches()["total"] == 1
    assert store.read_batch("batch", resolver)["validCount"] == 1


def test_withdrawal_during_material_verification_prevents_freeze(tmp_path, sealed):
    resolver, target, _, _ = sealed
    store = FeedbackStore(tmp_path)
    fid = store.create("owner", "key", target, "😀", "helpful", None, "", resolver)["id"]
    store.assess("reviewer", fid, 1, "accepted", "example", "", 0, "quality_example", resolver)

    class WithdrawDuringVerification:
        def resolve(self, *args, **kwargs):
            result = resolver.resolve(*args, **kwargs)
            store.change("owner", fid, 1, "withdraw")
            return result

    with pytest.raises(FeedbackError, match="feedback_conflict"):
        store.freeze_batch("batch", WithdrawDuringVerification())
    assert store.list_batches()["total"] == 0
