import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncSession

from core.models import Job, ProviderProfile
from core.providers import ProviderNotConfigured, resolve_default_llm, resolve_default_profile, resolve_providers_for_job
from core.secrets import SecretDecryptionError, encrypt_secret
from core.settings import get_settings


@pytest.fixture(autouse=True)
def provider_env(monkeypatch):
    monkeypatch.setenv("PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def full_profile(account_id, *, name: str = "Primary", is_default: bool = False) -> ProviderProfile:
    return ProviderProfile(
        id=uuid.uuid4(),
        account_id=account_id,
        name=name,
        is_default=is_default,
        stt_provider="deepgram",
        stt_model="nova-3",
        stt_api_key_ciphertext=encrypt_secret("stt-key"),
        tts_provider="cartesia",
        tts_voice_id="British Lady",
        tts_api_key_ciphertext=encrypt_secret("tts-key"),
        llm_call_provider="openai",
        llm_call_model="gpt-4o-mini",
        llm_call_api_key_ciphertext=encrypt_secret("llm-call-key"),
        llm_summary_provider="openai",
        llm_summary_model="gpt-4o",
        llm_summary_api_key_ciphertext=encrypt_secret("llm-summary-key"),
    )


async def job_a(session: AsyncSession, two_tenants) -> Job:
    job = await session.get(Job, two_tenants["job_a"])
    assert job is not None
    return job


async def test_a_job_with_no_profile_selected_fails_closed(session, two_tenants):
    job = await job_a(session, two_tenants)

    with pytest.raises(ProviderNotConfigured):
        await resolve_providers_for_job(session, job)


async def test_a_fully_configured_profile_resolves_every_slot(session, two_tenants):
    profile = full_profile(two_tenants["account"])
    session.add(profile)
    job = await job_a(session, two_tenants)
    job.provider_profile_id = profile.id
    await session.flush()

    resolved = await resolve_providers_for_job(session, job)

    assert resolved.stt.provider == "deepgram"
    assert resolved.stt.model == "nova-3"
    assert resolved.stt.api_key == "stt-key"
    assert resolved.tts.provider == "cartesia"
    assert resolved.tts.voice_id == "British Lady"
    assert resolved.tts.api_key == "tts-key"
    assert resolved.llm_call.model == "gpt-4o-mini"
    assert resolved.llm_call.api_key == "llm-call-key"
    assert resolved.llm_summary.model == "gpt-4o"
    assert resolved.llm_summary.api_key == "llm-summary-key"


async def test_a_profile_missing_a_slots_provider_fails_closed(session, two_tenants):
    profile = full_profile(two_tenants["account"])
    profile.llm_summary_provider = None
    session.add(profile)
    job = await job_a(session, two_tenants)
    job.provider_profile_id = profile.id
    await session.flush()

    with pytest.raises(ProviderNotConfigured):
        await resolve_providers_for_job(session, job)


async def test_a_profile_missing_a_slots_api_key_fails_closed(session, two_tenants):
    profile = full_profile(two_tenants["account"])
    profile.stt_api_key_ciphertext = None
    session.add(profile)
    job = await job_a(session, two_tenants)
    job.provider_profile_id = profile.id
    await session.flush()

    with pytest.raises(ProviderNotConfigured):
        await resolve_providers_for_job(session, job)


async def test_an_unsupported_provider_is_rejected(session, two_tenants):
    profile = full_profile(two_tenants["account"])
    profile.tts_provider = "nope"
    session.add(profile)
    job = await job_a(session, two_tenants)
    job.provider_profile_id = profile.id
    await session.flush()

    with pytest.raises(ProviderNotConfigured):
        await resolve_providers_for_job(session, job)


async def test_an_undecryptable_api_key_fails_closed(session, two_tenants, monkeypatch):
    profile = full_profile(two_tenants["account"])
    session.add(profile)
    job = await job_a(session, two_tenants)
    job.provider_profile_id = profile.id
    await session.flush()

    monkeypatch.setenv("PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()

    with pytest.raises(SecretDecryptionError):
        await resolve_providers_for_job(session, job)


async def test_resolve_default_profile_returns_the_accounts_default(session, two_tenants):
    other = full_profile(two_tenants["account"], name="Backup", is_default=False)
    default = full_profile(two_tenants["account"], name="Primary", is_default=True)
    session.add_all([other, default])
    await session.flush()

    profile = await resolve_default_profile(session, two_tenants["account"])

    assert profile.id == default.id


async def test_resolve_default_profile_fails_when_none_is_default(session, two_tenants):
    session.add(full_profile(two_tenants["account"], name="Backup", is_default=False))
    await session.flush()

    with pytest.raises(ProviderNotConfigured):
        await resolve_default_profile(session, two_tenants["account"])


async def test_resolve_default_llm_resolves_the_requested_slot(session, two_tenants):
    session.add(full_profile(two_tenants["account"], is_default=True))
    await session.flush()

    llm = await resolve_default_llm(session, two_tenants["account"], slot="llm_call")

    assert llm.model == "gpt-4o-mini"
    assert llm.api_key == "llm-call-key"


async def test_a_second_profile_may_serve_a_different_job(session, two_tenants):
    primary = full_profile(two_tenants["account"], name="Primary")
    client_specific = full_profile(two_tenants["account"], name="Client-specific")
    client_specific.llm_call_api_key_ciphertext = encrypt_secret("client-key")
    session.add_all([primary, client_specific])

    job = await job_a(session, two_tenants)
    job.provider_profile_id = client_specific.id
    await session.flush()

    resolved = await resolve_providers_for_job(session, job)

    assert resolved.llm_call.api_key == "client-key"
