from uuid import UUID

from sqlalchemy import and_, desc, false, func, nulls_last, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import noload

from core.models import Application, AuditEvent, Candidate, Job, Score
from core.schemas import ShortlistRules

RESUME_STAGE = "initial"
CALL_STAGE = "post_call"

QUALIFIED_STAGE = "qualified"
ADVANCEABLE_FROM = frozenset({"shortlisted"})
MAX_RANKED = 1000

# Applications created only to back a recruiter's own "test the AI agent" run (see
# services/api/routes/test_calls.py). They are not real candidates and must never appear in a
# recruiter-facing ranking or candidate list.
SELF_TEST_STAGE = "self_test"


def _latest(org_id: UUID, stage: str, name: str):
    return (
        select(Score.application_id.label("application_id"), Score.breakdown.label("breakdown"))
        .where(Score.org_id == org_id, Score.stage == stage)
        .distinct(Score.application_id)
        .order_by(Score.application_id, Score.created_at.desc(), Score.id.desc())
        .subquery(name)
    )


def _qualifies_expr(rules: ShortlistRules, rank_col, overall_col):
    """Mirrors qualifies() above, but as a SQL predicate over the ranked subquery's
    rank/overall columns instead of plain Python values."""
    checks = []
    if rules.top_k is not None:
        checks.append(rank_col <= rules.top_k)
    if rules.min_score is not None:
        checks.append(and_(overall_col.isnot(None), overall_col >= rules.min_score))
    if not checks:
        return false()
    return and_(*checks) if rules.combine == "all" else or_(*checks)


def ranked_select(
    org_id: UUID,
    job_id: UUID,
    *,
    q: str | None = None,
    stage: str | None = None,
    qualifies_filter: bool | None = None,
    rules: ShortlistRules | None = None,
):
    """Build the ranked, paginated candidate query for a job.

    q, stage and qualifies_filter are applied as real SQL filters against the full
    ranked set (not just the page being returned), so pagination stays correct.
    qualifies_filter requires rules (the job's ShortlistRules) to know what counts
    as qualifying.
    """
    resume = _latest(org_id, RESUME_STAGE, "resume_score")
    call = _latest(org_id, CALL_STAGE, "call_score")
    resume_overall = resume.c.breakdown["overall"].as_float()
    call_overall = call.c.breakdown["overall"].as_float()
    ranking = func.coalesce(call_overall, resume_overall)
    order = [nulls_last(desc(ranking)), Application.created_at.asc(), Application.id.asc()]

    base = (
        select(
            Application.id.label("application_id"),
            resume_overall.label("resume_score"),
            call_overall.label("call_score"),
            ranking.label("overall"),
            func.row_number().over(order_by=order).label("rank"),
        )
        .outerjoin(resume, resume.c.application_id == Application.id)
        .outerjoin(call, call.c.application_id == Application.id)
        .where(
            Application.org_id == org_id,
            Application.job_id == job_id,
            Application.stage != SELF_TEST_STAGE,
        )
    )

    if stage:
        base = base.where(Application.stage == stage)
    if q:
        name = Candidate.first_name.concat(" ").concat(Candidate.last_name)
        base = base.join(Candidate, Candidate.id == Application.candidate_id).where(
            or_(name.ilike(f"%{q}%"), Candidate.email.ilike(f"%{q}%"))
        )

    # row_number() can't be referenced in the WHERE of the query that defines it, so
    # the qualifies_filter predicate (and any filter touching "rank") is applied in an
    # outer query over this one, joined back to the real Application entity so callers
    # still get fully-loaded Application objects (candidate/job eager-loaded) back.
    ranked = base.subquery("ranked")

    outer = (
        select(
            Application,
            ranked.c.resume_score,
            ranked.c.call_score,
            ranked.c.overall,
            ranked.c.rank,
        )
        .join(ranked, ranked.c.application_id == Application.id)
        .order_by(ranked.c.rank)
    )

    if qualifies_filter is not None:
        if rules is None:
            raise ValueError("rules is required when qualifies_filter is set")
        expr = _qualifies_expr(rules, ranked.c.rank, ranked.c.overall)
        outer = outer.where(expr if qualifies_filter else ~expr)

    return outer


def rules_of(job: Job) -> ShortlistRules:
    return ShortlistRules.model_validate(job.shortlist_rules or {})


def qualifies(rules: ShortlistRules, rank: int, overall: float | None) -> bool:
    checks = []
    if rules.top_k is not None:
        checks.append(rank <= rules.top_k)
    if rules.min_score is not None:
        checks.append(overall is not None and overall >= rules.min_score)
    if not checks:
        return False
    return all(checks) if rules.combine == "all" else any(checks)


async def apply_rules(
    session: AsyncSession, job: Job, actor_user_id: UUID | None = None
) -> list[UUID]:
    rules = rules_of(job)
    if not rules.auto_advance or (rules.top_k is None and rules.min_score is None):
        return []

    rows = (
        await session.execute(ranked_select(job.org_id, job.id).limit(MAX_RANKED))
    ).all()
    winners = [
        application.id
        for application, _resume, _call, overall, rank in rows
        if qualifies(rules, rank, overall)
    ]
    if not winners:
        return []

    locked = (
        await session.scalars(
            select(Application)
            .options(noload(Application.candidate), noload(Application.job))
            .where(
                Application.org_id == job.org_id,
                Application.id.in_(winners),
                Application.stage.in_(ADVANCEABLE_FROM),
            )
            .with_for_update()
        )
    ).all()

    for application in locked:
        session.add(
            AuditEvent(
                org_id=job.org_id,
                actor_user_id=actor_user_id,
                entity_type="application",
                entity_id=application.id,
                event_type="stage_advanced",
                payload={
                    "from": application.stage,
                    "to": QUALIFIED_STAGE,
                    "rules": rules.model_dump(exclude_none=True),
                },
            )
        )
        application.stage = QUALIFIED_STAGE

    return [application.id for application in locked]
