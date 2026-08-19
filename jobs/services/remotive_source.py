"""Remotive - the fallback source.

Endpoint: https://remotive.com/api/remote-jobs

Also public and key-free. Remotive asks API users to cache results and not poll
aggressively, which is exactly what REQUEST_DELAY and the manual "Run Ingestion"
trigger give us - there is no background polling in this app.

Response shape (fields we rely on):

    {
      "0-legal-notice": "...",
      "job-count": 1234,
      "jobs": [
        {
          "id": 123456,                       -> external_id
          "url": "https://remotive.com/...",
          "title": "...",
          "company_name": "...",              -> company (same name as Arbeitnow)
          "category": "Software Development", -> becomes a tag
          "job_type": "full_time",            -> job_type, underscores cleaned
          "candidate_required_location": "Worldwide",  -> location
          "publication_date": "2024-05-01T10:00:00",   -> ISO string, not unix
          "description": "<p>...</p>",
          "tags": ["python"]
        }
      ]
    }

The two APIs differ in three ways that matter, and each is handled here rather
than in the ingestion service: the list key (`jobs` vs `data`), the date format
(ISO string vs unix int), and the job_type spelling (`full_time` vs `full time`).
"""

import logging

from django.conf import settings

from . import normalizer
from .base_source import BaseJobSource, SourceDataError

logger = logging.getLogger(__name__)


class RemotiveSource(BaseJobSource):
    name = "remotive"
    display_name = "Remotive"

    # Remotive returns the whole board in one response, so we cap it instead of
    # paginating. 100 per configured page keeps a run small and predictable.
    JOBS_PER_PAGE = 100

    def fetch_jobs(self):
        self.skipped = 0
        self.errors = []

        limit = self.JOBS_PER_PAGE * max(1, settings.INGESTION_PAGE_LIMIT)
        payload = self.get_json(settings.REMOTIVE_API_URL, params={"limit": limit})

        if not isinstance(payload, dict):
            raise SourceDataError(f"expected a JSON object, got {type(payload).__name__}")

        raw_jobs = payload.get("jobs")
        if raw_jobs is None:
            raise SourceDataError("response has no 'jobs' key - API shape changed")
        if not isinstance(raw_jobs, list):
            raise SourceDataError(f"'jobs' is {type(raw_jobs).__name__}, expected list")
        if not raw_jobs:
            raise SourceDataError("no jobs returned")

        # The API ignores `limit` on some deployments, so enforce it locally too.
        raw_jobs = raw_jobs[:limit]

        jobs, skipped, errors = self.parse_listings(raw_jobs, self._parse_job)
        self.skipped = skipped
        self.errors = errors

        if not jobs:
            raise SourceDataError(f"all {len(raw_jobs)} listings were unusable")

        logger.info("remotive: %s jobs parsed, %s skipped", len(jobs), skipped)
        return jobs

    def _parse_job(self, raw):
        if not isinstance(raw, dict):
            raise ValueError(f"listing is {type(raw).__name__}, expected object")

        # "full_time" reads badly in a UI filter next to Arbeitnow's "full time".
        job_type = str(raw.get("job_type") or "").replace("_", " ").strip()

        # Category is a useful facet that Arbeitnow does not have; folding it
        # into tags keeps both sources in the same field set.
        tags = list(raw.get("tags") or []) if isinstance(raw.get("tags"), list) else []
        category = raw.get("category")
        if category:
            tags.insert(0, category)

        return normalizer.normalize_job(
            source=self.name,
            external_id=raw.get("id"),
            title=raw.get("title"),
            company=raw.get("company_name"),
            job_url=raw.get("url"),
            location=raw.get("candidate_required_location"),
            description=raw.get("description"),
            description_is_html=True,
            job_type=job_type,
            tags=tags,
            posted_at=raw.get("publication_date"),
        )
