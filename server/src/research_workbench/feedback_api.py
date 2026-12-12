"""Owner and reviewer routes for public-source quality feedback."""

from datetime import date, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from . import feedback_ai_jobs, feedback_handoff, feedback_improvements
from .agent_runtime.answer_llm import AnswerLLMError
from .auth.service import require_member
from .feedback_batches import BatchSourceError
from .feedback_store import FeedbackError
from .public_content_source import SourceResolutionError
from .site_budget import SiteBudgetError


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Target(StrictInput):
    dailyReportId: str = Field(min_length=1, max_length=256)
    anchor: str = Field(min_length=1, max_length=1000)
    title: str | None = Field(default=None, max_length=512)


class Evaluation(StrictInput):
    rating: Literal["helpful", "problem"]
    reason: str | None = Field(default=None, max_length=48)
    note: str = Field(default="", max_length=4000)


class Create(Evaluation):
    target: Target
    highlightText: str = Field(min_length=1, max_length=20000)


class Revision(StrictInput):
    expectedRevision: int = Field(ge=1)


class Edit(Evaluation, Revision):
    pass


class ReconcileJob(StrictInput):
    expectedState: Literal["blocked", "running"]


class ImprovementVersion(StrictInput):
    expectedVersion: int = Field(ge=0)


class ImprovementDraft(ImprovementVersion):
    guidance: str = Field(min_length=1, max_length=4000)
    hypothesis: str = Field(min_length=1, max_length=4000)
    taskId: str = Field(min_length=1, max_length=200)
    baselineVersion: str = Field(pattern="^[a-f0-9]{40}$")


class Decision(Revision):
    category: Literal[
        "website", "content_error", "expression", "generation_pattern", "quality_example"
    ] = "website"
    expectedDecisionVersion: int = Field(default=0, ge=0)
    status: Literal["needs_evidence", "accepted", "declined"]
    result: str = Field(min_length=1, max_length=4000)
    internalNote: str = Field(default="", max_length=4000)


def reject(status, code):
    messages = {
        403: "当前账号无此权限。",
        404: "记录或固定版本不可用。",
        409: "记录已变更，请刷新后重试。",
        410: "反馈已删除。",
        422: "请核对选文、评价和说明。",
    }
    if code == "not_report_body":
        return HTTPException(
            status, {"code": code, "message": "这处来源不能归入正文改进，请保留在网站审核队列。"}
        )
    if code == "no_batch_material":
        return HTTPException(status, {"code": code, "message": "暂无已审核且尚未冻结的正文材料。"})
    if code == "summary_scope_required":
        return HTTPException(
            status,
            {
                "code": code,
                "message": "生成器的摘要指导会同时应用于生成与重新选材。请使用 daily-summary:bound-pair 明确批准这两个阶段。",
            },
        )
    return HTTPException(status, {"code": code, "message": messages[status]})


def guarded(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except FeedbackError as exc:
        raise reject(exc.status, exc.code) from None
    except BatchSourceError as exc:
        raise HTTPException(
            409,
            {
                "code": "batch_source_changed",
                "message": f"反馈 {exc.fid} 的固定原文未通过核验。请恢复原文，或将该条重新归入网站队列。",
                "feedbackId": exc.fid,
            },
        ) from None
    except SourceResolutionError as exc:
        raise reject(404 if exc.code == "source_unavailable" else 422, exc.code) from None


def build_feedback_router(store, resolver, reviewer_ids, *, ai=None):
    router = APIRouter(prefix="/api/feedback/v1")

    def writer(member=Depends(require_member)):
        if member.role not in {"researcher", "maintainer", "admin"}:
            raise reject(403, "read_only")
        return member

    def reviewer(member=Depends(writer)):
        if member.user_id not in reviewer_ids:
            raise reject(403, "reviewer_required")
        return member

    def filters(
        source: str | None = None,
        rating: str | None = None,
        reason: str | None = None,
        status: str | None = None,
        since: date | None = None,
        through: date | None = None,
    ):
        if (since and through and since > through) or through == date.max:
            raise reject(422, "invalid_period")
        return dict(
            source=source,
            rating=rating,
            reason=reason,
            status=status,
            since=since.isoformat() if since else None,
            until=(through + timedelta(days=1)).isoformat() if through else None,
        )

    def page(
        limit: Annotated[int, Query(ge=1, le=100)] = 25, offset: Annotated[int, Query(ge=0)] = 0
    ):
        return dict(limit=limit, offset=offset)

    @router.get("/access")
    def access(member=Depends(require_member)):
        return {"canReview": member.user_id in reviewer_ids and member.role != "viewer"}

    @router.post("/items", status_code=201)
    def create(
        body: Create,
        idempotency_key: Annotated[str, Header(min_length=1, max_length=128)],
        member=Depends(writer),
    ):
        target = body.target.model_dump(include={"dailyReportId", "anchor"})
        return guarded(
            store.create,
            member.user_id,
            idempotency_key,
            target,
            body.highlightText,
            body.rating,
            body.reason,
            body.note,
            resolver,
        )

    @router.get("/receipt")
    def receipt(
        idempotency_key: Annotated[str, Header(min_length=1, max_length=128)],
        member=Depends(require_member),
    ):
        return guarded(store.receipt, member.user_id, idempotency_key)

    @router.get("/items")
    def mine(
        state: Literal["active", "withdrawn"] | None = None,
        member=Depends(require_member),
        selected=Depends(filters),
        pagination=Depends(page),
    ):
        return store.browse(owner=member.user_id, state=state, filters=selected, **pagination)

    @router.get("/items/{fid}")
    def detail(fid: str, member=Depends(require_member)):
        return guarded(store.detail, fid, owner=member.user_id)

    @router.patch("/items/{fid}")
    def edit(fid: str, body: Edit, member=Depends(writer)):
        return guarded(
            store.change,
            member.user_id,
            fid,
            body.expectedRevision,
            "edit",
            rating=body.rating,
            reason=body.reason,
            note=body.note,
            resolver=resolver,
        )

    @router.post("/items/{fid}/withdraw")
    def withdraw(fid: str, body: Revision, member=Depends(writer)):
        return guarded(store.change, member.user_id, fid, body.expectedRevision, "withdraw")

    @router.delete("/items/{fid}", status_code=204)
    def delete(fid: str, expectedRevision: Annotated[int, Query(ge=1)], member=Depends(writer)):
        guarded(store.change, member.user_id, fid, expectedRevision, "delete")

    @router.get("/review/items")
    def queue(member=Depends(reviewer), selected=Depends(filters), pagination=Depends(page)):
        return store.browse(reviewer=True, filters=selected, include_groups=True, **pagination)

    @router.get("/review/stats")
    def stats(member=Depends(reviewer), selected=Depends(filters)):
        return store.browse(reviewer=True, filters=selected, stats=True)

    @router.get("/review/batches")
    def list_batches(member=Depends(reviewer), pagination=Depends(page)):
        return store.list_batches(**pagination)

    @router.put("/review/batches/{batch}")
    def freeze_batch(batch: UUID, member=Depends(reviewer)):
        return guarded(store.freeze_batch, str(batch), resolver)

    @router.get("/review/batches/{batch}")
    def read_batch(batch: UUID, member=Depends(reviewer)):
        return guarded(store.read_batch, str(batch), resolver)

    async def run_ai(request, member, operation, *args, request_key):
        if ai is None:
            raise HTTPException(
                503, {"code": "missing_api_key", "message": "尚未配置反馈评估模型。"}
            )

        def authorize():
            current = reviewer(require_member(request))
            if current.user_id != member.user_id:
                raise reject(403, "reviewer_required")

        try:
            return await operation(
                *args, actor=member.user_id, request_key=request_key, authorize=authorize
            )
        except FeedbackError as exc:
            raise reject(exc.status, exc.code) from None
        except SourceResolutionError as exc:
            raise reject(422, exc.code) from None
        except SiteBudgetError:
            raise HTTPException(
                429, {"code": "site_budget_exhausted", "message": "模型调用额度暂不可用。"}
            ) from None
        except AnswerLLMError as exc:
            raise HTTPException(
                503,
                {"code": exc.code, "message": "未获得可核验的模型建议；没有自动采纳或修改内容。"},
            ) from None

    def current_reviewer(request, expected):
        member = reviewer(require_member(request))
        if member.user_id != expected:
            raise reject(403, "reviewer_required")

    @router.get("/review/batches/{batch}/handoff")
    def batch_handoff(
        batch: UUID,
        request: Request,
        baselineVersion: Annotated[str, Query(pattern="^[a-f0-9]{40}$")],
        member=Depends(reviewer),
    ):
        return guarded(
            feedback_handoff.build,
            store,
            resolver,
            str(batch),
            baselineVersion,
            lambda: current_reviewer(request, member.user_id),
        )

    @router.get("/review/ai-jobs")
    def ai_jobs(
        request: Request,
        state: Literal["queued", "running", "evaluated", "blocked", "invalidated"] | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0, le=1000000)] = 0,
        member=Depends(reviewer),
    ):
        result = guarded(
            feedback_ai_jobs.browse, store, member.user_id, state=state, limit=limit, offset=offset
        )
        current_reviewer(request, member.user_id)
        return result

    @router.get("/review/ai-jobs/{job}")
    def ai_job(job: UUID, request: Request, member=Depends(reviewer)):
        result = guarded(feedback_ai_jobs.detail, store, member.user_id, str(job))
        current_reviewer(request, member.user_id)
        return result

    def improvement_call(request, member, operation, job, *args, **kwargs):
        if ai is None:
            raise HTTPException(
                503, {"code": "model_not_configured", "message": "反馈模型服务尚未配置。"}
            )
        return guarded(
            operation,
            ai,
            member.user_id,
            str(job),
            *args,
            authorize=lambda: current_reviewer(request, member.user_id),
            **kwargs,
        )

    @router.get("/review/ai-jobs/{job}/improvement")
    def read_improvement(job: UUID, request: Request, member=Depends(reviewer)):
        return improvement_call(request, member, feedback_improvements.read, job)

    @router.put("/review/ai-jobs/{job}/improvement")
    def save_improvement(
        job: UUID, body: ImprovementDraft, request: Request, member=Depends(reviewer)
    ):
        return improvement_call(
            request,
            member,
            feedback_improvements.change,
            job,
            body.expectedVersion,
            body.model_dump(exclude={"expectedVersion"}),
        )

    @router.post("/review/ai-jobs/{job}/improvement/approve")
    def approve_improvement(
        job: UUID, body: ImprovementVersion, request: Request, member=Depends(reviewer)
    ):
        return improvement_call(
            request,
            member,
            feedback_improvements.change,
            job,
            body.expectedVersion,
            None,
            approve=True,
        )

    @router.get("/review/ai-jobs/{job}/improvement/export")
    def export_improvement(job: UUID, request: Request, member=Depends(reviewer)):
        return improvement_call(request, member, feedback_improvements.export, job)

    @router.get("/review/ai-jobs/{job}/evaluation")
    def ai_job_evaluation(job: UUID, request: Request, member=Depends(reviewer)):
        if ai is None:
            raise reject(404, "evaluation_not_found")
        return guarded(
            feedback_ai_jobs.evaluation,
            ai,
            member.user_id,
            str(job),
            lambda: current_reviewer(request, member.user_id),
        )

    @router.post("/review/ai-jobs/{job}/reconcile")
    def reconcile_ai_job(job: UUID, body: ReconcileJob, request: Request, member=Depends(reviewer)):
        if ai is None:
            raise reject(404, "evaluation_not_found")
        return guarded(
            feedback_ai_jobs.reconcile,
            ai,
            member.user_id,
            str(job),
            body.expectedState,
            lambda: current_reviewer(request, member.user_id),
        )

    @router.get("/review/ai-evaluation")
    def saved_evaluation(
        request: Request,
        idempotency_key: Annotated[str, Header(min_length=1, max_length=128)],
        member=Depends(reviewer),
    ):
        if ai is None:
            raise reject(404, "evaluation_not_found")

        def authorize():
            current = reviewer(require_member(request))
            if current.user_id != member.user_id:
                raise reject(403, "reviewer_required")

        return guarded(
            ai.read_saved,
            actor=member.user_id,
            request_key=idempotency_key,
            authorize=authorize,
        )

    @router.post("/review/items/{fid}/ai-evaluation")
    async def evaluate_item(
        fid: str,
        body: Revision,
        request: Request,
        expectedDecisionVersion: Annotated[int, Query(ge=0)],
        idempotency_key: Annotated[str, Header(min_length=1, max_length=128)],
        member=Depends(reviewer),
    ):
        return await run_ai(
            request,
            member,
            ai.evaluate_item if ai else None,
            fid,
            body.expectedRevision,
            expectedDecisionVersion,
            request_key=idempotency_key,
        )

    @router.post("/review/batches/{batch}/ai-evaluation")
    async def evaluate_batch(
        batch: UUID,
        request: Request,
        idempotency_key: Annotated[str, Header(min_length=1, max_length=128)],
        member=Depends(reviewer),
    ):
        return await run_ai(
            request,
            member,
            ai.evaluate_batch if ai else None,
            str(batch),
            request_key=idempotency_key,
        )

    @router.get("/review/items/{fid}")
    def review_detail(fid: str, member=Depends(reviewer)):
        return guarded(store.detail, fid, reviewer=True)

    @router.post("/review/items/{fid}/decisions")
    def assess(fid: str, body: Decision, member=Depends(reviewer)):
        guarded(
            store.assess,
            member.user_id,
            fid,
            body.expectedRevision,
            body.status,
            body.result,
            body.internalNote,
            body.expectedDecisionVersion,
            body.category,
            resolver,
        )
        return {"id": fid, "revision": body.expectedRevision, "assessment": body.status}

    return router
