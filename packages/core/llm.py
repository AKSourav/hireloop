from openai import AsyncOpenAI

from core.schemas import ResolvedProvider

DEFAULT_TIMEOUT_S = 45.0


def provider_detail(exc: BaseException, prefix: str) -> str:
    """A readable reason for an LLM failure, in the provider's own words where it gave any.

    The retry loops raise a ValueError and chain the provider error as __cause__, so the useful
    text is usually one level down. "Out of credits" and "unknown model" are things a recruiter
    can act on; an opaque "it failed" is a dead end.
    """
    cause: BaseException = exc
    while cause.__cause__ is not None:
        cause = cause.__cause__

    message = getattr(cause, "message", None)
    body = getattr(cause, "body", None)
    if not message and isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message")

    detail = str(message or cause).strip() or type(cause).__name__
    return f"{prefix}: {detail}"[:400]


def client(llm: ResolvedProvider, timeout: float = DEFAULT_TIMEOUT_S) -> AsyncOpenAI:
    kwargs = {"api_key": llm.api_key, "timeout": timeout}
    if llm.base_url:
        kwargs["base_url"] = llm.base_url
    return AsyncOpenAI(**kwargs)
