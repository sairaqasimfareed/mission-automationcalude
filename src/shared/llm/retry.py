from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class RetryConfig:
    """Configuration for retry behavior."""

    max_attempts: int = 3
    initial_delay_seconds: float = 1.0
    backoff_multiplier: float = 2.0
    max_delay_seconds: float = 10.0


class RetryExhaustedError(Exception):
    """Raised when all retry attempts have failed."""


def execute_with_retry(
    operation: Callable[[], Any],
    config: RetryConfig | None = None,
    retryable_exceptions: tuple[type[Exception], ...] = (Exception,),
) -> tuple[Any, int]:
    """
    Execute an operation with exponential backoff.

    Returns:
        A tuple containing:
        - operation result
        - number of retries performed

    Raises:
        RetryExhaustedError:
            When all configured attempts fail.
    """

    retry_config = config or RetryConfig()

    if retry_config.max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")

    delay = retry_config.initial_delay_seconds
    last_error: Exception | None = None

    for attempt in range(1, retry_config.max_attempts + 1):
        try:
            result = operation()
            retry_count = attempt - 1
            return result, retry_count

        except retryable_exceptions as error:
            last_error = error

            if attempt >= retry_config.max_attempts:
                break

            time.sleep(delay)

            delay = min(
                delay * retry_config.backoff_multiplier,
                retry_config.max_delay_seconds,
            )

    raise RetryExhaustedError(
        f"Operation failed after {retry_config.max_attempts} attempts."
        f"{_last_error_detail(last_error)}"
    ) from last_error


def _last_error_detail(error: Exception | None) -> str:
    """The "Last error: <type>: <message>" part of the failure message, or "" when there is none.

    Live, 2026-11-20 (another machine): importing a script showed only "All configured LLM provider attempts
    failed. 2345: Operation failed after 3 attempts." - the real cause (a rejected key, a timeout, no
    connection, a rate limit) was chained underneath and neither the dialog nor the log said it. The provider
    adapters already turn their errors into short safe texts ("status 401; request_id=...", "request timed
    out", "could not connect"), so the last one is added. Shortened so a long reply cannot flood a dialog.
    """

    if error is None:
        return ""

    text = " ".join(str(error).split())[:300]

    return (
        f" Last error: {type(error).__name__}: {text}"
        if text
        else (f" Last error: {type(error).__name__}")
    )
