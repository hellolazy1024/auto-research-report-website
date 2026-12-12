"""Real stages/SQLite/Go SSE transport, deterministic MockTransport; model_calls = 0."""

import asyncio
import hashlib
import json
import logging
import sqlite3
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import test_skill_workflow as wf
from fastapi import APIRouter, HTTPException
from fastapi.testclient import TestClient

from research_workbench.agent_runtime.answer_llm import (
    AnswerLLMConfig,
    AnswerLLMError,
    OpenAICompatibleAnswerLLMClient,
)
from research_workbench.agent_skills.nature_skill_executor import NatureSkillExecutor
from research_workbench.agent_skills.nature_skill_prompts import (
    EXCERPT_BYTES,
    MATERIAL_BYTES,
    STAGE_PROMPTS,
    build_prompt,
    clip_utf8,
)
from research_workbench.agent_skills.workflow_runner import StageInput
from research_workbench.agent_skills.workflow_specs import WORKFLOWS
from research_workbench.research_contracts import CancelSkillRun, CreateSkillRun
from research_workbench.site_budget import SiteBudget, SiteBudgetConfig

env, evidence, manifests, runs = wf.env, wf.evidence, wf.manifests, wf.runs
no_network = wf.no_network
OWNER, pins, mm = wf.OWNER, wf.pins, wf.mm
PRIVATE = "未公开的私有材料片段_812654"
SECRET = "mock-secret-must-never-appear-91782"
COST = 1234


def body(stage_key):
    sections = {
        "材料范围与限制": "本次仅阅读用户选择的定位摘录，未选页面不在解释范围，完整实验设置仍需原文核查。",
        "背景": "固定显存下的缓存分配可能留下不能复用的空洞，使并发请求受到内存占用约束。",
        "核心问题": "显存固定时如何减少缓存浪费？",
        "初步机制因果链": "分配粒度改变可能影响空洞数量，再影响有效容量；这两条因果边都需要独立测量。",
        "机制因果链": "缓存块释放到复用之间的等待可能限制可用容量，需用分配轨迹区分碎片与排队因素。",
        "实验与证据对照": "同硬件基线应固定请求分布和调参次数，同时记录峰值显存与吞吐，当前摘录不足以确认收益。",
        "反证与未知": "若缓存已充分复用仍出现容量下降，则碎片解释不足，应检查预留空间和调度开销。",
        "阅读限制": "摘录未给出完整误差范围和全部工况，因此不能将单个观测推广到所有输入长度。",
        "背景与核心问题": "服务受固定内存约束时，需要区分容量损失来自空洞还是保守预留，才能界定优化目标。",
        "机制与证据总结": "现有分析支持将分配轨迹作为机制检验入口，但尚不能证明改动粒度会带来端到端收益。",
        "组会汇报 PPT 大纲": "第一页交代显存约束，第二页解释缓存分配链，第三页列基线与反证；本期不直接生成 .pptx。",
        "问题七要素": "场景为固定显存服务，触发条件是变长请求混合；对象是缓存分配，现有行为及资源影响需采样确认。",
        "现实边界线": "边界线左侧只列摘录已经支持的条件，右侧保留分配粒度影响有效容量这一待验证假设。",
        "线左：已核实事实": "已取得的仅为本次授权文字范围；没有独立运行记录，故不把性能变化列为已核实事实。",
        "线右：待验证假设": "假设更细分配能减少空洞，但需验证其元数据和调度成本是否抵消容量收益。",
        "限制墙": "资源受显存容量限制，平台差异可能影响分配开销，长短请求混合工况及近邻覆盖仍有缺口。",
        "近邻与三向反证": "先核查近邻是否已有复用策略，再调优简单基线，最后寻找碎片下降而吞吐不变的反例。",
        "机制推导": "从空洞不可利用推导有效容量受限，需要排除预留策略这一替代解释后才支持粒度假设。",
        "撤回或继续的条件": "若调优后的既有分配器消除容量差距，就撤回新机制假设；否则只在已测试工况内继续。",
        "可证伪问题": "固定预算时细分缓存能否减少空洞？",
        "近邻后续工作缝隙": "候选缝隙是变长混合负载下的复用条件，但缺少近邻原文时只能列为待查方向。",
        "原文页码证据": "引用只指向本次注入的材料定位；摘录没有提供的实验页不能补写或猜测。",
        "打破的隐含前提": "待检验的前提是分配块大小与复用效果无关，必须在固定请求分布下单独干预粒度。",
        "核心壁垒": "主要壁垒是将碎片影响与调度等待解耦，需要可重复的分配轨迹和一致的测量窗口。",
        "仍待验证临界条件": "当请求长度趋于一致时碎片假设可能失效，需要预先划分长度方差与容量压力区间。",
        "撤回假设条件": "若同预算强基线达到相同有效容量，或粒度干预未改变预期中介量，应撤回机制主张。",
        "原理与候选方案": "候选一改变缓存粒度，候选二只调整复用队列；两者应产生不同的空洞和等待轨迹。",
        "同预算强基线对照": "各方案固定显存、请求数据和调参次数，独立调优现有策略，并统一质量约束与测量窗口。",
        "可证伪假设": "在复用等待不变时，仅降低分配粒度应减少空洞；如果空洞不变，该机制解释即受反证。",
        "失效条件与未知": "元数据成本可能随粒度变小上升，当前没有实测轨迹，需把这项代价与收益共同列为未知。",
        "最小先否证实验计划": "先在受控请求回放中只改变块大小，测量空洞这一中介量，未出现预期变化即停止扩展。",
        "基线": "使用独立调优的既有分配器作为强基线，保持相同显存上限和请求序列，不借默认弱配置制造差距。",
        "干预变量": "仅改变缓存块大小，固定调度、精度与复用队列；额外因子需在后续实验中逐一引入。",
        "指标": "记录有效容量、不可用空洞、分配耗时及尾延迟，重复回放并报告波动，而非只选最优一次。",
        "决策规则": "若中介量未随干预改变则拒绝机制解释；中介量改变后仍需检查端到端代价和不确定性。",
        "撤回判据": "同预算基线已消除差异或元数据开销抵消容量收益时撤回方案，当前阶段不宣称任何提升比例。",
        "材料与审查范围": "审查限于授权摘录和前序分析，没有完整评测协议时只能诊断缺口，不能给出全面接受结论。",
        "主张-证据逐条盘点": "将容量改进主张对应到分配轨迹，将吞吐主张对应到同预算对照；缺失对应证据的主张保留待核实。",
        "证据充分性": "文字定位只能说明作者提出了机制，尚缺独立中介量与强基线对照，证据不能支持普遍性能结论。",
        "缺失前提与反证": "需要核查请求分布和质量约束是否一致；若简单复用策略已达到相同效果，新机制的必要性不足。",
        "论证漏洞与基线薄弱诊断": "主要漏洞是从容量变化直接推出吞吐收益，应补上中介量与代价测量，并独立调优现有基线。",
        "正式审稿意见": "优点是机制可证伪；主要问题是对照范围不足。请作者补充预算口径和误差范围，未指定会议故不给量表分数。",
        "回应建议": "先回应预算和工况是否可比，再给最小补证计划；尚未执行的新增实验应作为计划说明。",
        "证据边界与未知": "结论仅适用于当前可定位材料，不确定性和未覆盖平台须保留，不能用分析草稿替代原始证据。",
    }
    return (
        "\n\n".join(
            "## " + heading + "\n" + sections[heading]
            for heading in STAGE_PROMPTS[stage_key].headings
        )
        + "\n视觉未核查。"
    )


def response(text, *, usage=True):
    chunks = [dict(choices=[dict(delta=dict(content=text), finish_reason="stop")])]
    if usage:
        chunks.append(
            dict(
                choices=[],
                usage=dict(
                    prompt_tokens=17,
                    completion_tokens=23,
                    prompt_tokens_details=dict(cached_tokens=3),
                    opencode=dict(billing_source="go", list_cost="0.000001234"),
                ),
            )
        )
    data = "".join("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n" for chunk in chunks)
    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content=(data + "data: [DONE]\n\n").encode(),
    )


class GoMock:
    model_calls = 0

    def __init__(self):
        self.calls, self.payloads = [], []
        self.failure, self.hook, self.transform = None, None, None
        self.configs = []

    async def handle(self, request):
        assert request.url == "https://opencode.ai/inference/go/openai/v1/chat/completions"
        payload = json.loads(request.content)
        key = payload["messages"][0]["content"].split("当前阶段：")[1].splitlines()[0]
        self.calls.append(key)
        self.payloads.append(payload)
        assert payload["model"] == "deepseek-v4.1-flash"
        if self.hook:
            await self.hook(key)
        if self.failure:
            result = self.failure(key)
            if result is not None:
                return result
        text = self.transform(key, body(key)) if self.transform else body(key)
        materials = json.loads(payload["messages"][1]["content"])["authorizedExcerpts"]
        if materials and text:
            excerpt = materials[0]
            page = " p." + str(excerpt["page"]) if excerpt.get("page") else ""
            text += f"\n[材料:{excerpt['evidenceId']}{page}]"
        return response(text)

    def client(self, config):
        self.configs.append(config)
        return OpenAICompatibleAnswerLLMClient(config, transport=httpx.MockTransport(self.handle))


@pytest.fixture
def go(runs, env, monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("Real model networking is forbidden; model_calls must stay 0")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)
    env.control.site_budget = SiteBudget(env.control, SiteBudgetConfig(), clock=env.clock)
    mock = GoMock()
    runs.runner.executor = NatureSkillExecutor(
        runs.runs, AnswerLLMConfig(api_key=SECRET), client_factory=mock.client
    )
    return mock


def local_manifest(runs, env, *, text=PRIVATE, public=True, **manifest_patch):
    file_id, payload = pins.local_source(env)
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "INSERT INTO kb_nodes(node_id,source_id,level,kind,title,body,retention_class,created_at,updated_at) "
            "VALUES('node',?,3,'paragraph','paragraph',?,'source_excerpt',1,1)",
            ("local_file:" + file_id, text),
        )
    item = pins.pin(runs, **payload)
    selections = [mm.selection(item, "private_context")]
    if public:
        selections.append(mm.selection(pins.pin(runs)))
    return wf.manifest(runs, items=selections, **manifest_patch), item, payload


def attempts(runs):
    with runs.env.kb.connection(OWNER) as db:
        return [
            dict(row)
            for row in db.execute(
                "SELECT * FROM agent_skill_stage_attempts ORDER BY started_at,stage,attempt"
            )
        ]


def calls(runs):
    with runs.env.control.connection() as db:
        return [
            dict(row)
            for row in db.execute("SELECT * FROM wb_agent_calls ORDER BY created_at,call_id")
        ]


@pytest.mark.parametrize("skill", list(WORKFLOWS))
def test_four_nature_skills_real_go_protocol_prompts_artifacts_and_ledgers(runs, env, go, skill):
    view, item, payload = local_manifest(runs, env)
    initial, _ = wf.create(runs, skill=skill, view=view)
    final = wf.get(runs, initial).json()
    assert final["state"] == "completed", final
    assert go.calls == [stage.stageKey for stage in WORKFLOWS[skill]]
    for index, sent in enumerate(go.payloads):
        content = json.loads(sent["messages"][1]["content"])
        assert len(content["durablePriorArtifacts"]) == index
        excerpt = content["authorizedExcerpts"][0]
        assert excerpt["evidenceId"] == item["id"]
        assert excerpt["page"] == 1 and excerpt["locationId"] == payload["locator"]["locationId"]
        assert excerpt["text"] == PRIVATE
    all_prompts = str(go.payloads)
    for marker in {
        "paper_reading": ["机制因果链", "实验与证据对照", "PPT 大纲", "视觉未核查", ".pptx"],
        "problem_definition": [
            "现实边界线",
            "限制墙",
            "六字段",
            "近邻已解决，建议撤回",
            "撤回假设条件",
        ],
        "method_design": ["原理与候选方案", "同预算强基线对照", "最小先否证实验计划", "撤回判据"],
        "review_diagnosis": [
            "主张-证据逐条盘点",
            "正式审稿意见",
            "证据充分/不足/缺前提",
            "量表分数",
        ],
    }[skill]:
        assert marker in all_prompts
    receipts = {r["evidenceId"]: r for r in final["receipts"]}
    assert receipts[item["id"]]["consumedDigest"] == hashlib.sha256(PRIVATE.encode()).hexdigest()
    assert receipts[item["id"]]["consumerStage"] == go.calls[-1]
    assert len(final["artifacts"]) == len(go.calls)
    for artifact in final["artifacts"]:
        result = pins.call(
            runs, "GET", f"/api/agent/skill-runs/{initial['id']}/artifacts/{artifact['id']}"
        )
        assert result.status_code == 200 and result.json()["markdown"].startswith("## ")
        if skill == "paper_reading":
            assert "视觉未核查" in result.json()["readLimitations"]
    assert all(
        row["billing_state"] == "settled" and row["cost_units"] == COST for row in attempts(runs)
    )
    assert all(row["state"] == "completed" and row["cost_nusd"] == COST for row in calls(runs))
    summary = env.control.get_daily_usage_summary(OWNER)
    assert summary == dict(
        turns=len(go.calls), tokens=40 * len(go.calls), cost_nusd=COST * len(go.calls)
    )
    wallet = env.control.site_budget.summary()
    assert wallet["used"] == dict(tokens=40 * len(go.calls), cost_nusd=COST * len(go.calls))
    assert wallet["reserved"] == dict(tokens=0, cost_nusd=0)
    with env.kb.connection(OWNER) as db:
        assert db.execute("SELECT count(*) FROM agent_messages").fetchone()[0] == 0
    assert go.model_calls == 0


def test_provably_unsent_timeout_partial_resume_skips_completed_stage(runs, env, go):
    def timeout(key):
        if key == "causal_chain_reading":
            raise httpx.ConnectTimeout("mock timeout, no server received the request")

    go.failure = timeout
    view, item, _ = local_manifest(runs, env)
    initial, _ = wf.create(runs, view=view)
    partial = wf.get(runs, initial).json()
    assert partial["state"] == "partial" and partial["nextStage"] == "causal_chain_reading"
    assert partial["completedStages"] == ["ingest_evidence"]
    receipt = next(r for r in partial["receipts"] if r["evidenceId"] == item["id"])
    assert receipt["status"] == "consumed" and receipt["consumerStage"] == "ingest_evidence"
    go.failure = None
    resumed = pins.call(
        runs,
        "POST",
        f"/api/agent/skill-runs/{initial['id']}/resume",
        json=dict(expectedRevision=partial["revision"], requestKey="resume-go"),
    )
    assert resumed.status_code == 202
    assert wf.get(runs, initial).json()["state"] == "completed"
    assert go.calls == [
        "ingest_evidence",
        "causal_chain_reading",
        "causal_chain_reading",
        "ppt_outline_synthesis",
    ]


@pytest.mark.parametrize(
    "failure", ["disconnect", "read_timeout", "no_usage", "no_cost", "wrong_billing"]
)
def test_uncertain_delivery_never_retries_and_resume_409(runs, env, go, failure):
    def fail(key):
        if failure == "disconnect":
            raise httpx.RemoteProtocolError(PRIVATE + SECRET)
        if failure == "read_timeout":
            raise httpx.ReadTimeout(PRIVATE + SECRET)
        if failure == "no_usage":
            return response(body(key), usage=False)
        result = response(body(key))
        raw = (
            result.content.replace(b'"list_cost": "0.000001234"', b'"list_cost": null')
            if failure == "no_cost"
            else result.content.replace(b'"billing_source": "go"', b'"billing_source": "other"')
        )
        return httpx.Response(200, headers=result.headers, content=raw)

    go.failure = fail
    initial, _ = wf.create(runs)
    final = wf.get(runs, initial).json()
    assert final["state"] in {"failed", "partial"} and final["artifacts"] == []
    assert len(go.calls) == 1
    assert attempts(runs)[0]["billing_state"] == "unknown_pending"
    assert calls(runs)[0]["state"] == "sent_unknown"
    assert env.control.site_budget.summary()["reserved"]["cost_nusd"] > 0
    result = pins.call(
        runs,
        "POST",
        f"/api/agent/skill-runs/{initial['id']}/resume",
        json=dict(expectedRevision=final["revision"], requestKey="no-duplicate-charge"),
    )
    assert result.status_code == 409 and "billing_reconciliation_required" in result.text
    assert len(go.calls) == 1


@pytest.mark.parametrize("bad", ["", "x" * 20_001, "好的，论文很好。", "headings_only"])
def test_invalid_model_output_fails_but_definitive_usage_settles(runs, go, bad):
    go.transform = (
        lambda key, text: "\n".join("## " + h for h in STAGE_PROMPTS[key].headings)
        if bad == "headings_only"
        else bad
    )
    initial, _ = wf.create(runs)
    final = wf.get(runs, initial).json()
    assert final["state"] == "failed" and final["errorCode"] == "stage_output_invalid"
    assert final["artifacts"] == [] and len(go.calls) == 1
    assert attempts(runs)[0]["cost_units"] == calls(runs)[0]["cost_nusd"] == COST
    assert attempts(runs)[0]["billing_state"] == "settled"


@pytest.mark.parametrize("action", ["cancel", "revoke", "quota"])
def test_mid_stage_cancel_revoke_or_quota_blocks_later_calls_and_private_leaks(
    runs, env, go, caplog, action
):
    caplog.set_level(logging.INFO)
    view, _, _ = local_manifest(runs, env)
    if action != "quota":
        # Even a response that copies the private prompt cannot survive a
        # cancelled/revoked output fence.
        go.transform = lambda key, text: text + PRIVATE

    async def hook(key):
        def change():
            with env.kb.connection(OWNER) as db:
                run_id = db.execute("SELECT run_id FROM agent_skill_runs").fetchone()[0]
            if action == "cancel":
                current = runs.runs.get_run(runs.actor, run_id)
                runs.runs.cancel_run(
                    runs.actor, run_id, CancelSkillRun(expectedRevision=current.revision)
                )
            elif action == "revoke":
                env.control.bump_authz_version(OWNER)
            else:
                with env.control.transaction() as db:
                    db.execute(
                        "UPDATE wb_agent_meta SET daily_token_limit=0 WHERE owner_user_id=?",
                        (OWNER,),
                    )

        await asyncio.to_thread(change)

    go.hook = hook
    initial, _ = wf.create(runs, view=view)
    assert len(go.calls) == 1
    with env.kb.connection(OWNER) as db:
        artifacts = str(
            [dict(row) for row in db.execute("SELECT body_json FROM agent_skill_artifacts")]
        )
        events = str(
            [dict(row) for row in db.execute("SELECT payload_json FROM agent_skill_run_events")]
        )
        state = db.execute(
            "SELECT state FROM agent_skill_runs WHERE run_id=?", (initial["id"],)
        ).fetchone()[0]
    assert state in {"failed", "cancelled", "revoked"}
    assert PRIVATE not in artifacts + events + caplog.text
    assert SECRET not in artifacts + events + caplog.text
    assert all(row["state"] == "completed" and row["cost_nusd"] == COST for row in calls(runs))


def test_context_truncation_digest_exact_injected_excerpt_and_no_unselected_text(runs, env, go):
    text = PRIVATE + "中文边界" * 12_000
    view, item, selected_payload = local_manifest(runs, env, text=text)
    with env.kb.transaction(OWNER) as db:
        db.execute(
            "INSERT INTO kb_nodes(node_id,source_id,level,kind,title,body,retention_class,created_at,updated_at) VALUES('secret-other',?,3,'paragraph','other','never-authorized-928175','source_excerpt',1,1)",
            (selected_payload["sourceKey"],),
        )
        # An unselected paragraph from the same authorized file must not become
        # context merely because its source is authorized.
    initial, _ = wf.create(runs, view=view)
    final = wf.get(runs, initial).json()
    assert final["state"] == "completed"
    for payload in go.payloads:
        assert "never-authorized-928175" not in str(payload)
        data = json.loads(payload["messages"][1]["content"])
        excerpt = data["authorizedExcerpts"][0]
        assert excerpt["truncated"] and len(excerpt["text"].encode()) <= EXCERPT_BYTES
    digest = hashlib.sha256(clip_utf8(text, EXCERPT_BYTES).encode()).hexdigest()
    assert (
        next(r for r in final["receipts"] if r["evidenceId"] == item["id"])["consumedDigest"]
        == digest
    )
    assert digest != hashlib.sha256(text.encode()).hexdigest()


def test_cold_archive_rechecked_after_read_before_http_zero_calls(runs, env, go, monkeypatch):
    view, _, _ = local_manifest(runs, env)
    original = runs.runs.model_context

    def expire(identity, lease, spec, attempt):
        with env.kb.transaction(OWNER) as db:
            db.execute("UPDATE kb_sources SET readable_until=?", (env.clock() - 1,))
        return original(identity, lease, spec, attempt)

    monkeypatch.setattr(runs.runs, "model_context", expire)
    initial, _ = wf.create(runs, view=view)
    assert go.calls == [] and calls(runs) == []
    assert wf.get(runs, initial).json()["state"] == "revoked"


def test_default_single_execution_slot_works_with_stage_reservation(runs, env, go):
    with env.control.transaction() as db:
        db.execute("UPDATE wb_agent_meta SET execution_limit=1 WHERE owner_user_id=?", (OWNER,))
    initial, _ = wf.create(runs)
    assert wf.get(runs, initial).json()["state"] == "completed"
    assert len(go.calls) == 3


def test_prompt_total_material_bytes_and_prior_run_isolation():
    spec = WORKFLOWS["method_design"][0]
    stage = StageInput(
        "run",
        "v1",
        spec,
        1,
        "query",
        tuple(dict(evidenceId=str(i), text="中" * 10_000) for i in range(20)),
        (),
        "method_design",
    )
    context = build_prompt(stage)
    assert sum(len(m["text"].encode()) for m in context.materials) <= MATERIAL_BYTES
    assert len(context.messages[1]["content"].encode()) < 60_000


def test_async_real_executor_endpoints_sqlite_connect_execute_zero(runs, env, go, monkeypatch):
    counts = dict(connect=0, execute=0)
    original = sqlite3.connect
    view = wf.manifest(runs)

    def on_loop():
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    class Traced(sqlite3.Connection):
        def execute(self, *args, **kwargs):
            counts["execute"] += int(on_loop())
            return super().execute(*args, **kwargs)

    def connect(*args, **kwargs):
        counts["connect"] += int(on_loop())
        kwargs.setdefault("factory", Traced)
        return original(*args, **kwargs)

    with env.kb.connection(OWNER) as db:
        db.set_trace_callback(
            lambda _: counts.__setitem__("execute", counts["execute"] + int(on_loop()))
        )
    monkeypatch.setattr(sqlite3, "connect", connect)
    initial, _ = wf.create(runs, view=view)
    final = wf.get(runs, initial).json()
    assert final["state"] == "completed"
    assert (
        pins.call(runs, "GET", f"/api/agent/skill-runs/{initial['id']}/events").status_code == 200
    )
    assert (
        pins.call(
            runs,
            "GET",
            f"/api/agent/skill-runs/{initial['id']}/artifacts/{final['artifacts'][0]['id']}",
        ).status_code
        == 200
    )
    assert counts == dict(connect=0, execute=0)


@pytest.mark.parametrize(
    "configured,disabled,injected",
    [
        (False, False, False),
        (True, False, False),
        (True, True, False),
        (False, False, True),
        (True, False, True),
    ],
)
def test_app_auto_assembly_uses_shared_config_and_offline_or_disabled_stays_503(
    runs, env, go, monkeypatch, configured, disabled, injected
):
    from research_workbench import app as host
    from research_workbench.auth.models import AuthConfig
    from research_workbench.config import WorkbenchConfig

    config = WorkbenchConfig(
        str(runs.client.base_url).rstrip("/"),
        env.kb.data_dir,
        answer_llm=AnswerLLMConfig(api_key=SECRET if configured else ""),
    )
    auth_config = AuthConfig(config.origin, "mock-client", "mock-secret", bootstrap_github_id=9001)
    auth = SimpleNamespace(router=APIRouter(), config=auth_config)
    worker = SimpleNamespace(start=lambda: None, stop=lambda: None, ready=lambda: True)
    monkeypatch.setattr(host, "_prepare_directory", lambda c: None)
    monkeypatch.setattr(
        host,
        "_services",
        lambda *args: (auth, env.research, worker, SimpleNamespace(router=APIRouter())),
    )
    monkeypatch.setattr(host, "_maintenance", lambda *args: None)
    env.research.site_budget = env.control.site_budget
    # Ordinary answers and scheduler clients stay idle; only the Nature client
    # factory gets deterministic HTTP responses.
    original = NatureSkillExecutor.__init__

    def init(self, store, llm_config):
        original(self, store, llm_config, client_factory=go.client)

    monkeypatch.setattr(NatureSkillExecutor, "__init__", init)

    class QueueAdapter:
        def __init__(self):
            self.calls = []

        def __len__(self):
            return 0

        async def __call__(self, stage):
            self.calls.append(stage.stage.stageKey)
            return wf.StageResult(stage.stage.requiredOutputKind, body(stage.stage.stageKey))

    adapter = QueueAdapter() if injected else False if disabled else None
    application = host.create_app(
        config=config,
        auth_config=auth_config,
        clock=env.clock,
        agent_skill_stage_executor=adapter,
    )
    from research_workbench.auth.service import require_agent_member

    application.dependency_overrides[require_agent_member] = lambda: env.members[OWNER]
    view = wf.manifest(runs)
    with TestClient(application, base_url=config.origin) as client:
        selected = application.state.skill_runs.runner.executor
        if injected:
            assert not adapter and selected is adapter
        elif configured and not disabled:
            assert (
                isinstance(selected, NatureSkillExecutor) and selected.config == config.answer_llm
            )
        else:
            assert selected is None
        result = client.post(
            f"/api/agent/sessions/{runs.session}/skill-runs",
            headers=wf.mm.pins.harness.headers(env),
            json=dict(
                skillKey="paper_reading",
                workflowVersion="v1",
                manifestId=view["id"],
                requestKey="app-assembly",
            ),
        )
        enabled = injected or configured and not disabled
        assert result.status_code == (202 if enabled else 503), result.text
        if enabled:
            final = client.get(
                f"/api/agent/skill-runs/{result.json()['id']}",
                headers=wf.mm.pins.harness.headers(env),
            ).json()
            assert final["state"] == "completed"
    if injected:
        assert adapter.calls == [spec.stageKey for spec in WORKFLOWS["paper_reading"]]
    assert len(go.calls) == (3 if configured and not disabled and not injected else 0)


def test_zdr_policy_rejects_unreviewed_model_and_endpoint():
    with pytest.raises(AnswerLLMError, match="zdr_policy_violation"):
        replace(AnswerLLMConfig(api_key=SECRET), model="not-reviewed")
    with pytest.raises(AnswerLLMError, match="zdr_policy_violation"):
        replace(AnswerLLMConfig(api_key=SECRET), base_url="https://unreviewed.example/v1")


@pytest.mark.parametrize("action", ["cancel", "revoke", "quota", "expire", "lease"])
def test_last_instant_admission_rechecks_permissions_lease_and_quota_zero_http(
    runs, env, go, monkeypatch, action
):
    view, _, _ = local_manifest(runs, env)
    original = runs.runs.admit_model_request

    def gate(identity, lease, spec, attempt, call, materials):
        if action == "cancel":
            current = runs.runs.get_run(identity, lease.run_id)
            runs.runs.cancel_run(
                identity, lease.run_id, CancelSkillRun(expectedRevision=current.revision)
            )
        elif action == "revoke":
            env.control.bump_authz_version(OWNER)
        elif action == "quota":
            with env.control.transaction() as db:
                db.execute(
                    "UPDATE wb_agent_meta SET daily_token_limit=0 WHERE owner_user_id=?", (OWNER,)
                )
        elif action == "expire":
            with env.kb.transaction(OWNER) as db:
                db.execute("UPDATE kb_sources SET readable_until=?", (env.clock() - 1,))
        else:
            with env.kb.transaction(OWNER) as db:
                db.execute("UPDATE agent_skill_runs SET lease_until=?", (env.clock() - 1,))
        return original(identity, lease, spec, attempt, call, materials)

    monkeypatch.setattr(runs.runs, "admit_model_request", gate)
    wf.create(runs, view=view)
    assert go.calls == []
    assert calls(runs)[0]["state"] == "not_started"
    assert attempts(runs)[0]["billing_state"] in {"none", "settled"}
    assert env.control.site_budget.summary()["reserved"] == dict(tokens=0, cost_nusd=0)
    with env.kb.connection(OWNER) as db:
        manifest_body = json.loads(
            db.execute("SELECT body_json FROM agent_material_manifests").fetchone()[0]
        )
        assert all(r["status"] != "consumed" for r in manifest_body["receipts"])
        assert db.execute("SELECT count(*) FROM agent_skill_artifacts").fetchone()[0] == 0


def test_phase_deadline_before_http_is_resumable_and_reservations_are_released(
    runs, go, monkeypatch
):
    import time

    original = runs.runner.executor._prepare

    def slow(stage, encoded, config):
        time.sleep(0.2)
        return original(stage, encoded, config)

    monkeypatch.setattr(runs.runner.executor, "_prepare", slow)
    runs.runner.timeouts = {"ingest_evidence": 0.15}
    initial, _ = wf.create(runs)
    partial = wf.get(runs, initial).json()
    assert partial["state"] == "partial" and partial["nextStage"] == "ingest_evidence"
    assert go.calls == []
    assert all(row["state"] == "not_started" for row in calls(runs))
    assert attempts(runs)[0]["billing_state"] != "unknown_pending"
    monkeypatch.setattr(runs.runner.executor, "_prepare", original)
    runs.runner.timeouts = None
    result = pins.call(
        runs,
        "POST",
        f"/api/agent/skill-runs/{initial['id']}/resume",
        json=dict(expectedRevision=partial["revision"], requestKey="resume-unsent"),
    )
    assert result.status_code == 202 and wf.get(runs, initial).json()["state"] == "completed"
    assert len(go.calls) == 3


@pytest.mark.parametrize(
    "limit", ["daily_token_limit", "daily_cost_nusd_limit", "daily_turn_limit"]
)
def test_member_stage_reservation_cannot_bypass_daily_quota(runs, env, go, limit):
    view = wf.manifest(runs)
    # A positive but insufficient limit passes run creation; metered admission
    # must still reserve the complete bounded request before any HTTP.
    with env.control.transaction() as db:
        db.execute(f"UPDATE wb_agent_meta SET {limit}=1 WHERE owner_user_id=?", (OWNER,))
    initial, _ = wf.create(runs, view=view)
    final = wf.get(runs, initial).json()
    assert final["state"] == "failed"
    assert len(go.calls) == (1 if limit == "daily_turn_limit" else 0)


def test_site_wallet_blocks_stage_before_http(runs, env, go):
    env.control.site_budget = SiteBudget(
        env.control, SiteBudgetConfig(daily_token_limit=1), clock=env.clock
    )
    initial, _ = wf.create(runs)
    assert wf.get(runs, initial).json()["state"] == "failed"
    assert go.calls == []
    assert env.control.site_budget.summary()["reserved"] == dict(tokens=0, cost_nusd=0)


def test_all_existing_stage_ids_have_original_prompt_and_non_zdr_is_never_sent(runs, go):
    assert set(STAGE_PROMPTS) == {spec.stageKey for stages in WORKFLOWS.values() for spec in stages}
    runs.runner.executor.config = replace(
        runs.runner.executor.config, strict_zdr=False, model="unreviewed"
    )
    initial, _ = wf.create(runs)
    assert wf.get(runs, initial).json()["state"] == "failed" and go.calls == []


def test_protocol_interrupt_after_authoritative_receipt_settles_known_usage(runs, go):
    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            data = response(body("ingest_evidence")).content.split(b"data: [DONE]")[0]
            yield data
            raise httpx.RemoteProtocolError(PRIVATE + SECRET)

    go.failure = lambda key: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, stream=Interrupted()
    )
    initial, _ = wf.create(runs)
    assert wf.get(runs, initial).json()["state"] == "failed"
    assert len(go.calls) == 1
    assert calls(runs)[0]["state"] == "completed" and calls(runs)[0]["cost_nusd"] == COST
    assert attempts(runs)[0]["billing_state"] == "settled"


def test_hallucinated_material_locator_is_failed_with_known_cost(runs, env, go):
    view, _, _ = local_manifest(runs, env)
    go.transform = lambda key, text: text + "\n[材料:unselected-id p.9]"
    initial, _ = wf.create(runs, view=view)
    assert wf.get(runs, initial).json()["state"] == "failed"
    assert calls(runs)[0]["cost_nusd"] == COST


@pytest.mark.parametrize("fence", ["```", "~~~", "````"])
def test_code_fence_heading_comments_are_retained_in_paid_artifacts(runs, env, go, fence):
    view, _, _ = local_manifest(runs, env)
    code = f"\n{fence}python\n## 计算每秒处理数\nrate = N / t\n{fence}\n"
    go.transform = lambda key, text: text + code
    initial, _ = wf.create(runs, view=view)
    final = wf.get(runs, initial).json()
    assert final["state"] == "completed" and len(go.calls) == 3
    for item in final["artifacts"]:
        artifact = pins.call(
            runs, "GET", f"/api/agent/skill-runs/{initial['id']}/artifacts/{item['id']}"
        ).json()
        assert code in artifact["markdown"]
    assert all(
        row["billing_state"] == "settled" and row["cost_units"] == COST for row in attempts(runs)
    )


@pytest.mark.parametrize("variant", ["identical", "different_notices", "generic_variations"])
def test_repeated_or_generic_sections_are_failed_after_known_usage(runs, env, go, variant):
    view, _, _ = local_manifest(runs, env)

    def transform(key, text):
        paragraphs = ["这个问题值得进一步深入研究，我们将在后续工作中持续关注。"] * 4
        if variant == "identical":
            # Also reject repeated domain text, even when it is not a known
            # boilerplate phrase and has enough length/character diversity.
            paragraphs = ["固定显存需要同时记录空洞容量和分配耗时，才能判断复用机制的代价。"] * 4
        if variant == "generic_variations":
            paragraphs = [
                "这个问题值得进一步深入研究。",
                "该方向需要进一步研究。",
                "我们将在后续工作中持续关注。",
                "未来将继续探索，后续工作将持续关注。",
            ]
        return (
            "\n\n".join(
                f"## {heading}\n{paragraphs[i]}"
                + ("\n视觉未核查。" * (i + 1) if variant == "different_notices" else "")
                for i, heading in enumerate(STAGE_PROMPTS[key].headings)
            )
            + "\n视觉未核查。"
        )

    go.transform = transform
    initial, _ = wf.create(runs, view=view)
    final = wf.get(runs, initial).json()
    assert final["state"] == "failed" and final["errorCode"] == "stage_output_invalid"
    assert final["artifacts"] == [] and len(go.calls) == 1
    assert calls(runs)[0]["cost_nusd"] == COST and attempts(runs)[0]["billing_state"] == "settled"


@pytest.mark.parametrize(
    "question,valid", [("显存固定时如何减少缓存浪费？", True), ("", False), ("待补充", False)]
)
def test_concise_specific_core_question_and_empty_section(runs, go, question, valid):
    normal = "显存固定时如何减少缓存浪费？"
    assert len(normal) < 16
    go.transform = lambda key, text: text.replace(normal, question)
    initial, _ = wf.create(runs)
    final = wf.get(runs, initial).json()
    assert final["state"] == ("completed" if valid else "failed")
    assert len(go.calls) == (3 if valid else 1)
    if not valid:
        assert final["artifacts"] == [] and final["errorCode"] == "stage_output_invalid"


def queued_run(runs, view):
    return runs.runs.create_run(
        runs.actor,
        runs.session,
        CreateSkillRun(
            skillKey="paper_reading",
            workflowVersion="v1",
            manifestId=view["id"],
            requestKey=str(uuid4()),
        ),
    )[0]


@pytest.mark.parametrize(
    "case", ["two_skills", "skill_and_answer", "third_rejected", "slots_reclaimed"]
)
def test_two_slot_capacity_counts_exact_execution_identities(runs, env, go, case):
    views = [wf.manifest(runs) for _ in range(3)]
    with env.control.transaction() as db:
        db.execute("UPDATE wb_agent_meta SET execution_limit=2 WHERE owner_user_id=?", (OWNER,))

    async def scenario():
        started, release = asyncio.Queue(), asyncio.Event()
        tasks, run_ids, answer_requests = [], [], []

        async def hook(key):
            if key == "ingest_evidence":
                started.put_nowait("skill")
                await release.wait()

        go.hook = hook

        async def ordinary_answer():
            # The ordinary-answer ledger identity, transport and receipt remain
            # independent from the simultaneously running SkillRun.
            ledger = env.ledger
            reservation = await asyncio.to_thread(
                ledger.reserve_turn,
                OWNER,
                runs.session,
                {"message": "ordinary answer"},
                idempotency_key=str(uuid4()),
                authz_version=1,
                reserved_tokens=100_000,
                reserved_cost_nusd=250_000_000,
            )
            call = await asyncio.to_thread(
                ledger.prepare_call,
                reservation["turn_id"],
                1,
                model_id="deepseek-v4.1-flash",
                canonical_id="opencode/deepseek-v4.1-flash",
                site_tokens=100_000,
                site_cost_nusd=250_000_000,
            )

            async def admit():
                await asyncio.to_thread(ledger.mark_call_sent_unknown, call["call_id"])

            async def transport(request):
                answer_requests.append(request)
                started.put_nowait("answer")
                await release.wait()
                return response("ordinary answer from the local Go mock")

            async with OpenAICompatibleAnswerLLMClient(
                AnswerLLMConfig(api_key=SECRET),
                transport=httpx.MockTransport(transport),
            ) as client:
                result = await client.complete(
                    [dict(role="user", content="ordinary answer")], before_send=admit
                )
            await asyncio.to_thread(
                ledger.complete_call,
                call["call_id"],
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                cached_tokens=result.cached_tokens,
                cost_nusd=result.cost_nusd,
            )
            await asyncio.to_thread(ledger.settle_turn_if_reconciled, reservation["turn_id"])

        async def start_skill(view):
            run = await asyncio.to_thread(queued_run, runs, view)
            run_ids.append(run.id)
            tasks.append(asyncio.create_task(runs.runner.execute(runs.actor, run.id)))

        try:
            if case == "skill_and_answer":
                tasks.append(asyncio.create_task(ordinary_answer()))
                assert await asyncio.wait_for(started.get(), 20) == "answer"
                await start_skill(views[0])
            else:
                await start_skill(views[0])
                assert await asyncio.wait_for(started.get(), 20) == "skill"
                await start_skill(views[1])
            assert await asyncio.wait_for(started.get(), 20) == "skill"
            in_flight = await asyncio.to_thread(calls, runs)
            assert len(in_flight) == 2 and all(row["state"] == "sent_unknown" for row in in_flight)
            if case == "third_rejected":
                held_before = await asyncio.to_thread(env.control.site_budget.summary)
                with pytest.raises(HTTPException) as caught:
                    await asyncio.to_thread(queued_run, runs, views[2])
                assert (
                    caught.value.status_code == 409
                    and caught.value.detail["code"] == "quota_exceeded"
                )
                from research_workbench.agent_runtime.sse import AgentRuntimeError

                with pytest.raises(AgentRuntimeError) as answer_error:
                    await asyncio.to_thread(
                        env.ledger.reserve_turn,
                        OWNER,
                        runs.session,
                        {"message": "third answer"},
                        idempotency_key=str(uuid4()),
                        authz_version=1,
                    )
                assert answer_error.value.code == "quota_exceeded"
                held_after = await asyncio.to_thread(env.control.site_budget.summary)
                assert held_before == held_after
                assert await asyncio.to_thread(calls, runs) == in_flight
        finally:
            release.set()
            await asyncio.gather(*tasks)
        for run_id in run_ids:
            final = await asyncio.to_thread(runs.runs.get_run, runs.actor, run_id)
            assert final.state == "completed"
        if case == "slots_reclaimed":
            run = await asyncio.to_thread(queued_run, runs, views[2])
            await runs.runner.execute(runs.actor, run.id)
            final = await asyncio.to_thread(runs.runs.get_run, runs.actor, run.id)
            assert final.state == "completed"
        assert len(answer_requests) == (1 if case == "skill_and_answer" else 0)
        wallet = await asyncio.to_thread(env.control.site_budget.summary)
        assert wallet["reserved"] == dict(tokens=0, cost_nusd=0)
        assert wallet["used"] == dict(
            tokens=40 * (len(go.calls) + len(answer_requests)),
            cost_nusd=COST * (len(go.calls) + len(answer_requests)),
        )

    asyncio.run(scenario())
    assert go.model_calls == 0


@pytest.mark.parametrize(
    "change",
    [
        "member_disabled",
        "session_scope_revoked",
        "session_auth_revoked",
        "cold_archive",
        "lease_preempted",
    ],
)
def test_late_known_receipt_cannot_restore_revoked_content_or_lease(runs, env, go, change):
    view, private, _ = local_manifest(runs, env)
    report = None
    if change == "cold_archive":
        report = pins.report_source(runs, env)
        item = pins.pin(runs, **report)
        view = wf.manifest(
            runs,
            items=[mm.selection(private, "private_context"), mm.selection(item, "private_context")],
        )
    late_body = "late-response-must-never-be-persisted-9812"
    first_body = "first-private-response-erased-on-revocation-3912"
    snapshot = {}
    go.transform = (
        lambda key, text: text
        + "\n"
        + (first_body if key == "ingest_evidence" else late_body)
        + PRIVATE
    )

    def artifacts(db):
        return [
            dict(row)
            for row in db.execute(
                "SELECT artifact_id,state,body_json FROM agent_skill_artifacts ORDER BY artifact_id"
            )
        ]

    def lease(row):
        return tuple(
            row[name] for name in ("lease_epoch", "lease_token", "lease_until", "heartbeat_at")
        )

    async def hook(key):
        if key != "causal_chain_reading":
            return

        def mutate():
            with env.kb.connection(OWNER) as db:
                row = db.execute("SELECT * FROM agent_skill_runs").fetchone()
                snapshot["run_id"] = row["run_id"]
                snapshot["old_lease"] = lease(row)
                before = artifacts(db)
                assert len(before) == 1 and first_body in before[0]["body_json"]
            if change == "member_disabled":
                env.control.set_member_status(OWNER, "disabled")
            elif change == "session_scope_revoked":
                env.kb._record_revocation(OWNER, "session", runs.session)
            elif change == "session_auth_revoked":
                from research_workbench.auth import AuthStore

                AuthStore(env.control.database_path, clock=env.clock).revoke(env.tokens[OWNER])
            elif change == "cold_archive":
                with env.control.transaction() as db:
                    db.execute(
                        "UPDATE wb_research_reports SET finished_at=?,user_readable_until=? WHERE report_id=?",
                        (env.clock() - 30 * 86400, env.clock(), report["sourceKey"][7:]),
                    )
                with env.kb.transaction(OWNER) as db:
                    db.execute(
                        "UPDATE kb_sources SET readable_until=? WHERE source_key=?",
                        (env.clock(), report["sourceKey"]),
                    )
                assert runs.runs.get_run(runs.actor, snapshot["run_id"]).state == "revoked"
            else:
                # Trusted takeover advances the fencing generation; no second
                # worker or provider request is started by this simulation.
                with env.kb.transaction(OWNER) as db:
                    db.execute(
                        "UPDATE agent_skill_runs SET lease_epoch=lease_epoch+1,lease_token='replacement-owner',lease_until=?",
                        (env.clock() + 180,),
                    )
            with env.kb.connection(OWNER) as db:
                row = db.execute("SELECT * FROM agent_skill_runs").fetchone()
                snapshot["lease"] = lease(row)
                snapshot["state"] = row["state"]
                snapshot["artifacts"] = artifacts(db)
                if change in {"member_disabled", "session_scope_revoked", "cold_archive"}:
                    assert (
                        row["state"] == "revoked"
                        and row["lease_token"] is None
                        and row["lease_until"] is None
                    )
                    assert all(
                        json.loads(item["body_json"])["markdown"] == ""
                        for item in snapshot["artifacts"]
                    )

        await asyncio.to_thread(mutate)

    go.hook = hook
    wf.create(runs, view=view)
    assert go.calls == ["ingest_evidence", "causal_chain_reading"]
    with env.kb.connection(OWNER) as db:
        row = db.execute("SELECT * FROM agent_skill_runs").fetchone()
        assert row["state"] == snapshot["state"]
        if row["state"] == "revoked":
            # Replaying a revocation may fence once more. It may only advance
            # the epoch, never recreate a lease or renew its heartbeat.
            assert lease(row)[0] >= snapshot["lease"][0]
            assert lease(row)[1:] == snapshot["lease"][1:]
        else:
            assert lease(row) == snapshot["lease"]
        current_artifacts = artifacts(db)
        if row["state"] == "revoked":
            assert [item["artifact_id"] for item in current_artifacts] == [
                item["artifact_id"] for item in snapshot["artifacts"]
            ]
            for item in current_artifacts:
                erased = json.loads(item["body_json"])
                assert item["state"] == erased["state"] == "revoked"
                assert (
                    erased["markdown"] == ""
                    and erased["evidenceIds"] == erased["judgmentIds"] == []
                )
                assert erased["readLimitations"]
            assert row["checkpoint_json"] == "{}"
            assert all(secret not in str(current_artifacts) for secret in (first_body, PRIVATE))
        else:
            assert current_artifacts == snapshot["artifacts"]
        assert late_body not in str(current_artifacts)
        assert all(
            row["billing_state"] == "settled" and row["cost_units"] == COST
            for row in db.execute("SELECT * FROM agent_skill_stage_attempts")
        )
    if change == "lease_preempted":
        assert snapshot["lease"][0] == snapshot["old_lease"][0] + 1
        assert snapshot["lease"][1] != snapshot["old_lease"][1]
    paid = calls(runs)
    assert len(paid) == 2 and all(row["state"] == "completed" for row in paid)
    assert sum(row["cost_nusd"] for row in paid) == 2 * COST
    assert env.control.site_budget.summary()["reserved"] == dict(tokens=0, cost_nusd=0)


def test_control_ledger_and_events_only_store_safe_scalars(runs, env, go, caplog):
    caplog.set_level(logging.INFO)
    question, model_text = (
        "private-question-never-in-control-5832",
        "private-model-answer-never-in-events-6358",
    )
    view, _, _ = local_manifest(runs, env, query=question)
    go.transform = lambda key, text: text + "\n" + model_text
    initial, _ = wf.create(runs, view=view)
    final = wf.get(runs, initial).json()
    assert (
        final["state"] == "completed"
        and question in str(go.payloads)
        and PRIVATE in str(go.payloads)
    )
    with env.control.connection() as db:
        control = {
            table: [dict(row) for row in db.execute(f"SELECT * FROM {table}")]
            for table in ("wb_agent_usage_ledger", "wb_agent_calls", "wb_runtime_meta")
        }
    with env.kb.connection(OWNER) as db:
        events = [
            json.loads(row[0])
            for row in db.execute("SELECT payload_json FROM agent_skill_run_events")
        ]
        assert model_text in str(
            [row[0] for row in db.execute("SELECT body_json FROM agent_skill_artifacts")]
        )
    for table in control.values():
        assert all(
            type(value) in {str, int, float, type(None)} for row in table for value in row.values()
        )
    assert all(
        type(value) in {str, int, bool, type(None)} for event in events for value in event.values()
    )
    exposed = (
        json.dumps(control, ensure_ascii=False)
        + json.dumps(events, ensure_ascii=False)
        + caplog.text
    )
    assert all(private not in exposed for private in (question, PRIVATE, model_text, SECRET))
    assert go.model_calls == 0
