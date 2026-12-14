import logging
import secrets
import time
from collections.abc import Callable

logger = logging.getLogger("evoting.resilience")


def execute_with_retry[T](
    operation: Callable[[], T],
    *,
    operation_name: str,
    retryable_exceptions: tuple[type[BaseException], ...],
    max_attempts: int = 3,
    base_delay_seconds: float = 0.2,
    max_delay_seconds: float = 2.0,
    fallback: Callable[[BaseException], T] | None = None,
) -> T:
    """Execute a transient I/O operation with bounded exponential backoff, jitter, and optional fallback."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")

    last_exc: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return operation()
        except retryable_exceptions as exc:
            last_exc = exc
            if attempt >= max_attempts:
                logger.exception(
                    "Transient operation '%s' exhausted all %d attempt(s).",
                    operation_name,
                    max_attempts,
                )
                break
            backoff = min(base_delay_seconds * (2 ** (attempt - 1)), max_delay_seconds)
            jitter = (secrets.randbelow(100) / 1000.0) if backoff > 0 else 0.0
            sleep_seconds = backoff + jitter
            logger.warning(
                "Transient error on '%s' (attempt %d/%d): %s. Retrying in %.3fs.",
                operation_name,
                attempt,
                max_attempts,
                exc,
                sleep_seconds,
            )
            if sleep_seconds > 0:
                time.sleep(sleep_seconds)

    if fallback is not None and last_exc is not None:
        return fallback(last_exc)
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"Operation '{operation_name}' failed without capturing an exception.")
