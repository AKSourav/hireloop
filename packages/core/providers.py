from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models import Job, Organization, ProviderProfile
from core.schemas import ResolvedProvider
from core.secrets import decrypt_secret

SLOTS = ("stt", "tts", "llm_call", "llm_summary")

CATALOGUE: dict[str, dict[str, dict]] = {
    "stt": {
        "deepgram": {"label": "Deepgram", "field": "model", "options": ["nova-3", "nova-2", "enhanced"]},
        "openai": {"label": "Whisper (OpenAI)", "field": "model", "options": ["whisper-1"]},
    },
    "tts": {
        "elevenlabs": {
            "label": "ElevenLabs",
            "field": "voice_id",
            "options": ["Rachel", "Adam", "Antoni", "Bella"],
        },
        "cartesia": {
            "label": "Cartesia",
            "field": "voice_id",
            "options": ["British Lady", "Friendly Sidekick"],
        },
    },
    "llm_call": {
        "openai": {
            "label": "OpenAI-compatible",
            "field": "model",
            "options": ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini"],
        },
    },
    "llm_summary": {
        "openai": {
            "label": "OpenAI-compatible",
            "field": "model",
            "options": ["gpt-4o", "gpt-4.1", "o3-mini"],
        },
    },
}


class ProviderNotConfigured(Exception):
    pass


@dataclass(frozen=True)
class ResolvedProviders:
    stt: ResolvedProvider
    tts: ResolvedProvider
    llm_call: ResolvedProvider
    llm_summary: ResolvedProvider


def catalogue() -> dict:
    return CATALOGUE


def _resolve_slot(slot: str, profile: ProviderProfile) -> ResolvedProvider:
    provider = getattr(profile, f"{slot}_provider")
    if provider is None:
        raise ProviderNotConfigured(f"provider profile '{profile.name}' has no provider selected for {slot}")
    if provider not in CATALOGUE[slot]:
        raise ProviderNotConfigured(f"{slot} provider {provider} is not supported")

    ciphertext = getattr(profile, f"{slot}_api_key_ciphertext")
    if not ciphertext:
        raise ProviderNotConfigured(f"provider profile '{profile.name}' has no API key for {slot}")
    api_key = decrypt_secret(ciphertext)

    model = "" if slot == "tts" else (getattr(profile, f"{slot}_model") or "")
    voice_id = profile.tts_voice_id if slot == "tts" else None
    base_url = getattr(profile, f"{slot}_base_url")

    return ResolvedProvider(
        provider=provider,
        model=model,
        api_key=api_key,
        base_url=base_url,
        voice_id=voice_id,
    )


async def account_id_for_org(session: AsyncSession, org_id: UUID) -> UUID:
    organization = await session.get(Organization, org_id)
    if organization is None:
        raise ProviderNotConfigured("organization not found")
    return organization.account_id


async def resolve_providers_for_job(session: AsyncSession, job: Job) -> ResolvedProviders:
    if job.provider_profile_id is None:
        raise ProviderNotConfigured("this job has no provider profile selected")
    profile = await session.get(ProviderProfile, job.provider_profile_id)
    if profile is None:
        raise ProviderNotConfigured("this job's provider profile no longer exists")
    return ResolvedProviders(**{slot: _resolve_slot(slot, profile) for slot in SLOTS})


async def resolve_default_profile(session: AsyncSession, account_id: UUID) -> ProviderProfile:
    profile = await session.scalar(
        select(ProviderProfile).where(
            ProviderProfile.account_id == account_id, ProviderProfile.is_default.is_(True)
        )
    )
    if profile is None:
        raise ProviderNotConfigured("no default provider profile is set for this account")
    return profile


async def resolve_default_llm(
    session: AsyncSession, account_id: UUID, slot: str = "llm_summary"
) -> ResolvedProvider:
    profile = await resolve_default_profile(session, account_id)
    return _resolve_slot(slot, profile)
