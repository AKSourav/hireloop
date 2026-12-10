from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.db import get_session
from core.models import AuditEvent, Job, ProviderProfile
from core.providers import SLOTS, catalogue
from core.schemas import ProviderProfileOut, ProviderProfileRequest, ProviderSlot, ProviderSlotOut
from core.secrets import encrypt_secret
from services.api.account_authz import AccountContext, owner_only

router = APIRouter(prefix="/accounts/{account_id}", tags=["providers"])
catalogue_router = APIRouter(tags=["providers"])


def _slot_out(profile: ProviderProfile, slot: str) -> ProviderSlotOut:
    is_tts = slot == "tts"
    return ProviderSlotOut(
        provider=getattr(profile, f"{slot}_provider"),
        model=None if is_tts else getattr(profile, f"{slot}_model"),
        voice_id=profile.tts_voice_id if is_tts else None,
        has_api_key=bool(getattr(profile, f"{slot}_api_key_ciphertext")),
        base_url=getattr(profile, f"{slot}_base_url"),
    )


def _apply_slot(profile: ProviderProfile, slot: str, value: ProviderSlot) -> None:
    is_tts = slot == "tts"
    setattr(profile, f"{slot}_provider", value.provider)
    if is_tts:
        profile.tts_voice_id = value.voice_id
    else:
        setattr(profile, f"{slot}_model", value.model)
    setattr(profile, f"{slot}_base_url", value.base_url)
    if value.api_key:
        setattr(profile, f"{slot}_api_key_ciphertext", encrypt_secret(value.api_key))


async def _used_by(session: AsyncSession, profile_id: UUID) -> list[str]:
    titles = (
        await session.scalars(
            select(Job.title).where(Job.provider_profile_id == profile_id).order_by(Job.title)
        )
    ).all()
    return list(titles)


async def _profile_out(session: AsyncSession, profile: ProviderProfile) -> ProviderProfileOut:
    return ProviderProfileOut(
        profile_id=profile.id,
        name=profile.name,
        is_default=profile.is_default,
        used_by_jobs=await _used_by(session, profile.id),
        created_at=profile.created_at,
        updated_at=profile.updated_at,
        **{slot: _slot_out(profile, slot) for slot in SLOTS},
    )


async def _profile_in_account(
    session: AsyncSession, account_id: UUID, profile_id: UUID
) -> ProviderProfile:
    profile = await session.scalar(
        select(ProviderProfile).where(
            ProviderProfile.id == profile_id, ProviderProfile.account_id == account_id
        )
    )
    if profile is None:
        raise HTTPException(status_code=404, detail="not found")
    return profile


async def _clear_default(session: AsyncSession, account_id: UUID, except_id: UUID | None) -> None:
    rows = (
        await session.scalars(
            select(ProviderProfile).where(
                ProviderProfile.account_id == account_id, ProviderProfile.is_default.is_(True)
            )
        )
    ).all()
    for row in rows:
        if row.id != except_id:
            row.is_default = False


@router.get("/provider-profiles", response_model=list[ProviderProfileOut])
async def list_provider_profiles(
    context: AccountContext = Depends(owner_only),
    session: AsyncSession = Depends(get_session),
) -> list[ProviderProfileOut]:
    rows = (
        await session.scalars(
            select(ProviderProfile)
            .where(ProviderProfile.account_id == context.account_id)
            .order_by(ProviderProfile.name)
        )
    ).all()
    return [await _profile_out(session, row) for row in rows]


@router.post("/provider-profiles", response_model=ProviderProfileOut, status_code=201)
async def create_provider_profile(
    body: ProviderProfileRequest,
    context: AccountContext = Depends(owner_only),
    session: AsyncSession = Depends(get_session),
) -> ProviderProfileOut:
    clash = await session.scalar(
        select(ProviderProfile).where(
            ProviderProfile.account_id == context.account_id, ProviderProfile.name == body.name
        )
    )
    if clash is not None:
        raise HTTPException(status_code=409, detail="a provider profile with that name already exists")

    profile = ProviderProfile(account_id=context.account_id, name=body.name)
    for slot in SLOTS:
        _apply_slot(profile, slot, getattr(body, slot))
    session.add(profile)
    await session.flush()

    if body.is_default:
        await _clear_default(session, context.account_id, profile.id)
        profile.is_default = True

    session.add(
        AuditEvent(
            org_id=None,
            entity_type="account",
            entity_id=context.account_id,
            event_type="provider_profile_created",
            payload={"name": body.name},
        )
    )
    await session.commit()
    await session.refresh(profile)

    return await _profile_out(session, profile)


@router.get("/provider-profiles/{profile_id}", response_model=ProviderProfileOut)
async def get_provider_profile(
    profile_id: UUID,
    context: AccountContext = Depends(owner_only),
    session: AsyncSession = Depends(get_session),
) -> ProviderProfileOut:
    profile = await _profile_in_account(session, context.account_id, profile_id)
    return await _profile_out(session, profile)


@router.put("/provider-profiles/{profile_id}", response_model=ProviderProfileOut)
async def update_provider_profile(
    profile_id: UUID,
    body: ProviderProfileRequest,
    context: AccountContext = Depends(owner_only),
    session: AsyncSession = Depends(get_session),
) -> ProviderProfileOut:
    profile = await _profile_in_account(session, context.account_id, profile_id)

    if body.name != profile.name:
        clash = await session.scalar(
            select(ProviderProfile).where(
                ProviderProfile.account_id == context.account_id, ProviderProfile.name == body.name
            )
        )
        if clash is not None:
            raise HTTPException(status_code=409, detail="a provider profile with that name already exists")
        profile.name = body.name

    for slot in SLOTS:
        _apply_slot(profile, slot, getattr(body, slot))

    if body.is_default:
        await _clear_default(session, context.account_id, profile.id)
        profile.is_default = True
    else:
        profile.is_default = False

    session.add(
        AuditEvent(
            org_id=None,
            entity_type="account",
            entity_id=context.account_id,
            event_type="provider_profile_updated",
            payload={"profile_id": str(profile.id)},
        )
    )
    await session.commit()
    await session.refresh(profile)

    return await _profile_out(session, profile)


@router.delete("/provider-profiles/{profile_id}", status_code=204)
async def delete_provider_profile(
    profile_id: UUID,
    context: AccountContext = Depends(owner_only),
    session: AsyncSession = Depends(get_session),
) -> None:
    profile = await _profile_in_account(session, context.account_id, profile_id)

    used = await _used_by(session, profile_id)
    if used:
        raise HTTPException(status_code=409, detail=f"still used by {', '.join(used)}")

    await session.delete(profile)
    await session.commit()


@router.post("/provider-profiles/{profile_id}/default", response_model=ProviderProfileOut)
async def set_default_provider_profile(
    profile_id: UUID,
    context: AccountContext = Depends(owner_only),
    session: AsyncSession = Depends(get_session),
) -> ProviderProfileOut:
    profile = await _profile_in_account(session, context.account_id, profile_id)
    await _clear_default(session, context.account_id, profile.id)
    profile.is_default = True
    await session.commit()
    await session.refresh(profile)

    return await _profile_out(session, profile)


@catalogue_router.get("/provider-catalogue")
async def read_catalogue() -> dict:
    return catalogue()
