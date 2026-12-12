# ruff: noqa: F811 -- reuse the manifest-sealed public document fixture.
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from test_public_content_source import sealed  # noqa: F401

from research_workbench import feedback_store
from research_workbench.feedback_batches import BatchSourceError
from research_workbench.feedback_cycle import FeedbackSchedule, collect_due, main
from research_workbench.feedback_store import FeedbackError, FeedbackStore
from research_workbench.public_content_source import SourceResolutionError

START = datetime(2026, 12, 7, 3, tzinfo=timezone(timedelta(hours=8)))


@pytest.mark.parametrize("days", [7, 14])
def test_aware_fixed_boundary_and_missed_period(days):
    schedule = FeedbackSchedule("quality", START, days)
    assert schedule.cutoff(START - timedelta(microseconds=1)) is None
    assert schedule.cutoff(START) == START
    assert schedule.cutoff(START + timedelta(days=days - 1)) == START
    assert schedule.cutoff(START + timedelta(days=days * 3, hours=1)) == START + timedelta(
        days=days * 3
    )
    with pytest.raises(ValueError):
        schedule.cutoff(datetime(2026, 12, 8))


@pytest.mark.parametrize("days", [True, 0, 5, 7.0, 30])
def test_reject_invalid_intervals(days):
    with pytest.raises(ValueError):
        FeedbackSchedule("quality", START, days)


@pytest.fixture
def cycle_world(tmp_path, sealed, monkeypatch):
    resolver, target, file, static = sealed
    store = FeedbackStore(tmp_path)
    clock = [START - timedelta(hours=1)]
    monkeypatch.setattr(
        feedback_store,
        "timestamp",
        lambda: clock[0].astimezone(timezone.utc).isoformat(timespec="microseconds"),
    )

    def add(key, *, accepted=True):
        fid = store.create("owner", str(key), target, "😀", "helpful", None, "", resolver)["id"]
        if accepted:
            store.assess(
                "reviewer",
                fid,
                1,
                "accepted",
                "verified example",
                "",
                0,
                "quality_example",
                resolver,
            )
        return fid

    return store, resolver, FeedbackSchedule("quality", START), clock, add, file


def test_not_due_and_empty_do_not_create_batches(cycle_world):
    store, resolver, schedule, _, _, _ = cycle_world
    assert (
        collect_due(store, resolver, schedule, now=START - timedelta(seconds=1))["status"]
        == "not_due"
    )
    assert collect_due(store, resolver, schedule, now=START)["status"] == "drained"
    assert store.list_batches()["total"] == 0


def test_cutoff_uses_review_time_and_pending_feedback_stays_private(cycle_world):
    store, resolver, schedule, clock, add, _ = cycle_world
    early = add("early")
    pending = add("pending", accepted=False)
    clock[0] = START
    at_boundary = add("boundary")
    receipt = collect_due(store, resolver, schedule, now=START + timedelta(days=1))
    assert len(receipt["batchIds"]) == 1
    batch = store.read_batch(receipt["batchIds"][0], resolver)
    assert [item["id"] for group in batch["groups"] for item in group["items"]] == [early]
    assert store.detail(pending, reviewer=True)["assessment"] == "pending"
    next_receipt = collect_due(store, resolver, schedule, now=START + timedelta(days=21))
    assert len(next_receipt["batchIds"]) == 1
    assert (
        store.read_batch(next_receipt["batchIds"][0], resolver)["groups"][0]["items"][0]["id"]
        == at_boundary
    )


def test_bounded_ticks_restart_and_manual_freeze_do_not_duplicate(cycle_world):
    store, resolver, schedule, _, add, _ = cycle_world
    for number in range(52):
        add(number)
    first = collect_due(store, resolver, schedule, now=START, max_batches=1)
    assert first["status"] == "more_possible"
    assert store.read_batch(first["batchIds"][0], resolver)["originalCount"] == 50
    # Simulate a restarted worker and a manual operator taking remaining work.
    restarted = FeedbackStore(store.path.parent.parent)
    restarted.freeze_batch("manual", resolver)
    second = collect_due(restarted, resolver, schedule, now=START)
    assert second["status"] == "drained" and second["batchIds"] == []
    assert restarted.list_batches()["total"] == 2
    assert restarted.read_batch("manual", resolver)["originalCount"] == 2


def test_concurrent_workers_freeze_each_decision_once(cycle_world):
    store, resolver, schedule, _, add, _ = cycle_world
    add("one")
    with ThreadPoolExecutor(2) as pool:
        receipts = list(
            pool.map(lambda _: collect_due(store, resolver, schedule, now=START), range(2))
        )
    assert all(r["status"] == "drained" for r in receipts)
    assert store.list_batches()["total"] == 1
    with store.transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM feedback_batch_members").fetchone()[0] == 1


def test_bad_source_blocks_without_consuming_material(cycle_world):
    store, resolver, schedule, _, add, _ = cycle_world
    fid = add("one")

    class Unavailable:
        def resolve(self, *args, **kwargs):
            raise SourceResolutionError("source_unavailable")

    with pytest.raises(BatchSourceError):
        collect_due(store, Unavailable(), schedule, now=START)
    assert store.list_batches()["total"] == 0
    receipt = collect_due(store, resolver, schedule, now=START)
    assert store.read_batch(receipt["batchIds"][0], resolver)["groups"][0]["items"][0]["id"] == fid


def test_withdrawal_during_freeze_rechecks_material(cycle_world):
    store, resolver, schedule, _, add, _ = cycle_world
    fid = add("one")

    class Withdraw:
        def resolve(self, *args, **kwargs):
            result = resolver.resolve(*args, **kwargs)
            store.change("owner", fid, 1, "withdraw")
            return result

    with pytest.raises(FeedbackError, match="feedback_conflict"):
        collect_due(store, Withdraw(), schedule, now=START)
    assert store.list_batches()["total"] == 0


def test_cli_refuses_uninitialized_database(tmp_path):
    import json

    config = tmp_path / "cycle.json"
    config.write_text(
        json.dumps(
            dict(
                data_dir=str(tmp_path / "data"),
                web_dir=str(tmp_path / "web"),
                schedule="quality",
                first_due=START.isoformat(),
                interval_days=7,
            )
        )
    )
    with pytest.raises(ValueError, match="initialized"):
        main(["--config", str(config)])
    assert not (tmp_path / "data").exists()


def test_cli_collects_real_sealed_material_and_retries_without_duplicate(
    cycle_world, sealed, tmp_path, capsys
):
    import json

    from test_static_cache_and_live_reports import web_build

    store, _, _, clock, add, _ = cycle_world
    _, _, file, static = sealed
    now = datetime.now(timezone.utc)
    clock[0] = now - timedelta(hours=2)
    add("cli")
    web = tmp_path / "web"
    web_build(web, {file.relative_to(static.directory).as_posix(): file.read_bytes()})
    config = tmp_path / "cycle.json"
    config.write_text(
        json.dumps(
            dict(
                data_dir=str(store.path.parent.parent),
                web_dir=str(web),
                schedule="quality",
                first_due=(now - timedelta(hours=1)).isoformat(),
                interval_days=14,
            )
        )
    )
    assert main(["--config", str(config)]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "drained" and len(first["batchIds"]) == 1
    assert main(["--config", str(config)]) == 0
    assert json.loads(capsys.readouterr().out)["batchIds"] == []
    assert store.list_batches()["total"] == 1
