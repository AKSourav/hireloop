import logging
import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam

from core.llm import client as llm_client
from core.schemas import EMAIL_RE, ResolvedProvider, ResumeExtract, ResumeLinks, TokenUsage
from core.settings import get_settings

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v1"
MAX_ATTEMPTS = 1
MAX_EXTRACT_TOKENS = 2000
EXTRACT_TIMEOUT_S = 60.0

BEGIN_FENCE = "<<<BEGIN_RESUME>>>"
END_FENCE = "<<<END_RESUME>>>"

_env = Environment(loader=FileSystemLoader(Path(__file__).parent / "prompts"))
_FENCE_RE = re.compile(r"<+\s*/?\s*(BEGIN|END)_RESUME\s*>+", re.IGNORECASE)

# --- deterministic field extraction -------------------------------------
#
# Email, phone and link extraction from resume text is largely mechanical, so
# it is done with regex before the resume ever reaches the LLM. This lets the
# prompt (and the tokens billed for it) shrink to only the fields that
# actually need judgment: names, skills, experience, education and total
# years of experience.

_EMAIL_TOKEN_RE = re.compile(r"[^\s<>()\[\]\"']+@[^\s<>()\[\]\"']+")
_PHONE_RE = re.compile(r"(?<!\w)\(?\+?\d[\d\s().-]{7,}\d(?!\w)")
_URL_RE = re.compile(
    r"https?://[^\s<>()\[\]\"']+"
    r"|www\.[^\s<>()\[\]\"']+"
    r"|(?:linkedin\.com|github\.com)/[^\s<>()\[\]\"',]+",
    re.IGNORECASE,
)
_TRAILING_PUNCT = ".,;:)]}>\"'"


_MAILTO_PREFIX_RE = re.compile(r"^mailto:", re.IGNORECASE)


def extract_email(text: str) -> str:
    """Best-effort deterministic email lookup; "" if nothing validates."""
    for match in _EMAIL_TOKEN_RE.finditer(text):
        token = match.group(0).strip(_TRAILING_PUNCT)
        token = _MAILTO_PREFIX_RE.sub("", token)
        if EMAIL_RE.match(token):
            return token
    return ""


def _normalize_phone(raw: str) -> str | None:
    digits = re.sub(r"\D", "", raw)
    if raw.strip().startswith("+"):
        return f"+{digits}" if 8 <= len(digits) <= 15 else None
    if len(digits) == 10:
        # Bare 10-digit numbers are overwhelmingly NANP (US/Canada) on the
        # resumes this product sees; anything else is left for the LLM.
        return f"+1{digits}"
    if 11 <= len(digits) <= 15:
        return f"+{digits}"
    return None


def extract_phone(text: str) -> str | None:
    """Best-effort deterministic phone lookup, normalized to E.164 where a
    confident normalization exists; None otherwise (left to the LLM)."""
    for match in _PHONE_RE.finditer(text):
        normalized = _normalize_phone(match.group(0))
        if normalized:
            return normalized
    return None


def _normalize_url(raw: str) -> str:
    url = raw.rstrip(_TRAILING_PUNCT)
    if not url.lower().startswith(("http://", "https://")):
        url = f"https://{url}"
    return url


def extract_links(text: str) -> ResumeLinks:
    """Best-effort deterministic link lookup from explicit URLs or bare
    linkedin.com/github.com references. Portfolio/personal-site links are
    rarely distinguishable by shape alone, so anything that is not
    linkedin/github lands in `other` for a human (or the LLM, when the
    deterministic pass found nothing at all) to judge."""
    linkedin: str | None = None
    github: str | None = None
    other: list[str] = []
    seen: set[str] = set()
    for match in _URL_RE.finditer(text):
        url = _normalize_url(match.group(0))
        if url in seen:
            continue
        seen.add(url)
        lower = url.lower()
        if "linkedin.com" in lower and linkedin is None:
            linkedin = url
        elif "github.com" in lower and github is None:
            github = url
        elif len(other) < 5:
            other.append(url)
    return ResumeLinks(linkedin=linkedin, github=github, other=other)


def _has_any_link(links: ResumeLinks) -> bool:
    return bool(
        links.linkedin or links.github or links.portfolio or links.website or links.other
    )


def _render_resume(text: str) -> str:
    return f"{BEGIN_FENCE}\n{_FENCE_RE.sub('[redacted]', text)}\n{END_FENCE}"


def render_extract_prompt(
    *, need_email: bool = True, need_phone: bool = True, need_links: bool = True
) -> str:
    template = _env.get_template("resume_extract.md.j2")
    return template.render(
        begin_fence=BEGIN_FENCE,
        end_fence=END_FENCE,
        need_email=need_email,
        need_phone=need_phone,
        need_links=need_links,
    )


def _client(llm: ResolvedProvider | None = None) -> AsyncOpenAI:
    return llm_client(llm, timeout=EXTRACT_TIMEOUT_S)


async def extract_resume(
    text: str, llm: ResolvedProvider | None = None
) -> tuple[ResumeExtract, TokenUsage]:
    settings = get_settings()
    client = _client(llm)
    model = (llm.model if llm else "") or settings.llm_summary_model

    det_email = extract_email(text)
    det_phone = extract_phone(text)
    det_links = extract_links(text)
    need_email = not det_email
    need_phone = det_phone is None
    need_links = not _has_any_link(det_links)

    messages: list[ChatCompletionMessageParam] = [
        {
            "role": "system",
            "content": render_extract_prompt(
                need_email=need_email, need_phone=need_phone, need_links=need_links
            ),
        },
        {"role": "user", "content": _render_resume(text)},
    ]

    last_error: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = await client.chat.completions.create(
                model=model,
                messages=messages,
                response_format={"type": "json_object"},
                max_completion_tokens=MAX_EXTRACT_TOKENS,
            )
        except Exception as exc:
            last_error = exc
            logger.warning(
                "resume extraction request failed, retrying",
                extra={"attempt": attempt, "error": str(exc)},
            )
            continue

        content = response.choices[0].message.content
        try:
            extract = ResumeExtract.model_validate_json(str(content))
        except Exception as exc:
            last_error = exc
            logger.warning(
                "invalid resume extract JSON, retrying",
                extra={"attempt": attempt, "error": str(exc)},
            )
            messages.append({"role": "assistant", "content": str(content)})
            messages.append(
                {
                    "role": "user",
                    "content": f"That response was rejected: {exc}. "
                    "Return only the JSON object described in the system message.",
                }
            )
            continue

        # Fields the deterministic pass already found win outright, since the
        # LLM was not even asked for them; a field only reaches the model
        # when the regex pass came up empty, in which case its value (if
        # any) is used as the fallback.
        if not need_email:
            extract.email = det_email
        if not need_phone:
            extract.phone_e164 = det_phone
        if not need_links:
            extract.links = det_links

        usage = TokenUsage(
            prompt_tokens=getattr(response.usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(response.usage, "completion_tokens", 0) or 0,
        )
        return extract, usage

    raise ValueError(
        f"resume extraction LLM did not return a valid ResumeExtract after {MAX_ATTEMPTS} attempts"
    ) from last_error
