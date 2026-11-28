"""Turn raw AI-provider failures into messages a recruiter can act on.

Workers record failures with the provider's own words (status codes, JSON bodies). Those are
kept in the logs; what reaches people should say what happened and what to do next.
"""

import re

RAW_PREFIX = "resume extraction failed:"

OUT_OF_CREDIT = (
    "The AI provider is out of credit, or was busy with too many resumes at once. "
    "Add credit to your AI provider account, or wait a minute and retry."
)
RATE_LIMITED = "The AI provider is limiting how fast we can send requests. Wait a minute and retry."
BAD_KEY = (
    "The AI provider rejected the API key. Check the key under Secrets, or the provider "
    "chosen for this job, then retry."
)
UNKNOWN_MODEL = (
    "The AI model chosen for this job isn't available from the provider. Pick another model "
    "under Providers, then retry."
)
TIMED_OUT = "The AI provider took too long to answer. Retry in a moment."
UNAVAILABLE = "The AI provider had a temporary problem. Retry in a moment."
UNREADABLE = "The AI couldn't make sense of this resume. Retry once; if it fails again, upload a clearer PDF."

# Most specific first: a 402 body often also mentions "retry", a 401 body "model", and so on.
_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b402\b|credit|insufficient_quota|in_flight_budget|billing|payment required", re.I), OUT_OF_CREDIT),
    (re.compile(r"\b429\b|rate.?limit|too many requests", re.I), RATE_LIMITED),
    (re.compile(r"\b401\b|\b403\b|invalid.{0,20}api.?key|incorrect api key|unauthori[sz]ed|authentication", re.I), BAD_KEY),
    (re.compile(r"\b404\b|model.{0,40}(not found|does not exist|not a valid)|no such model|unknown model", re.I), UNKNOWN_MODEL),
    (re.compile(r"time(d)?\s?out|deadline exceeded|ReadTimeout|ConnectTimeout", re.I), TIMED_OUT),
    (re.compile(r"\b50[0-9]\b|overloaded|service unavailable|bad gateway|connection (error|reset|refused)|APIConnectionError", re.I), UNAVAILABLE),
    (re.compile(r"validation error|json|did not return a valid|ValidationError", re.I), UNREADABLE),
]

_FRIENDLY = {OUT_OF_CREDIT, RATE_LIMITED, BAD_KEY, UNKNOWN_MODEL, TIMED_OUT, UNAVAILABLE, UNREADABLE}


def friendly_resume_error(detail: str | None) -> str | None:
    """A plain-language reason for a failed resume, or the original text if it is already one.

    Only provider failures (recorded with RAW_PREFIX) are rewritten; parse errors such as
    "no selectable text" are already written for people and pass through unchanged.
    """
    if not detail or detail in _FRIENDLY or not detail.startswith(RAW_PREFIX):
        return detail
    raw = detail[len(RAW_PREFIX):]
    for pattern, message in _RULES:
        if pattern.search(raw):
            return message
    return "Something went wrong while the AI read this resume. Retry in a moment."
