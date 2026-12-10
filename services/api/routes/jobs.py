from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.cohort_summarizer import summarize_cohort
from core.db import get_session
from core.job_drafter import draft_job
from core.llm import provider_detail
from core.models import Application, AuditEvent, Job, Organization, ProviderProfile
from core.permissions import Permission
from core.providers import ProviderNotConfigured, account_id_for_org, resolve_default_llm
from core.resumes import READY, current_resume
from core.schemas import CohortNote, QuestionPlan, Rubric, ShortlistRules
from core.shortlist import apply_rules, qualifies, ranked_select, rules_of
from services.api.authz import TenantContext, require
from services.api.routes.tenant import ApplicationOut

router = APIRouter(prefix="/tenants/{org_id}", tags=["jobs"])


class JobRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    rubric: Rubric
    question_plan: QuestionPlan
    provider_profile_id: UUID | None = None


class JobOut(BaseModel):
    job_id: UUID
    title: str
    provider_profile_id: UUID | None = None
    created_at: datetime


class JobDetailOut(JobOut):
    rubric: list
    question_plan: dict


async def _valid_profile_id(
    session: AsyncSession, org_id: UUID, profile_id: UUID | None
) -> UUID | None:
    if profile_id is None:
        return None
    organization = await session.get(Organization, org_id)
    if organization is None:
        raise HTTPException(status_code=404, detail="not found")
    found = await session.scalar(
        select(ProviderProfile.id).where(
            ProviderProfile.id == profile_id, ProviderProfile.account_id == organization.account_id
        )
    )
    if found is None:
        raise HTTPException(status_code=404, detail="provider profile not found")
    return profile_id


class JobDraftRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=20000)


class JobDraftOut(BaseModel):
    title: str
    rubric: Rubric
    question_plan: QuestionPlan


@router.post("/jobs", response_model=JobOut, status_code=201)
async def create_job(
    body: JobRequest,
    context: TenantContext = Depends(require(Permission.JOB_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> JobOut:
    provider_profile_id = await _valid_profile_id(session, context.org_id, body.provider_profile_id)
    job = Job(
        org_id=context.org_id,
        title=body.title,
        rubric=body.rubric.model_dump(mode="json"),
        question_plan=body.question_plan.model_dump(mode="json"),
        provider_profile_id=provider_profile_id,
    )
    session.add(job)
    await session.commit()
    await session.refresh(job)

    return JobOut(job_id=job.id, title=job.title, provider_profile_id=job.provider_profile_id, created_at=job.created_at)


@router.get("/jobs", response_model=list[JobOut])
async def list_jobs(
    context: TenantContext = Depends(require(Permission.JOB_READ)),
    session: AsyncSession = Depends(get_session),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[JobOut]:
    jobs = (
        await session.scalars(
            select(Job)
            .where(Job.org_id == context.org_id)
            .order_by(Job.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()

    return [
        JobOut(job_id=job.id, title=job.title, provider_profile_id=job.provider_profile_id, created_at=job.created_at)
        for job in jobs
    ]


@router.post("/jobs/drafts", response_model=JobDraftOut)
async def draft_a_job(
    body: JobDraftRequest,
    context: TenantContext = Depends(require(Permission.JOB_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> JobDraftOut:
    try:
        account_id = await account_id_for_org(session, context.org_id)
        llm = await resolve_default_llm(session, account_id)
    except ProviderNotConfigured:
        raise HTTPException(
            status_code=503,
            detail="AI drafting is not configured — set a default provider profile for this account",
        )

    try:
        draft = await draft_job(body.title, body.description, llm)
    except Exception as exc:
        raise HTTPException(
            status_code=502, detail=provider_detail(exc, "job drafting failed")
        ) from exc

    return JobDraftOut(
        title=draft.title, rubric=draft.rubric, question_plan=draft.question_plan
    )


@router.get("/jobs/{job_id}", response_model=JobDetailOut)
async def get_job(
    job_id: UUID,
    context: TenantContext = Depends(require(Permission.JOB_READ)),
    session: AsyncSession = Depends(get_session),
) -> JobDetailOut:
    job = await session.scalar(
        select(Job).where(Job.id == job_id, Job.org_id == context.org_id)
    )
    if job is None:
        raise HTTPException(status_code=404, detail="not found")

    return JobDetailOut(
        job_id=job.id,
        title=job.title,
        provider_profile_id=job.provider_profile_id,
        created_at=job.created_at,
        rubric=job.rubric,
        question_plan=job.question_plan,
    )


@router.put("/jobs/{job_id}", response_model=JobDetailOut)
async def update_job(
    job_id: UUID,
    body: JobRequest,
    context: TenantContext = Depends(require(Permission.JOB_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> JobDetailOut:
    job = await _job_in_org(session, context.org_id, job_id)

    job.title = body.title
    job.rubric = body.rubric.model_dump(mode="json")
    job.question_plan = body.question_plan.model_dump(mode="json")
    await session.commit()
    await session.refresh(job)

    return JobDetailOut(
        job_id=job.id,
        title=job.title,
        provider_profile_id=job.provider_profile_id,
        created_at=job.created_at,
        rubric=job.rubric,
        question_plan=job.question_plan,
    )


class JobCandidateOut(ApplicationOut):
    resume_score: float | None
    call_score: float | None
    rank: int
    qualifies: bool


class JobRulesOut(BaseModel):
    job_id: UUID
    rules: ShortlistRules
    advanced: int = 0


class JobRulesRequest(BaseModel):
    rules: ShortlistRules = ShortlistRules()


async def _job_in_org(session: AsyncSession, org_id: UUID, job_id: UUID) -> Job:
    job = await session.scalar(select(Job).where(Job.id == job_id, Job.org_id == org_id))
    if job is None:
        raise HTTPException(status_code=404, detail="not found")
    return job


@router.get("/jobs/{job_id}/candidates", response_model=list[JobCandidateOut])
async def list_job_candidates(
    job_id: UUID,
    context: TenantContext = Depends(require(Permission.SCORE_READ)),
    session: AsyncSession = Depends(get_session),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    q: str | None = Query(default=None, max_length=200),
    stage: str | None = Query(default=None, max_length=50),
    qualifies_filter: bool | None = Query(default=None, alias="qualifies"),
) -> list[JobCandidateOut]:
    job = await _job_in_org(session, context.org_id, job_id)
    rules = rules_of(job)

    rows = (
        await session.execute(
            ranked_select(
                context.org_id,
                job.id,
                q=q,
                stage=stage,
                qualifies_filter=qualifies_filter,
                rules=rules,
            )
            .limit(limit)
            .offset(offset)
        )
    ).all()

    return [
        JobCandidateOut(
            application_id=application.id,
            candidate_id=application.candidate_id,
            candidate_name=f"{application.candidate.first_name} {application.candidate.last_name}",
            candidate_email=application.candidate.email,
            job_id=application.job_id,
            job_title=application.job.title,
            stage=application.stage,
            overall_score=overall,
            created_at=application.created_at,
            resume_score=resume_score,
            call_score=call_score,
            rank=rank,
            qualifies=qualifies(rules, rank, overall),
        )
        for application, resume_score, call_score, overall, rank in rows
    ]


@router.get("/jobs/{job_id}/shortlist-rules", response_model=JobRulesOut)
async def read_shortlist_rules(
    job_id: UUID,
    context: TenantContext = Depends(require(Permission.JOB_READ)),
    session: AsyncSession = Depends(get_session),
) -> JobRulesOut:
    job = await _job_in_org(session, context.org_id, job_id)
    return JobRulesOut(job_id=job.id, rules=rules_of(job))


@router.put("/jobs/{job_id}/shortlist-rules", response_model=JobRulesOut)
async def write_shortlist_rules(
    job_id: UUID,
    body: JobRulesRequest,
    context: TenantContext = Depends(require(Permission.JOB_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> JobRulesOut:
    job = await _job_in_org(session, context.org_id, job_id)

    job.shortlist_rules = body.rules.model_dump(mode="json", exclude_none=True)
    session.add(
        AuditEvent(
            org_id=context.org_id,
            actor_user_id=context.user.id,
            entity_type="job",
            entity_id=job.id,
            event_type="shortlist_rules_updated",
            payload=job.shortlist_rules,
        )
    )
    await session.flush()
    advanced = await apply_rules(session, job, context.user.id)
    await session.commit()

    return JobRulesOut(job_id=job.id, rules=body.rules, advanced=len(advanced))


MAX_COHORT = 10


class CandidateSummaryRequest(BaseModel):
    application_ids: list[UUID] = Field(min_length=2, max_length=MAX_COHORT)


class CandidateSummaryOut(BaseModel):
    summary: str
    candidates: list[CohortNote]
    recommendation: str


@router.post("/jobs/{job_id}/candidate-summary", response_model=CandidateSummaryOut)
async def summarize_candidates(
    job_id: UUID,
    body: CandidateSummaryRequest,
    context: TenantContext = Depends(require(Permission.CANDIDATE_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> CandidateSummaryOut:
    job = await _job_in_org(session, context.org_id, job_id)

    applications = (
        await session.scalars(
            select(Application).where(
                Application.org_id == context.org_id,
                Application.job_id == job.id,
                Application.id.in_(body.application_ids),
            )
        )
    ).all()
    if len(applications) != len(set(body.application_ids)):
        raise HTTPException(
            status_code=404, detail="one or more applications are not on this job"
        )

    cohort: list[tuple[str, str]] = []
    missing: list[str] = []
    for application in applications:
        candidate = application.candidate
        name = f"{candidate.first_name} {candidate.last_name}".strip()
        resume = await current_resume(session, context.org_id, candidate.id)
        if resume is None or resume.status != READY or not resume.text:
            missing.append(name)
            continue
        cohort.append((name, resume.text))

    if missing:
        raise HTTPException(
            status_code=409,
            detail=f"no extracted resume yet for: {', '.join(sorted(missing))}",
        )

    try:
        account_id = await account_id_for_org(session, context.org_id)
        llm = await resolve_default_llm(session, account_id)
    except ProviderNotConfigured:
        raise HTTPException(
            status_code=503,
            detail="AI summaries are not configured — set a default provider profile for this account",
        )

    try:
        summary, usage = await summarize_cohort(job.title, job.rubric, cohort, llm)
    except Exception as exc:
        raise HTTPException(
            status_code=502, detail=provider_detail(exc, "candidate summary failed")
        ) from exc

    session.add(
        AuditEvent(
            org_id=context.org_id,
            actor_user_id=context.user.id,
            entity_type="job",
            entity_id=job.id,
            event_type="candidate_summary_generated",
            payload={
                "application_ids": [str(a.id) for a in applications],
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
            },
        )
    )
    await session.commit()

    return CandidateSummaryOut(
        summary=summary.summary,
        candidates=summary.candidates,
        recommendation=summary.recommendation,
    )

class JobProviderProfileRequest(BaseModel):
    provider_profile_id: UUID | None = None


class JobProviderProfileOut(BaseModel):
    job_id: UUID
    provider_profile_id: UUID | None = None


@router.get("/jobs/{job_id}/provider-profile", response_model=JobProviderProfileOut)
async def get_job_provider_profile(
    job_id: UUID,
    context: TenantContext = Depends(require(Permission.JOB_READ)),
    session: AsyncSession = Depends(get_session),
) -> JobProviderProfileOut:
    job = await _job_in_org(session, context.org_id, job_id)
    return JobProviderProfileOut(job_id=job.id, provider_profile_id=job.provider_profile_id)


@router.put("/jobs/{job_id}/provider-profile", response_model=JobProviderProfileOut)
async def set_job_provider_profile(
    job_id: UUID,
    body: JobProviderProfileRequest,
    context: TenantContext = Depends(require(Permission.JOB_WRITE)),
    session: AsyncSession = Depends(get_session),
) -> JobProviderProfileOut:
    job = await _job_in_org(session, context.org_id, job_id)
    job.provider_profile_id = await _valid_profile_id(session, context.org_id, body.provider_profile_id)

    session.add(
        AuditEvent(
            org_id=context.org_id,
            actor_user_id=context.user.id,
            entity_type="job",
            entity_id=job.id,
            event_type="provider_profile_selected",
            payload={
                "provider_profile_id": str(job.provider_profile_id) if job.provider_profile_id else None
            },
        )
    )
    await session.commit()

    return JobProviderProfileOut(job_id=job.id, provider_profile_id=job.provider_profile_id)
