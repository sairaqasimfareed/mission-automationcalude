"""The retry failure says why it failed (2026-11-20). Live, another machine: importing a script showed only
"All configured LLM provider attempts failed. 2345: Operation failed after 3 attempts." and nothing said whether it
was a timeout, no connection or a rate limit."""

from __future__ import annotations

import pytest

from src.shared.llm.gateway import LLMGateway
from src.shared.llm.models import LLMCallStatus, LLMProvider
from src.shared.llm.retry import RetryConfig, RetryExhaustedError, execute_with_retry

_FAST = RetryConfig(max_attempts=3, initial_delay_seconds=0.0, max_delay_seconds=0.0)


def _always(error: Exception):  # type: ignore[no-untyped-def]
    def operation() -> None:
        raise error

    return operation


def test_the_exhausted_message_names_the_last_error() -> None:
    with pytest.raises(RetryExhaustedError) as caught:
        execute_with_retry(
            _always(ConnectionError("Could not connect to Anthropic.")),
            config=_FAST,
            retryable_exceptions=(ConnectionError,),
        )

    assert str(caught.value) == (
        "Operation failed after 3 attempts. "
        "Last error: ConnectionError: Could not connect to Anthropic."
    )
    assert isinstance(caught.value.__cause__, ConnectionError)  # the chain is kept


def test_an_error_without_text_is_named_by_its_type() -> None:
    with pytest.raises(RetryExhaustedError) as caught:
        execute_with_retry(
            _always(TimeoutError()), config=_FAST, retryable_exceptions=(TimeoutError,)
        )

    assert str(caught.value) == (
        "Operation failed after 3 attempts. Last error: TimeoutError"
    )


def test_a_very_long_error_is_cut_so_it_cannot_flood_a_dialog() -> None:
    with pytest.raises(RetryExhaustedError) as caught:
        execute_with_retry(
            _always(ConnectionError("x" * 2000)),
            config=_FAST,
            retryable_exceptions=(ConnectionError,),
        )

    assert len(str(caught.value)) < 400


def test_the_gateway_result_carries_the_reason_for_the_service_and_the_log() -> None:
    gateway = LLMGateway(retry_config=_FAST)

    result = gateway.call(
        provider=LLMProvider.ANTHROPIC,
        model="test-model",
        operation=_always(TimeoutError("Anthropic request timed out.")),  # type: ignore[arg-type]
    )

    assert result.status != LLMCallStatus.SUCCESS
    assert result.error_message is not None
    assert "Operation failed after 3 attempts." in result.error_message
    assert (
        "Last error: TimeoutError: Anthropic request timed out." in result.error_message
    )


def test_a_call_that_succeeds_on_a_later_attempt_is_unchanged() -> None:
    calls = {"count": 0}

    def flaky() -> str:
        calls["count"] += 1

        if calls["count"] < 3:
            raise TimeoutError("slow")

        return "ok"

    value, retries = execute_with_retry(
        flaky, config=_FAST, retryable_exceptions=(TimeoutError,)
    )

    assert (value, retries) == ("ok", 2)
