"""Guidance handoff must preserve the actual release layout and provenance."""

import hashlib
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

script = Path(__file__).resolve().parents[2] / "scripts/prepare_feedback_guidance.py"
spec = importlib.util.spec_from_file_location("feedback_guidance_delivery", script)
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


@pytest.fixture
def release(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "core.bare=false", "-C", str(checkout), *args],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()

    git("init")
    git("config", "core.bare", "false")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    helper = checkout / "deploy/daily-report/assemble_current_guidance.py"
    helper.parent.mkdir(parents=True)
    helper.write_text("# upstream adapter fixture\n")
    git("add", ".")
    git("commit", "-m", "fixture")
    head = git("rev-parse", "HEAD")
    release = tmp_path / "release"
    source = release / "generator/src"
    source.mkdir(parents=True)
    (source / "main.py").write_text("# released source\n")
    entry = release / "entrypoint.py"
    entry.write_text("# released entry\n")
    files = {
        str(p.relative_to(release)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in (entry, source / "main.py")
    }
    (release / "release-receipt.json").write_text(
        json.dumps({"base_commit": head, "files_sha256": files})
    )
    content = (
        json.dumps({"taskId": "daily-summary:bound-pair", "guidance": "Cite verified sources."})
        + "\n"
    )
    digest = hashlib.sha256(content.encode()).hexdigest()
    ref = {"artifact_id": digest, "path": "guidance/" + digest + ".json", "sha256": digest}
    packet = {
        "format": "website-approved-guidance-v1",
        "status": "approved_not_published",
        "candidate": {"baseline_version": head, "change_artifact": ref},
        "artifact": {**ref, "content": content},
    }
    seed = {"entrypoint": str(entry), "generator_src": str(source), "placement_guidance": {}}
    return checkout, release, packet, seed


def select_task(packet, task_id):
    guidance = dict(json.loads(packet["artifact"]["content"]), taskId=task_id)
    content = json.dumps(guidance) + "\n"
    digest = hashlib.sha256(content.encode()).hexdigest()
    ref = {"artifact_id": digest, "path": "guidance/" + digest + ".json", "sha256": digest}
    return dict(
        packet,
        candidate=dict(packet["candidate"], change_artifact=ref),
        artifact=dict(ref, content=content),
    )


def test_preserves_released_paths_and_guidance(release):
    checkout, _, packet, seed = release
    result = adapter.prepare(packet, checkout, seed)
    assert result["summary_context"] == "Cite verified sources."
    assert result["entrypoint"] == seed["entrypoint"]
    assert result["generator_src"] == seed["generator_src"]
    assert "summary_context" not in seed


@pytest.mark.parametrize("task", ["daily-summary:bound", "daily-summary:bound:reselect"])
def test_individual_summary_approval_cannot_expand_to_both_tasks(release, task):
    checkout, _, packet, seed = release
    with pytest.raises(ValueError, match="approval for both tasks"):
        adapter.prepare(select_task(packet, task), checkout, seed)


def test_summary_pair_cannot_add_guidance_to_a_reused_overview(release):
    checkout, _, packet, seed = release
    with pytest.raises(ValueError, match="overview checkpoint"):
        adapter.prepare(packet, checkout, dict(seed, overview_checkpoint={}))


def test_ordinary_guidance_keeps_its_exact_task_and_existing_summary(release):
    checkout, _, packet, seed = release
    task = "reader:section-a"
    result = adapter.prepare(
        select_task(packet, task),
        checkout,
        dict(seed, summary_context="Previously approved summary guidance"),
    )
    assert result["request_guidance"] == {task: "Cite verified sources."}
    assert result["summary_context"] == "Previously approved summary guidance"


@pytest.mark.parametrize("failure", ["checksum", "baseline", "layout", "dirty", "duplicate"])
def test_rejects_incompatible_release(release, failure):
    checkout, folder, packet, seed = release
    if failure == "checksum":
        Path(seed["entrypoint"]).write_text("changed")
    elif failure == "baseline":
        path = folder / "release-receipt.json"
        value = json.loads(path.read_text())
        value["base_commit"] = "f" * 40
        path.write_text(json.dumps(value))
    elif failure == "layout":
        seed["generator_src"] = str(checkout)
    elif failure == "dirty":
        (checkout / "unreviewed").write_text("change")
    else:
        seed["summary_context"] = "existing approved text"
    with pytest.raises(ValueError):
        adapter.prepare(packet, checkout, seed)
