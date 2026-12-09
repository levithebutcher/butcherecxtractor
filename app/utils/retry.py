# ============================================================
# Stream Bot — Retry Utilities
# Wraps tenacity with bot-aware retry policies.
# Different failures need different retry strategies:
#   - Network blips       -> retry quickly
#   - Anti-bot block      -> retry slowly / escalate
#   - Validation errors   -> never retry
# ============================================================

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Iterable, Optional, Type

from tenacity import (
    AsyncRetrying,
    RetryError,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
    wait_random,
)

from app.core.exceptions import (
    AntiBotBlockedError,
    InvalidInputError,
    NetworkError,
    ProxyError,
    TimeoutError_,
)

logger = logging.getLogger(__name__)


# ------------------------------------------------------------
# Exception sets
# ------------------------------------------------------------
# Transient failures: worth retrying with backoff
RETRYABLE_EXCEPTIONS: tuple[Type[BaseException], ...] = (
    TimeoutError_,
    NetworkError,
    ProxyError,
    ConnectionError,
    asyncio.TimeoutError,
)

# Permanent failures: never retry (retrying wastes time and may worsen blocks)
NON_RETRYABLE_EXCEPTIONS: tuple[Type[BaseException], ...] = (
    InvalidInputError,
)


# ------------------------------------------------------------
# Core async retry
# ------------------------------------------------------------
async def async_retry(
    func: Callable[..., Any],
    *args: Any,
    max_attempts: int = 3,
    initial_wait: float = 2.0,
    max_wait: float = 20.0,
    retry_on: Optional[Iterable[Type[BaseException]]] = None,
    **kwargs: Any,
) -> Any:
    """
    Run an async function with exponential backoff + jitter.

    Args:
        func: async callable to execute
        max_attempts: total attempts (including the first)
        initial_wait: wait before the 2nd attempt (seconds)
        max_wait: cap on wait time between attempts
        retry_on: optional iterable of exception types; defaults to
                  RETRYABLE_EXCEPTIONS

    Raises the last exception if all attempts fail.
    """
    retry_types = tuple(retry_on) if retry_on else RETRYABLE_EXCEPTIONS

    retrying = AsyncRetrying(
        stop=stop_after_attempt(max_attempts),
        wait=wait_exponential(multiplier=1, min=initial_wait, max=max_wait)
        + wait_random(0, 1.0),  # jitter up to 1s to avoid thundering herd
        retry=retry_if_exception_type(retry_types),
        reraise=True,
    )

    attempt = 0
    async for attempt_state in retrying:
        with attempt_state:
            attempt += 1
            logger.debug(
                "Retry attempt %d/%d for %s",
                attempt,
                max_attempts,
                getattr(func, "__name__", repr(func)),
            )
            return await func(*args, **kwargs)

    # Unreachable because reraise=True, but keep for safety
    raise RuntimeError("Retry loop exited without result")


# ------------------------------------------------------------
# Sync retry (for blocking calls like yt-dlp, requests)
# ------------------------------------------------------------
def sync_retry(
    func: Callable[..., Any],
    *args: Any,
    max_attempts: int = 3,
    initial_wait: float = 2.0,
    max_wait: float = 20.0,
    retry_on: Optional[Iterable[Type[BaseException]]] = None,
    **kwargs: Any,
) -> Any:
    """
    Sync version of async_retry. Use inside async code via
    `await asyncio.to_thread(sync_retry, ...)` to avoid blocking the loop.
    """
    from tenacity import (
        retry_if_exception_type as _retry_if,
        stop_after_attempt as _stop,
        wait_exponential as _wait_exp,
        wait_random as _wait_rand,
        Retrying,
    )

    retry_types = tuple(retry_on) if retry_on else RETRYABLE_EXCEPTIONS

    retrying = Retrying(
        stop=_stop(max_attempts),
        wait=_wait_exp(multiplier=1, min=initial_wait, max=max_wait)
        + _wait_rand(0, 1.0),
        retry=_retry_if(retry_types),
        reraise=True,
    )

    attempt = 0
    for attempt_state in retrying:
        with attempt_state:
            attempt += 1
            logger.debug(
                "Sync retry attempt %d/%d for %s",
                attempt,
                max_attempts,
                getattr(func, "__name__", repr(func)),
            )
            return func(*args, **kwargs)

    raise RuntimeError("Sync retry loop exited without result")


# ------------------------------------------------------------
# Decade: bot-specific policies
# ------------------------------------------------------------
async def retry_network(
    func: Callable[..., Any],
    *args: Any,
    max_attempts: int = 3,
    **kwargs: Any,
) -> Any:
    """
    Standard policy for network calls (HTTP fetch, proxy request).
    Fast retries, short waits.
    """
    return await async_retry(
        func,
        *args,
        max_attempts=max_attempts,
        initial_wait=1.5,
        max_wait=10.0,
        **kwargs,
    )


async def retry_extraction(
    func: Callable[..., Any],
    *args: Any,
    max_attempts: int = 2,
    **kwargs: Any,
) -> Any:
    """
    Policy for extraction layers. Only 2 attempts — if the first
    retry also fails, escalate to the next layer instead of burning time.
    Anti-bot blocks are NOT retried here (they escalate).
    """
    return await async_retry(
        func,
        *args,
        max_attempts=max_attempts,
        initial_wait=3.0,
        max_wait=15.0,
        retry_on=(TimeoutError_, NetworkError, ConnectionError),
        **kwargs,
    )


async def retry_anti_bot(
    func: Callable[..., Any],
    *args: Any,
    max_attempts: int = 2,
    **kwargs: Any,
) -> Any:
    """
    Policy for anti-bot layer. Slow retries with longer waits —
    hammering a Cloudflare-protected endpoint makes things worse.
    """
    return await async_retry(
        func,
        *args,
        max_attempts=max_attempts,
        initial_wait=5.0,
        max_wait=30.0,
        retry_on=(TimeoutError_, NetworkError, ConnectionError),
        **kwargs,
    )


# ------------------------------------------------------------
# Safe wrapper: never raises, returns (result, error) tuple
# ------------------------------------------------------------
async def safe_call(
    func: Callable[..., Any],
    *args: Any,
    default: Any = None,
    log_errors: bool = True,
    **kwargs: Any,
) -> tuple[Any, Optional[BaseException]]:
    """
    Execute func and swallow any exception, returning (result, exc).
    Useful at pipeline boundaries where one layer failing should not
    crash the whole extraction.

    Example:
        result, err = await safe_call(layer2_browser.fetch, url)
        if err:
            logger.warning("layer2 failed: %s", err)
    """
    try:
        result = await func(*args, **kwargs)
        return result, None
    except Exception as exc:
        if log_errors:
            logger.warning(
                "safe_call: %s failed: %s",
                getattr(func, "__name__", repr(func)),
                exc,
                exc_info=True,
            )
        return default, exc