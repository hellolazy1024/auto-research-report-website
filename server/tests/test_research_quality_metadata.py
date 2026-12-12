"""Real publication/card projections: quality is independent of delivery and retention."""

import io
import json

import pytest
from test_research_skill_and_outbox import ADMIN, OTHER, OWNER, QUERY, World, report_data

from research_workbench.agent_skills.research_skill import ResearchSkillError
from research_workbench.archive_contract import MAX_QUALITY_BYTES, ONLINE_REPORT_SECONDS
from research_workbench.research.errors import ResearchError
from research_workbench.research.files import content_metadata


def quality_data(status="limited", **overrides):
    return {
        "version": 1,
        "status": status,
        "bodyProduced": status in {"sufficient", "limited"},
        "evidence": {
            "papersRetrieved": 2,
            "papersRead": 1,
            "directSources": 1,
            "relatedSources": 1,
        },
        "missingRequirements": []
        if status == "sufficient"
        else ["question:q2", "minimal_validation"],
        "reasonCodes": [] if status == "sufficient" else ["question_unanswered"],
        "nextActions": []
        if status == "sufficient"
        else [{"action": "adjust_terms", "label": "调整检索词后重新研究"}],
        "questionCoverage": [{"text": "private question coverage excerpt"}],
        **overrides,
    }


@pytest.mark.parametrize("attempts", [24, 32, 64])
@pytest.mark.parametrize("reason", ["page_limit", "filtered_candidates", "irrelevant_candidates"])
def test_p2_receipts_survive_publication_quality_and_tree(env, attempts, reason):
    from research_workbench.retrieval.tree_builder import build_report_tree

    report = report_data(
        quality=quality_data("limited", reasonCodes=["local_claims_need_review"]),
        synthesisStatus="needs_review",
        researchProcess={"model_attempts": 12, "maxModelAttempts": attempts},
        candidateCoverage=[{"status": "limited", "reason": reason, "pageFetched": 2}],
        coverageWarnings=["bounded candidate sampling"],
        needsReview=[{"path": "sections[0]", "reasonCode": "unsupported_claim"}],
        sections=[{"title": "完整正文", "needsReview": True, "body": "保留有依据的研究结论。"}],
        review={"status": "needs_review", "issues": [{"reason": "局部数值需人工复核"}]},
    )
    bundle = env.publish(report=report)
    job = env.research.get_job(OWNER, env.study["id"], bundle.job["id"])
    assert job["qualityStatus"] == "limited" and job["bodyProduced"] is True
    assert job["reasonCodes"] == ["local_claims_need_review"]
    assert job["quality"]["issues"] == ["局部数值需人工复核"]
    stream, _ = env.research.open_artifact(
        OWNER, bundle.job["id"], "json", study_id=env.study["id"]
    )
    with stream:
        restored = json.load(stream)
    assert restored == report
    tree = build_report_tree(restored, report_id=bundle.job["id"])
    document = tree.at_level(1)[0]
    assert document.metadata["candidateCoverage"][0]["reason"] == reason
    assert document.metadata["needsReview"] is True
    assert any("保留有依据" in node.body for node in tree.nodes)
    assert any(node.metadata.get("needsReview") is True for node in tree.nodes)


def test_local_claim_review_reason_survives_first_eight_code_limit():
    result = metadata(
        quality_data(reasonCodes=[f"warning_{i}" for i in range(10)] + ["local_claims_need_review"])
    )
    assert len(result["reasonCodes"]) == 8
    assert result["reasonCodes"][0] == "local_claims_need_review"


@pytest.fixture
def env(tmp_path):
    world = World(tmp_path / "quality-world", version=4)
    try:
        yield world
    finally:
        world.kb.pool.close_all()


def metadata(quality):
    return content_metadata(
        io.BytesIO(json.dumps(report_data(quality=quality, synthesisStatus="generated")).encode())
    )["quality"]


CONTRADICTORY_SUFFICIENT = [
    {
        "bodyProduced": False,
        "evidence": dict(papersRetrieved=0, papersRead=0, directSources=0, relatedSources=0),
        "missingRequirements": ["research_questions"],
        "reasonCodes": ["question_unanswered"],
    },
    {"bodyProduced": False},
    {"bodyProduced": None},
    {"missingRequirements": ["research_questions"]},
    {"evidence": dict(papersRetrieved=2, papersRead=1, directSources=0, relatedSources=1)},
    {"evidence": dict(papersRetrieved=0, papersRead=0, directSources=0, relatedSources=0)},
    *[
        {"reasonCodes": [code]}
        for code in (
            "no_papers",
            "no_papers_read",
            "papers_not_cited_in_body",
            "paper_reading_unavailable",
            "empty_synthesis",
            "invalid_citations",
            "no_direct_evidence",
            "related_only_pr",
            "question_unanswered",
            "missing_output",
            "review_not_approved",
            "source_limited",
            "budget_exhausted",
            "source_unavailable",
            "model_unavailable",
            "missing_requirements",
            "insufficient_evidence",
            "review_rejected",
            "unavailable",
            "deadline_exceeded",
            "unknown_failure",
        )
    ],
]


def assert_unknown_quality(result):
    assert result["qualityStatus"] == "unknown"
    assert result["bodyProduced"] is None and result["evidence"] == {}
    assert result["missingRequirements"] == result["reasonCodes"] == result["nextActions"] == []


@pytest.mark.parametrize("overrides", CONTRADICTORY_SUFFICIENT)
def test_contradictory_sufficient_report_is_unknown(overrides):
    assert_unknown_quality(metadata(quality_data("sufficient", **overrides)))


def test_sufficient_without_body_flag_is_unknown():
    quality = quality_data("sufficient")
    del quality["bodyProduced"]
    assert_unknown_quality(metadata(quality))


def test_sufficient_allows_direct_pr_evidence_without_papers():
    quality = quality_data(
        "sufficient",
        evidence=dict(papersRetrieved=0, papersRead=0, directSources=1, relatedSources=0),
    )
    result = metadata(quality)
    assert result["qualityStatus"] == "sufficient"
    assert result["bodyProduced"] is True and result["evidence"] == quality["evidence"]


def test_historical_catalog_revalidates_contradictory_sufficient_and_malformed_metadata(env):
    draft = env.draft()
    confirmed = env.bridge.confirm_tool_call(
        OWNER, draft["callId"], confirmation_hash=draft["confirmationHash"]
    )
    bundle = env.publish(
        confirmed["job"],
        report=report_data(quality=quality_data("sufficient", **CONTRADICTORY_SUFFICIENT[0])),
    )
    assert_unknown_quality(env.research.get_job(OWNER, env.study["id"], bundle.job["id"]))
    stored_values = [
        json.dumps({**quality_data("sufficient", **overrides), "qualityStatus": "sufficient"})
        for overrides in CONTRADICTORY_SUFFICIENT
    ]
    missing_body = {**quality_data("sufficient"), "qualityStatus": "sufficient"}
    del missing_body["bodyProduced"]
    for stored in [
        *stored_values,
        json.dumps(missing_body),
        json.dumps({"qualityStatus": "sufficient", "bodyProduced": "true"}),
    ]:
        with env.research._connection(write=True) as db:
            db.execute("UPDATE wb_research_reports SET quality_summary_json=?", (stored,))
        for result in (
            env.research.get_job(OWNER, env.study["id"], bundle.job["id"]),
            env.bridge.get_tool_call(OWNER, draft["callId"]),
            env.research.admin_report(ADMIN, bundle.job["id"]),
        ):
            assert_unknown_quality(result)
    stream, _ = env.research.open_artifact(
        OWNER, bundle.job["id"], "json", study_id=env.study["id"]
    )
    with stream:
        assert stream.read() == bundle.raw["json"]


@pytest.mark.parametrize("status", ["sufficient", "limited", "insufficient", "unavailable"])
def test_quality_survives_real_publication_and_private_card_without_rewriting_bytes(env, status):
    draft = env.draft()
    confirmed = env.bridge.confirm_tool_call(
        OWNER, draft["callId"], confirmation_hash=draft["confirmationHash"]
    )
    title = "研究短标题" + "😀" * 40
    report = report_data(
        title=title,
        query=QUERY,
        quality=quality_data(status),
        researchProcess={"trace": "private model trace"},
        evidenceReadings=[{"excerpts": [{"text": "private evidence excerpt"}]}],
    )
    bundle = env.publish(confirmed["job"], report=report)
    job = env.research.get_job(OWNER, env.study["id"], bundle.job["id"])
    card = env.bridge.get_tool_call(OWNER, draft["callId"])
    admin = env.research.admin_report(ADMIN, bundle.job["id"])
    for item in (job, card, admin):
        assert item["qualityStatus"] == status
        assert item["bodyProduced"] is report["quality"]["bodyProduced"]
        assert item["evidence"] == report["quality"]["evidence"]
        assert item["missingRequirements"] == report["quality"]["missingRequirements"]
        assert item["reasonCodes"] == report["quality"]["reasonCodes"]
        assert item["nextActions"] == report["quality"]["nextActions"]
        assert item["title"] == title[:32] and item["query"] == QUERY
    # This phase is intentionally file delivery; qualityStatus decides the honest UI.
    assert card["progressPhase"] == "ready" and card["reportReady"]
    with env.client() as http:
        response = http.get(f"/api/agent/tool-calls/{draft['callId']}")
        assert response.status_code == 200 and response.json()["qualityStatus"] == status
    for fmt, raw in bundle.raw.items():
        stream, _ = env.research.open_artifact(OWNER, job["id"], fmt, study_id=env.study["id"])
        with stream:
            assert stream.read() == raw
    stored = env.rows("SELECT quality_summary_json,report_version FROM wb_research_reports")[0]
    assert stored["report_version"] == report["version"]
    assert len(stored["quality_summary_json"].encode()) <= MAX_QUALITY_BYTES
    for forbidden in (
        "private question coverage excerpt",
        "private model trace",
        "private evidence excerpt",
        "questionCoverage",
        "researchProcess",
        "evidenceReadings",
    ):
        assert forbidden not in stored["quality_summary_json"]
    assert env.research.usage(OWNER)["charged"] == 1


@pytest.mark.parametrize(
    "quality",
    [
        None,
        [],
        "sufficient",
        {},
        {"status": "sufficient"},
        quality_data("approved"),
        quality_data(version=True),
        quality_data(version=2),
        quality_data(bodyProduced="true"),
        quality_data(evidence={"papersRetrieved": True}),
        quality_data(
            evidence={
                "papersRetrieved": 1,
                "papersRead": -1,
                "directSources": 1,
                "relatedSources": 0,
            }
        ),
        quality_data(reasonCodes="no_papers"),
        quality_data(missingRequirements=[{"text": "excerpt"}]),
        quality_data(reasonCodes=["private prose excerpt"]),
        quality_data(nextActions={}),
    ],
)
def test_malformed_quality_is_unknown_even_with_legacy_approved_generated(quality):
    result = metadata(quality)
    assert result["qualityStatus"] == "unknown"
    assert result["bodyProduced"] is None and result["evidence"] == {}
    assert result["nextActions"] == result["missingRequirements"] == result["reasonCodes"] == []


def test_legacy_report_and_legacy_catalog_are_unknown_without_republication(env):
    bundle = env.publish(report=report_data(synthesisStatus="generated", title=QUERY * 10))
    assert "quality" not in json.loads(bundle.raw["json"])
    job = env.research.get_job(OWNER, env.study["id"], bundle.job["id"])
    assert job["qualityStatus"] == "unknown" and len(job["title"]) == 32
    # Simulate an old catalog row, not an update to the immutable report.
    with env.research._connection(write=True) as db:
        db.execute(
            "UPDATE wb_research_reports SET quality_summary_json=?",
            (
                json.dumps(
                    {
                        "reviewStatus": "approved",
                        "synthesisStatus": "generated",
                        "issues": [],
                        "issuesTruncated": False,
                    }
                ),
            ),
        )
    assert (
        env.research.get_job(OWNER, env.study["id"], bundle.job["id"])["qualityStatus"] == "unknown"
    )
    assert env.research.admin_report(ADMIN, bundle.job["id"])["qualityStatus"] == "unknown"
    stream, _ = env.research.open_artifact(
        OWNER, bundle.job["id"], "json", study_id=env.study["id"]
    )
    with stream:
        assert stream.read() == bundle.raw["json"]


def test_quality_byte_cap_unicode_and_array_boundaries():
    report = report_data(
        title="😀" * 33,
        review={"status": "needs_revision", "issues": ["😀" * 513] * 9},
        quality=quality_data(
            missingRequirements=[f"requirement_{i}" + "x" * 300 for i in range(30)],
            reasonCodes=[f"reason_{i}" + "x" * 300 for i in range(30)],
            nextActions=[{"action": "adjust_terms", "label": "😀" * 200}] * 30,
        ),
    )
    result = content_metadata(io.BytesIO(json.dumps(report).encode()))["quality"]
    assert result["qualityStatus"] == "limited" and result["issuesTruncated"]
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= MAX_QUALITY_BYTES
    assert len(result["title"]) == 32
    assert all(
        len(result[key]) <= 8 and all(len(item) <= 128 for item in result[key])
        for key in ("missingRequirements", "reasonCodes")
    )
    assert len(result["nextActions"]) == 1 and len(result["nextActions"][0]["label"]) == 64
    assert all(len(issue) <= 512 for issue in result["issues"])
    assert len(metadata(quality_data())["missingRequirements"]) == 2


def test_next_actions_allow_only_safe_bounded_suggestions():
    result = metadata(
        quality_data(
            nextActions=[
                {"action": "auto_paid_retry", "label": "自动重跑", "url": "https://evil.test"},
                {"action": [], "label": "bad"},
                {"action": "retry_later", "label": "https://evil.test"},
                {"action": "expand_days", "label": "bad\nlabel"},
                {"action": "adjust_terms", "label": "调整检索词", "trace": "private trace"},
                {"action": "expand_days", "label": "扩大时间范围"},
                {"action": "retry_later", "label": "稍后手动重试"},
                {"action": "adjust_terms", "label": "duplicate"},
            ]
        )
    )
    assert result["nextActions"] == [
        {"action": "adjust_terms", "label": "调整检索词"},
        {"action": "expand_days", "label": "扩大时间范围"},
        {"action": "retry_later", "label": "稍后手动重试"},
    ]
    assert "private trace" not in json.dumps(result)


def test_exact_30day_cutoff_and_owner_isolation_hide_quality_and_preserve_delete_gate(
    env, monkeypatch
):
    draft = env.draft()
    accepted = env.bridge.confirm_tool_call(
        OWNER, draft["callId"], confirmation_hash=draft["confirmationHash"]
    )
    bundle = env.publish(
        accepted["job"], report=report_data(title="private report title", quality=quality_data())
    )
    identity = bundle.job["id"]
    for operation in (
        lambda: env.research.get_job(OTHER, env.study["id"], identity),
        lambda: env.research.open_artifact(OTHER, identity, "json", study_id=env.study["id"]),
        lambda: env.research.delete_archive(OTHER, identity),
    ):
        with pytest.raises(ResearchError) as failure:
            operation()
        assert failure.value.status == 404
    with pytest.raises(ResearchSkillError) as failure:
        env.bridge.get_tool_call(OTHER, draft["callId"])
    assert failure.value.status == 404
    env.clock[0] += ONLINE_REPORT_SECONDS - 1
    assert env.bridge.get_tool_call(OWNER, draft["callId"])["qualityStatus"] == "limited"
    original = env.research.get_job

    def cross_cutoff(*args, **kwargs):
        job = original(*args, **kwargs)
        env.clock[0] += 1
        return job

    with monkeypatch.context() as patch:
        patch.setattr(env.research, "get_job", cross_cutoff)
        card = env.bridge.get_tool_call(OWNER, draft["callId"])
    assert not card["reportReady"] and card["progressPhase"] == "archived"
    for item in (card, card["job"], env.research.get_job(OWNER, env.study["id"], identity)):
        assert item["qualityStatus"] == "unknown" and item["evidence"] == {}
        assert item["nextActions"] == item["missingRequirements"] == []
        assert "private report title" not in json.dumps(item)
    assert card["job"]["quality"] is None
    assert all(
        "quality" not in entry and "query" not in entry and "title" not in entry
        for entry in env.research.list_archives(OWNER)["reports"]
    )
    with pytest.raises(ResearchError) as failure:
        env.research.open_artifact(OWNER, identity, "json", study_id=env.study["id"])
    assert failure.value.status == 410
    env.research.delete_archive(OWNER, identity)
    assert env.bridge.get_tool_call(OWNER, draft["callId"])["progressPhase"] == "deleted"
    assert all(
        row["quality_summary_json"] == "{}"
        for row in env.rows("SELECT quality_summary_json FROM wb_research_reports")
    )
    assert env.rows("SELECT charged FROM wb_research_usage WHERE job_id=?", (identity,)) == [
        {"charged": 1}
    ]
