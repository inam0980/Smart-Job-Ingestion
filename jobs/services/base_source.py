"""The contract every job source implements, plus the shared HTTP client.

The ingestion service only ever calls `get_source_name()` and `fetch_jobs()`.
Everything source-specific - endpoint, field names, pagination, response shape -
stays inside the subclass, so adding a third source means adding one file and one
entry in the source list, with no change to the ingestion logic.

Two error types drive the fallback decision:

* SourceUnavailable - transient (timeout, connection refused, 5xx, 429).
  Worth retrying, and worth falling back if retries run out.
* SourceDataError   - the response arrived but is unusable (invalid JSON, wrong
  shape). Retrying returns the same broken payload, so we do not retry; we log
  and fall back immediately.
"""

import logging
import time
from abc import ABC, abstractmethod

import requests
from django.conf import settings

from .retry import RetryExhausted, call_with_retry

logger = logging.getLogger(__name__)

# HTTP statuses worth trying again: rate limiting and server-side faults.
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class SourceError(Exception):
    """Base class for every failure a source can report."""


class SourceUnavailable(SourceError):
    """Transient failure - retry, then fall back."""


class SourceDataError(SourceError):
    """The response is not usable - do not retry, fall back."""


class BaseJobSource(ABC):
    """Interface for a job source."""

    # Must match a value in jobs.models.JobSource.
    name = ""
    display_name = ""

    def __init__(self, session=None):
        # A shared Session reuses the TCP connection across pages, which is both
        # faster and lighter on the API we are calling.
        self.session = session or requests.Session()
        self._last_request_at = 0.0

    # -- interface ---------------------------------------------------------

    def get_source_name(self):
        return self.name

    @abstractmethod
    def fetch_jobs(self):
        """Return a list of NormalizedJob.

        Implementations must raise SourceUnavailable or SourceDataError on
        failure, and must not raise for a single malformed listing - those are
        skipped and reported through `self.skipped`.
        """

    # -- shared HTTP -------------------------------------------------------

    def _pace(self):
        """Keep at least REQUEST_DELAY seconds between outbound requests.

        This is the responsible-ingestion knob: it caps how fast we can hit a
        free public API regardless of how many pages we ask for.
        """
        delay = float(getattr(settings, "REQUEST_DELAY", 1.0))
        if delay <= 0:
            return
        elapsed = time.monotonic() - self._last_request_at
        if self._last_request_at and elapsed < delay:
            time.sleep(delay - elapsed)

    def _request_json(self, url, params=None):
        """One HTTP GET returning parsed JSON. Raises the two SourceError types.

        Every request has an explicit timeout - a request without one can hang
        forever and take the whole worker thread with it.
        """
        self._pace()
        headers = {
            "User-Agent": settings.USER_AGENT,
            "Accept": "application/json",
        }
        try:
            response = self.session.get(
                url,
                params=params,
                headers=headers,
                timeout=settings.REQUEST_TIMEOUT,
            )
        except requests.exceptions.Timeout as exc:
            raise SourceUnavailable(f"timeout after {settings.REQUEST_TIMEOUT}s") from exc
        except requests.exceptions.ConnectionError as exc:
            raise SourceUnavailable(f"connection error: {exc}") from exc
        except requests.exceptions.RequestException as exc:
            raise SourceUnavailable(f"request failed: {exc}") from exc
        finally:
            self._last_request_at = time.monotonic()

        if response.status_code in RETRYABLE_STATUS:
            raise SourceUnavailable(f"HTTP {response.status_code}")
        if response.status_code >= 400:
            # 401/403/404 means the endpoint moved or we are not welcome.
            # Retrying will not change that, so treat it as a data error and
            # let the caller fall back.
            raise SourceDataError(f"HTTP {response.status_code}")

        try:
            return response.json()
        except ValueError as exc:
            preview = response.text[:120].replace("\n", " ")
            raise SourceDataError(f"invalid JSON: {exc} (body starts: {preview!r})") from exc

    def get_json(self, url, params=None):
        """`_request_json` wrapped in the bounded retry policy.

        Only SourceUnavailable is retried. SourceDataError propagates on the
        first attempt.
        """
        try:
            return call_with_retry(
                lambda: self._request_json(url, params),
                max_attempts=settings.MAX_RETRIES,
                retry_on=SourceUnavailable,
                label=f"{self.name} GET {url}",
                base_delay=float(settings.REQUEST_DELAY),
                backoff_factor=float(settings.RETRY_BACKOFF_FACTOR),
            )
        except RetryExhausted as exc:
            raise SourceUnavailable(str(exc)) from exc

    # -- helpers for subclasses -------------------------------------------

    def parse_listings(self, raw_jobs, parse_one):
        """Normalize a list of raw jobs, skipping the ones that are broken.

        Returns (jobs, skipped_count, errors). This is the guarantee that one
        malformed listing cannot end the run: every listing is parsed inside its
        own try/except.
        """
        jobs, skipped, errors = [], 0, []
        for index, raw in enumerate(raw_jobs):
            try:
                jobs.append(parse_one(raw))
            except Exception as exc:  # noqa: BLE001 - one bad row must not stop the run
                skipped += 1
                message = f"{self.name}: skipped listing #{index}: {exc}"
                logger.info(message)
                # Only the first few are reported to the UI; the rest are logged.
                if len(errors) < 5:
                    errors.append(message)
        return jobs, skipped, errors
