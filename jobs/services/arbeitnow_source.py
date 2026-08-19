"""Arbeitnow - the primary source.

Endpoint: https://www.arbeitnow.com/api/job-board-api

Public, documented, no authentication, no CAPTCHA, no scraping of rendered
pages. We call the JSON endpoint the site publishes for exactly this purpose.

Response shape (fields we rely on):

    {
      "data": [
        {
          "slug": "...",              -> external_id (stable per listing)
          "company_name": "...",      -> company
          "title": "...",
          "description": "<p>..</p>", -> HTML, stripped by the normalizer
          "remote": true,
          "url": "...",
          "tags": ["..."],
          "job_types": ["full time"], -> job_type (first entry)
          "location": "...",
          "created_at": 1712345678     -> unix seconds
        }
      ],
      "links": {...}, "meta": {...}
    }

Everything here is defensive: `data` may be missing, may not be a list, and any
individual listing may be a string, a null, or missing every field. None of that
is allowed to raise past `fetch_jobs`.
"""

import logging

from django.conf import settings

from . import normalizer
from .base_source import BaseJobSource, SourceDataError

logger = logging.getLogger(__name__)


class ArbeitnowSource(BaseJobSource):
    name = "arbeitnow"
    display_name = "Arbeitnow"

    def fetch_jobs(self):
        raw_jobs = []
        self.skipped = 0
        self.errors = []

        # Arbeitnow paginates with ?page=N. We take a small, configurable number
        # of pages rather than walking the whole board, because the dashboard
        # only needs recent listings and the API is a free service.
        for page in range(1, settings.INGESTION_PAGE_LIMIT + 1):
            payload = self.get_json(settings.ARBEITNOW_API_URL, params={"page": page})

            if not isinstance(payload, dict):
                raise SourceDataError(f"expected a JSON object, got {type(payload).__name__}")

            data = payload.get("data")
            if data is None:
                raise SourceDataError("response has no 'data' key - API shape changed")
            if not isinstance(data, list):
                raise SourceDataError(f"'data' is {type(data).__name__}, expected list")

            if not data:
                # An empty page just means we reached the end of the board.
                logger.info("arbeitnow: page %s empty, stopping pagination", page)
                break

            raw_jobs.extend(data)

        if not raw_jobs:
            # A source that returns zero jobs is a failed source, not an empty
            # success - otherwise a silently broken API would look healthy.
            raise SourceDataError("no jobs returned")

        jobs, skipped, errors = self.parse_listings(raw_jobs, self._parse_job)
        self.skipped = skipped
        self.errors = errors

        if not jobs:
            raise SourceDataError(f"all {len(raw_jobs)} listings were unusable")

        logger.info("arbeitnow: %s jobs parsed, %s skipped", len(jobs), skipped)
        return jobs

    def _parse_job(self, raw):
        """Map one Arbeitnow listing onto the internal shape.

        Raises so `parse_listings` can skip this one listing and continue.
        """
        if not isinstance(raw, dict):
            raise ValueError(f"listing is {type(raw).__name__}, expected object")

        # Arbeitnow marks remote roles with a boolean rather than a location
        # string, so make that visible in the location the user sees.
        location = raw.get("location") or ""
        if raw.get("remote") and "remote" not in str(location).lower():
            location = f"{location} (Remote)".strip() if location else "Remote"

        job_types = raw.get("job_types")
        job_type = job_types[0] if isinstance(job_types, list) and job_types else ""

        return normalizer.normalize_job(
            source=self.name,
            external_id=raw.get("slug"),
            title=raw.get("title"),
            company=raw.get("company_name"),
            job_url=raw.get("url"),
            location=location,
            description=raw.get("description"),
            description_is_html=True,
            job_type=job_type,
            tags=raw.get("tags"),
            posted_at=raw.get("created_at"),
        )
