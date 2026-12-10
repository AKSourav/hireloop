import importlib
import uuid

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.db import get_session
from core.models import Account, AccountOwner, Job, Membership, Organization, ProviderProfile, User
from core.secrets import decrypt_secret
from core.settings import get_settings
from services.api import auth

HOSTILE_URLS = [
    "http://169.254.169.254/latest/meta-data/",
    "https://127.0.0.1/v1",
    "https://localhost/v1",
    "https://keycloak/v1",
    "https://0x7f.0.0.1/v1",
    "file:///etc/passwd",
    "https://user:pass@gw.example.com/v1",
]


@pytest.fixture(autouse=True)
def provider_env(monkeypatch):
    monkeypatch.setenv("PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("DEV_ROUTES_ENABLED", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
async def client(monkeypatch, session: AsyncSession):
    monkeypatch.setenv("INTERNAL_API_TOKEN", "tok")
    monkeypatch.setattr(
        auth, "decode_token", lambda token: {"sub": token, "email": f"{token}@acme.test"}
    )
    get_settings.cache_clear()

    import services.api.main as api_main

    app = importlib.reload(api_main).app
    app.dependency_overrides[get_session] = lambda: session

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c

    app.dependency_overrides.clear()
    get_settings.cache_clear()


async def member(session: AsyncSession, org_id, role: str) -> User:
    user = User(id=uuid.uuid4(), keycloak_sub=str(uuid.uuid4()), email=f"{uuid.uuid4()}@acme.test")
    session.add(user)
    await session.flush()
    session.add(Membership(id=uuid.uuid4(), user_id=user.id, org_id=org_id, role=role))
    if role == "owner":
        organization = await session.get(Organization, org_id)
        assert organization is not None
        session.add(
            AccountOwner(id=uuid.uuid4(), account_id=organization.account_id, user_id=user.id)
        )
    await session.flush()
    return user


def header(user: User) -> dict:
    return {"Authorization": f"Bearer {user.keycloak_sub}"}


def base(two_tenants) -> str:
    return f"/accounts/{two_tenants['account']}"


def full_slots(prefix_key: str = "key") -> dict:
    return {
        "stt": {"provider": "deepgram", "model": "nova-3", "api_key": f"{prefix_key}-stt"},
        "tts": {"provider": "cartesia", "voice_id": "British Lady", "api_key": f"{prefix_key}-tts"},
        "llm_call": {"provider": "openai", "model": "gpt-4o-mini", "api_key": f"{prefix_key}-llm-call"},
        "llm_summary": {"provider": "openai", "model": "gpt-4o", "api_key": f"{prefix_key}-llm-summary"},
    }


async def make_profile(client, two_tenants, owner, name: str = "Primary", **overrides):
    body = {"name": name, "is_default": False, **full_slots(), **overrides}
    return await client.post(f"{base(two_tenants)}/provider-profiles", headers=header(owner), json=body)


async def test_an_owner_can_create_a_profile(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")

    created = await make_profile(client, two_tenants, owner, "Primary")

    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "Primary"
    assert body["stt"]["provider"] == "deepgram"
    assert body["stt"]["has_api_key"] is True
    assert body["llm_summary"]["model"] == "gpt-4o"
    assert "key-stt" not in created.text
    assert '"api_key":' not in created.text

    row = await session.scalar(select(ProviderProfile).where(ProviderProfile.id == uuid.UUID(body["profile_id"])))
    assert row is not None
    assert decrypt_secret(row.stt_api_key_ciphertext) == "key-stt"


async def test_a_duplicate_name_is_refused(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")
    await make_profile(client, two_tenants, owner, "Primary")

    again = await make_profile(client, two_tenants, owner, "Primary")

    assert again.status_code == 409


async def test_listing_returns_every_profile_for_the_account(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")
    await make_profile(client, two_tenants, owner, "Primary")
    await make_profile(client, two_tenants, owner, "Backup")

    listed = await client.get(f"{base(two_tenants)}/provider-profiles", headers=header(owner))

    assert listed.status_code == 200
    assert {p["name"] for p in listed.json()} == {"Primary", "Backup"}


async def test_an_unconfigured_slot_reports_not_set(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")
    created = await client.post(
        f"{base(two_tenants)}/provider-profiles",
        headers=header(owner),
        json={"name": "Sparse"},
    )

    assert created.status_code == 201
    assert created.json()["stt"]["provider"] is None
    assert created.json()["stt"]["has_api_key"] is False


async def test_getting_a_profile_from_another_account_is_404(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")
    other_owner = await member(session, two_tenants["other_org"], "owner")
    theirs = await client.post(
        f"/accounts/{two_tenants['other_account']}/provider-profiles",
        headers=header(other_owner),
        json={"name": "Theirs", **full_slots()},
    )
    assert theirs.status_code == 201

    response = await client.get(
        f"{base(two_tenants)}/provider-profiles/{theirs.json()['profile_id']}", headers=header(owner)
    )

    assert response.status_code == 404


async def test_updating_without_a_new_api_key_keeps_the_existing_one(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")
    created = await make_profile(client, two_tenants, owner, "Primary")
    profile_id = created.json()["profile_id"]

    body = {"name": "Primary", "is_default": False, **full_slots()}
    body["stt"]["api_key"] = None

    updated = await client.put(
        f"{base(two_tenants)}/provider-profiles/{profile_id}", headers=header(owner), json=body
    )

    assert updated.status_code == 200
    assert updated.json()["stt"]["has_api_key"] is True
    row = await session.scalar(select(ProviderProfile).where(ProviderProfile.id == uuid.UUID(profile_id)))
    assert row is not None
    assert decrypt_secret(row.stt_api_key_ciphertext) == "key-stt"


async def test_updating_with_a_new_api_key_rotates_it(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")
    created = await make_profile(client, two_tenants, owner, "Primary")
    profile_id = created.json()["profile_id"]

    body = {"name": "Primary", "is_default": False, **full_slots(prefix_key="rotated")}

    updated = await client.put(
        f"{base(two_tenants)}/provider-profiles/{profile_id}", headers=header(owner), json=body
    )

    assert updated.status_code == 200
    row = await session.scalar(select(ProviderProfile).where(ProviderProfile.id == uuid.UUID(profile_id)))
    assert row is not None
    assert decrypt_secret(row.stt_api_key_ciphertext) == "rotated-stt"


async def test_creating_with_is_default_clears_any_existing_default(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")
    first = await make_profile(client, two_tenants, owner, "Primary", is_default=True)
    second = await make_profile(client, two_tenants, owner, "Backup", is_default=True)

    listed = (await client.get(f"{base(two_tenants)}/provider-profiles", headers=header(owner))).json()
    by_name = {p["name"]: p for p in listed}

    assert by_name["Primary"]["is_default"] is False
    assert by_name["Backup"]["is_default"] is True
    assert first.json()["profile_id"] != second.json()["profile_id"]


async def test_setting_a_profile_as_default_clears_the_previous_default(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")
    first = await make_profile(client, two_tenants, owner, "Primary", is_default=True)
    second = await make_profile(client, two_tenants, owner, "Backup")

    made_default = await client.post(
        f"{base(two_tenants)}/provider-profiles/{second.json()['profile_id']}/default",
        headers=header(owner),
    )
    first_now = await client.get(
        f"{base(two_tenants)}/provider-profiles/{first.json()['profile_id']}", headers=header(owner)
    )

    assert made_default.status_code == 200
    assert made_default.json()["is_default"] is True
    assert first_now.json()["is_default"] is False


async def test_deleting_an_unreferenced_profile_succeeds(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")
    created = await make_profile(client, two_tenants, owner, "Primary")

    removed = await client.delete(
        f"{base(two_tenants)}/provider-profiles/{created.json()['profile_id']}", headers=header(owner)
    )

    assert removed.status_code == 204
    assert (
        await session.scalar(
            select(ProviderProfile).where(ProviderProfile.id == uuid.UUID(created.json()["profile_id"]))
        )
    ) is None


async def test_deleting_a_profile_referenced_by_a_job_is_refused(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")
    created = await make_profile(client, two_tenants, owner, "Primary")
    profile_id = uuid.UUID(created.json()["profile_id"])

    job = await session.get(Job, two_tenants["job_a"])
    assert job is not None
    job.provider_profile_id = profile_id
    await session.flush()

    refused = await client.delete(
        f"{base(two_tenants)}/provider-profiles/{profile_id}", headers=header(owner)
    )

    assert refused.status_code == 409
    assert job.title in refused.text


@pytest.mark.parametrize("url", HOSTILE_URLS)
async def test_a_hostile_base_url_is_rejected(client, session, two_tenants, url):
    owner = await member(session, two_tenants["org_a"], "owner")
    body = {"name": "Primary", **full_slots()}
    body["llm_call"]["base_url"] = url

    response = await client.post(
        f"{base(two_tenants)}/provider-profiles", headers=header(owner), json=body
    )

    assert response.status_code == 422


async def test_a_normal_gateway_url_is_accepted(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")
    body = {"name": "Primary", **full_slots()}
    body["llm_call"]["base_url"] = "https://openrouter.ai/api/v1"

    response = await client.post(
        f"{base(two_tenants)}/provider-profiles", headers=header(owner), json=body
    )

    assert response.status_code == 201


async def test_a_non_owner_is_refused(client, session, two_tenants):
    admin = await member(session, two_tenants["org_a"], "admin")
    recruiter = await member(session, two_tenants["org_a"], "recruiter")

    assert (
        await client.get(f"{base(two_tenants)}/provider-profiles", headers=header(admin))
    ).status_code == 403
    assert (
        await client.get(f"{base(two_tenants)}/provider-profiles", headers=header(recruiter))
    ).status_code == 404


async def test_the_catalogue_is_served(client, session, two_tenants):
    owner = await member(session, two_tenants["org_a"], "owner")

    response = await client.get("/provider-catalogue", headers=header(owner))

    assert response.status_code == 200
    assert set(response.json()) == {"stt", "tts", "llm_call", "llm_summary"}
    assert "nova-3" in response.json()["stt"]["deepgram"]["options"]


async def test_an_account_with_no_organizations_is_still_administrable(client, session, two_tenants):
    user = User(id=uuid.uuid4(), keycloak_sub=str(uuid.uuid4()), email=f"{uuid.uuid4()}@acme.test")
    session.add(user)
    await session.flush()

    account = Account(id=uuid.uuid4(), name=f"Empty {uuid.uuid4()}")
    session.add(account)
    await session.flush()
    session.add(AccountOwner(id=uuid.uuid4(), account_id=account.id, user_id=user.id))
    await session.flush()

    created = await client.post(
        f"/accounts/{account.id}/provider-profiles",
        headers=header(user),
        json={"name": "Primary", **full_slots()},
    )
    listed = await client.get(f"/accounts/{account.id}/provider-profiles", headers=header(user))

    assert created.status_code == 201
    assert listed.status_code == 200
    assert len(listed.json()) == 1
