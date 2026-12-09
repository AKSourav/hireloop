from sqlalchemy import select
from test_read_api import (  # noqa: F401
    PDF_BYTES,
    auth_header,
    client,
    extraction,
    make_member,
)

from core.models import Resume
from core.resumes import EXTRACTING, FAILED, READY


async def uploaded(client, session, org_id, job_id, sub) -> Resume:
    response = await client.post(
        f"/tenants/{org_id}/candidates/resumes",
        data={"job_id": str(job_id)},
        files=[("files", ("cv.pdf", PDF_BYTES, "application/pdf"))],
        headers=auth_header(sub),
    )
    resume_id = response.json()["resumes"][0]["resume_id"]
    return await session.scalar(select(Resume).where(Resume.id == resume_id))


async def test_a_failed_resume_is_read_again(client, session, two_tenants, extraction):
    sub = await make_member(session, two_tenants["org_a"], "recruiter")
    resume = await uploaded(client, session, two_tenants["org_a"], two_tenants["job_a"], sub)
    resume.status = FAILED
    resume.error_detail = "resume extraction failed: Error code: 402 - in_flight_budget_exhausted"
    await session.flush()
    started_before = len(extraction.started)

    response = await client.post(
        f"/tenants/{two_tenants['org_a']}/resumes/{resume.id}/retry", headers=auth_header(sub)
    )

    assert response.status_code == 202
    assert response.json()["status"] == EXTRACTING
    await session.refresh(resume)
    assert resume.status == EXTRACTING
    assert resume.error_detail is None
    assert len(extraction.started) == started_before + 1


async def test_only_a_failed_resume_can_be_retried(client, session, two_tenants, extraction):
    sub = await make_member(session, two_tenants["org_a"], "recruiter")
    resume = await uploaded(client, session, two_tenants["org_a"], two_tenants["job_a"], sub)
    for status in (EXTRACTING, READY):
        resume.status = status
        await session.flush()

        response = await client.post(
            f"/tenants/{two_tenants['org_a']}/resumes/{resume.id}/retry", headers=auth_header(sub)
        )

        assert response.status_code == 409


async def test_a_viewer_cannot_retry(client, session, two_tenants, extraction):
    recruiter = await make_member(session, two_tenants["org_a"], "recruiter")
    viewer = await make_member(session, two_tenants["org_a"], "viewer")
    resume = await uploaded(client, session, two_tenants["org_a"], two_tenants["job_a"], recruiter)
    resume.status = FAILED
    await session.flush()

    response = await client.post(
        f"/tenants/{two_tenants['org_a']}/resumes/{resume.id}/retry", headers=auth_header(viewer)
    )

    assert response.status_code == 403


async def test_another_tenants_resume_is_not_found(client, session, two_tenants, extraction):
    owner_a = await make_member(session, two_tenants["org_a"], "recruiter")
    admin_b = await make_member(session, two_tenants["org_b"], "admin")
    resume = await uploaded(client, session, two_tenants["org_a"], two_tenants["job_a"], owner_a)
    resume.status = FAILED
    await session.flush()
    started_before = len(extraction.started)

    response = await client.post(
        f"/tenants/{two_tenants['org_b']}/resumes/{resume.id}/retry", headers=auth_header(admin_b)
    )

    assert response.status_code == 404
    assert len(extraction.started) == started_before
    await session.refresh(resume)
    assert resume.status == FAILED


async def test_a_raw_provider_error_is_shown_in_plain_language(client, session, two_tenants, extraction):
    sub = await make_member(session, two_tenants["org_a"], "recruiter")
    resume = await uploaded(client, session, two_tenants["org_a"], two_tenants["job_a"], sub)
    resume.status = FAILED
    resume.error_detail = (
        "resume extraction failed: APIStatusError: Error code: 402 - {'error': {'message': "
        "'This request would exceed your available credits', 'code': 402}}"
    )
    await session.flush()

    rows = (
        await client.get(
            f"/tenants/{two_tenants['org_a']}/jobs/{two_tenants['job_a']}/resumes", headers=auth_header(sub)
        )
    ).json()

    (row,) = [r for r in rows if r["resume_id"] == str(resume.id)]
    assert row["error_detail"].startswith("The AI provider is out of credit")
    assert "402" not in row["error_detail"]
