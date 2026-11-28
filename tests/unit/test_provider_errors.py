import pytest

from core.provider_errors import (
    BAD_KEY,
    OUT_OF_CREDIT,
    RATE_LIMITED,
    RAW_PREFIX,
    TIMED_OUT,
    UNAVAILABLE,
    UNKNOWN_MODEL,
    friendly_resume_error,
)
from services.temporal_worker.workflows.extract_resume import _reason

OPENROUTER_402 = (
    "resume extraction failed: APIStatusError: Error code: 402 - {'error': {'message': 'This request "
    "would exceed your available credits given your current in-flight requests. Retry after in-flight "
    "requests settle, or add credits.', 'code': 402, 'metadata': {'reason': 'in_flight_budget_exhausted', "
    "'limit_source': 'openrouter_in_flight_budget', 'remedy_hint': 'Retry after your in-flight requests settle"
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (OPENROUTER_402, OUT_OF_CREDIT),
        ("resume extraction failed: Error code: 429 - Rate limit reached for requests", RATE_LIMITED),
        ("resume extraction failed: Error code: 401 - Incorrect API key provided", BAD_KEY),
        ("resume extraction failed: Error code: 404 - The model `gpt-9` does not exist", UNKNOWN_MODEL),
        ("resume extraction failed: APITimeoutError: Request timed out.", TIMED_OUT),
        ("resume extraction failed: Error code: 503 - service unavailable", UNAVAILABLE),
        ("resume extraction failed: APIConnectionError: Connection error.", UNAVAILABLE),
    ],
)
def test_provider_failures_become_plain_language(raw, expected):
    assert friendly_resume_error(raw) == expected


def test_an_unrecognised_provider_failure_still_reads_like_a_sentence():
    message = friendly_resume_error("resume extraction failed: KeyError: 'choices'")

    assert message is not None
    assert "resume extraction failed" not in message
    assert message.endswith("Retry in a moment.")


def test_messages_already_written_for_people_pass_through():
    assert friendly_resume_error("This PDF has no selectable text.") == "This PDF has no selectable text."
    assert friendly_resume_error(None) is None
    assert friendly_resume_error(OUT_OF_CREDIT) == OUT_OF_CREDIT


def test_no_raw_status_codes_or_json_reach_people():
    message = friendly_resume_error(OPENROUTER_402)

    assert message is not None
    assert "402" not in message and "{" not in message and "APIStatusError" not in message


def test_the_worker_records_failures_with_the_prefix_the_mapper_expects():
    assert _reason(RuntimeError("Error code: 402")).startswith(RAW_PREFIX)
