"""Greenhouse job boards - the secondary source.

Endpoint: https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true

Public, documented, no authentication. Greenhouse hosts the careers page for
thousands of companies and publishes each board as JSON for exactly this kind of
consumption; we read the same feed a company's own careers page reads.

Why this source exists at all: the deployed instance runs on PythonAnywhere,
whose free tier only permits outbound requests to hosts on its allowlist.
`arbeitnow.com` is not on that list, so the primary source can never succeed
there. Rather than fake it or bypass the restriction, a third source that *is*
allowlisted was added - which is precisely the extension point BaseJobSource was
built for: one new file, one entry in DEFAULT_SOURCES, no change to the
ingestion service.

Response shape (fields we rely on):

    {"jobs": [
       {"id": 8653419002,
        "title": "Ad Sales Lead, Central",
        "company_name": "Duolingo",
        "absolute_url": "https://careers.duolingo.com/jobs/8653419002",
        "location": {"name": "Remote - Illinois"},   -> nested, unlike the others
        "departments": [{"name": "Business Development"}],
        "offices": [{"name": "Remote"}],
        "first_published": "2026-07-28T09:47:45-04:00",
        "updated_at": "2026-07-28T11:26:11-04:00",
        "content": "&lt;p&gt;..."}                   -> HTML-*escaped*, see below
    ]}

Two quirks this source has to absorb so the rest of the app does not:
  * `location` is an object, not a string
  * `content` is HTML that has been entity-escaped, so it must be unescaped
    before the normalizer strips tags - otherwise the tags survive as visible
    text like "<p>" in the description.
"""

import html
import logging

from django.conf import settings

from . import normalizer
from .base_source import BaseJobSource, SourceDataError

logger = logging.getLogger(__name__)


class GreenhouseSource(BaseJobSource):
    name = "greenhouse"
    display_name = "Greenhouse"

    def fetch_jobs(self):
        self.skipped = 0
        self.errors = []

        boards = [b for b in settings.GREENHOUSE_BOARDS if b]
        if not boards:
            raise SourceDataError("no Greenhouse boards configured")

        raw_jobs = []
        board_errors = []

        # Each board is a separate company. One board being retired must not
        # cost us the others, so a failure here is collected, not raised.
        for board in boards[: settings.INGESTION_PAGE_LIMIT + 2]:
            url = settings.GREENHOUSE_API_URL.format(board=board)
            try:
                payload = self.get_json(url, params={"content": "true"})
            except Exception as exc:  # noqa: BLE001 - try the remaining boards
                message = f"greenhouse board {board}: {exc}"
                logger.warning("greenhouse: %s", message)
                board_errors.append(message)
                continue

            if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
                board_errors.append(f"greenhouse board {board}: unexpected response shape")
                continue

            for job in payload["jobs"]:
                # Carry the board name so _parse_job can fall back to it when a
                # board omits company_name.
                if isinstance(job, dict):
                    job.setdefault("_board", board)
                raw_jobs.append(job)

        if not raw_jobs:
            raise SourceDataError(
                "no jobs returned from any board" + (f" ({board_errors[0]})" if board_errors else "")
            )

        jobs, skipped, errors = self.parse_listings(raw_jobs, self._parse_job)
        self.skipped = skipped
        self.errors = board_errors[:2] + errors

        if not jobs:
            raise SourceDataError(f"all {len(raw_jobs)} listings were unusable")

        logger.info("greenhouse: %s jobs parsed from %s board(s), %s skipped",
                    len(jobs), len(boards), skipped)
        return jobs

    def _parse_job(self, raw):
        if not isinstance(raw, dict):
            raise ValueError(f"listing is {type(raw).__name__}, expected object")

        location = raw.get("location")
        if isinstance(location, dict):
            location = location.get("name")

        # Departments and offices are the closest thing this API has to tags.
        tags = [d.get("name") for d in (raw.get("departments") or []) if isinstance(d, dict)]
        tags += [o.get("name") for o in (raw.get("offices") or []) if isinstance(o, dict)]

        description = raw.get("content") or ""
        if description:
            # Unescape first: the payload is entity-escaped HTML, so stripping
            # tags before unescaping would leave the markup behind as text.
            description = html.unescape(description)

        company = raw.get("company_name") or str(raw.get("_board", "")).replace("-", " ").title()

        return normalizer.normalize_job(
            source=self.name,
            external_id=raw.get("id"),
            title=raw.get("title"),
            company=company,
            job_url=raw.get("absolute_url"),
            location=location,
            description=description,
            description_is_html=True,
            job_type="",  # Greenhouse does not publish an employment type
            tags=tags,
            # first_published is when the role went live; updated_at only says
            # when the posting was last edited.
            posted_at=raw.get("first_published") or raw.get("updated_at"),
        )
