"""A small retry helper with exponential backoff.

Deliberately ~40 lines instead of a library: the whole point of the assessment
is that the retry policy is visible and explainable. It retries a bounded number
of times, waits longer between each attempt, and then gives up so the caller can
fall back to another source.

Timeline with the defaults (MAX_RETRIES=3, REQUEST_DELAY=1, backoff factor 2):

    attempt 1 -> fail -> wait 1s
    attempt 2 -> fail -> wait 2s
    attempt 3 -> fail -> raise RetryExhausted -> caller falls back

There is no infinite retry loop and no jitter-free hammering: total worst-case
time spent on one dead source is 3 timeouts + 3s of waiting.
"""

import logging
import time

logger = logging.getLogger(__name__)


class RetryExhausted(Exception):
    """Raised when every attempt failed. Carries the last underlying error."""

    def __init__(self, label, attempts, last_error):
        super().__init__(f"{label} failed after {attempts} attempt(s): {last_error}")
        self.label = label
        self.attempts = attempts
        self.last_error = last_error


def call_with_retry(
    operation,
    *,
    max_attempts,
    retry_on,
    label="operation",
    base_delay=1.0,
    backoff_factor=2.0,
    sleep=time.sleep,
):
    """Call `operation()` until it succeeds or attempts run out.

    Only exceptions listed in `retry_on` are retried. Anything else (a bug, or a
    permanent data error) propagates immediately, because retrying a response
    that is malformed will just produce the same malformed response.

    `sleep` is injectable so tests do not actually wait.
    """
    attempts = max(1, int(max_attempts))
    last_error = None

    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except retry_on as exc:
            last_error = exc
            if attempt == attempts:
                break
            delay = base_delay * (backoff_factor ** (attempt - 1))
            logger.warning(
                "%s: attempt %s/%s failed (%s). Retrying in %.1fs",
                label, attempt, attempts, exc, delay,
            )
            sleep(delay)

    raise RetryExhausted(label, attempts, last_error)
