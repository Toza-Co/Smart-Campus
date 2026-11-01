"""Unit tests for ``app.llm.retry`` (RetryPolicy and parse_retry_after)."""

from __future__ import annotations

from app.core.config import settings
from app.llm.retry import RetryPolicy, parse_retry_after


def test_backoff_computes_exponential_delays_with_cap_and_retry_after() -> None:
    """RetryPolicy computes base * 2**attempt + jitter and caps at max_delay."""
    policy = RetryPolicy(
        max_retries=3,
        base_delay=0.5,
        max_delay=3.0,
        rng=lambda: 0.0,
    )

    assert policy.backoff(0) == 0.5
    assert policy.backoff(1) == 1.0
    assert policy.backoff(2) == 2.0
    assert policy.backoff(3) == 3.0  # 4.0 capped at max_delay=3.0

    # Retry-After overrides computed backoff and is also capped at max_delay
    assert policy.backoff(0, retry_after=1.75) == 1.75
    assert policy.backoff(0, retry_after=99.0) == 3.0


def test_parse_retry_after_handles_numbers_and_rejects_dates_or_garbage() -> None:
    """parse_retry_after returns floats for valid seconds and None otherwise."""
    assert parse_retry_after("3") == 3.0
    assert parse_retry_after(" 1.5 ") == 1.5
    assert parse_retry_after("0") == 0.0
    assert parse_retry_after("-2") is None
    assert parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT") is None
    assert parse_retry_after("nan") is None
    assert parse_retry_after("inf") is None
    assert parse_retry_after("") is None
    assert parse_retry_after(None) is None


def test_retry_policy_from_settings() -> None:
    """RetryPolicy.from_settings reads configured retry bounds."""
    policy = RetryPolicy.from_settings(settings)
    assert policy.max_retries == settings.LLM_MAX_RETRIES
    assert policy.base_delay == settings.LLM_RETRY_BACKOFF_SECONDS
    assert policy.max_delay == settings.LLM_RETRY_MAX_BACKOFF_SECONDS
