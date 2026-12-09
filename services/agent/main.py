import asyncio
import logging
import os
from datetime import datetime, timezone

import httpx
from livekit.agents import AgentSession, JobContext, JobExecutorType, JobProcess, WorkerOptions, cli
from livekit.agents.inference import TurnDetector
from livekit.agents.llm import async_toolset  # noqa: F401  (force import at prewarm, not first use)
from livekit.plugins import silero

from core.logging import configure_logging
from core.schemas import CallMode, CallOutcome, CallStatus
from core.settings import get_settings
from services.agent.context import fetch_call_context, fetch_call_providers
from services.agent.providers import build_llm, build_stt, build_tts
from services.agent.reporter import report_outcome
from services.agent.screener import HRScreenerAgent
from services.agent.transcript import TranscriptCollector

logger = logging.getLogger(__name__)

WEB_JOIN_TIMEOUT_S = 120.0


def prewarm(proc: JobProcess) -> None:
    proc.userdata["vad"] = silero.VAD.load()
    httpx.AsyncClient()


async def entrypoint(ctx: JobContext) -> None:
    await ctx.connect()
    logger.info("job connected", extra={"room": ctx.room.name})

    call_id = ctx.job.metadata or os.environ.get("CONSOLE_CALL_ID")
    if not call_id:
        raise RuntimeError("no call_id in job metadata and CONSOLE_CALL_ID is not set")

    call_context = await fetch_call_context(call_id)
    providers = await fetch_call_providers(call_id)
    settings = get_settings()

    if call_context.call_mode in (CallMode.web, CallMode.email):
        try:
            await asyncio.wait_for(ctx.wait_for_participant(), timeout=WEB_JOIN_TIMEOUT_S)
        except asyncio.TimeoutError:
            logger.info("no participant joined in time", extra={"call_id": call_id})
            await report_outcome(
                CallOutcome(
                    call_id=call_context.call_id,
                    status=CallStatus.no_answer,
                    duration_seconds=0,
                )
            )
            ctx.shutdown(reason="no participant joined")
            return

    logger.info(
        "providers resolved",
        extra={
            "call_id": call_id,
            "stt_provider": providers.stt.provider,
            "tts_provider": providers.tts.provider,
            "llm_model": providers.llm.model,
        },
    )

    session = AgentSession(
        stt=build_stt(providers.stt),
        llm=build_llm(providers.llm),
        tts=build_tts(providers.tts),
        vad=ctx.proc.userdata["vad"],
        turn_detection=TurnDetector(),
    )

    transcript = TranscriptCollector()
    transcript.attach(session)

    closed = asyncio.Event()
    session.on("close", lambda ev: closed.set())

    agent = HRScreenerAgent(call_context)
    started_at = datetime.now(timezone.utc)
    await session.start(agent=agent, room=ctx.room)
    try:
        await asyncio.wait_for(closed.wait(), timeout=settings.max_call_duration_min * 60)
    except asyncio.TimeoutError:
        logger.warning("call exceeded max duration, shutting down", extra={"call_id": call_id})
        session.shutdown()

    duration_seconds = int((datetime.now(timezone.utc) - started_at).total_seconds())
    status = CallStatus(agent.outcome_status) if agent.outcome_status else CallStatus.failed

    logger.info(
        "call finished",
        extra={
            "outcome_status": status.value,
            "answered_question_ids": sorted(agent.answered_question_ids),
            "callback_at": str(agent.callback_at),
            "recording_consent_granted": agent.recording_consent_granted,
        },
    )

    await report_outcome(
        CallOutcome(
            call_id=call_context.call_id,
            status=status,
            transcript=transcript.turns,
            callback_at=agent.callback_at,
            answered_question_ids=sorted(agent.answered_question_ids),
            duration_seconds=duration_seconds,
        )
    )
    # Returning from the entrypoint does not leave the room in livekit-agents 1.x; without this
    # the agent stays connected after its goodbye and the candidate's page never learns the
    # call is over.
    ctx.shutdown(reason=f"call finished: {status.value}")


def main() -> None:
    configure_logging()
    settings = get_settings()
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            prewarm_fnc=prewarm,
            agent_name=settings.agent_name,
            ws_url=settings.livekit_url,
            api_key=settings.livekit_api_key,
            api_secret=settings.livekit_api_secret,
            job_executor_type=JobExecutorType.PROCESS,
        )
    )


if __name__ == "__main__":
    main()
