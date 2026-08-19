"""Turns whatever a source returns into one internal shape.

Sources differ in field names (`company_name` vs `company`), date formats (unix
integer vs ISO string), and content (HTML description vs plain text). Sources map
their own field names; this module owns the shared hygiene that every source
needs: trimming, HTML stripping, length limits, date parsing, tag cleanup, and a
deterministic id for sources that do not supply a stable one.

Anything that cannot be salvaged raises InvalidJobError, which the caller counts
as `jobs_skipped` and keeps going. One bad job never stops a run.
"""

import hashlib
import html
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from django.utils.dateparse import parse_date, parse_datetime
from django.utils.html import strip_tags

logger = logging.getLogger(__name__)

# Mirrors the max_length values on the Job model. Truncating here means a long
# value from a source can never raise a database error mid-run.
MAX_TITLE = 300
MAX_COMPANY = 200
MAX_LOCATION = 200
MAX_JOB_TYPE = 100
MAX_URL = 1000
MAX_DESCRIPTION = 20000
MAX_TAGS = 15


class InvalidJobError(ValueError):
    """A raw job that cannot be turned into a usable record."""


@dataclass
class NormalizedJob:
    """The single internal job shape every source produces."""

    external_id: str
    title: str
    company: str
    job_url: str
    source: str
    location: str = ""
    description: str = ""
    job_type: str = ""
    tags: list = field(default_factory=list)
    posted_at: datetime = None

    def as_model_fields(self):
        """Field values for Job.objects.update_or_create(defaults=...)."""
        return {
            "title": self.title,
            "company": self.company,
            "location": self.location,
            "description": self.description,
            "job_url": self.job_url,
            "job_type": self.job_type,
            "tags": self.tags,
            "posted_at": self.posted_at,
        }


def clean_text(value, max_length=None, strip_html=False):
    """Coerce anything to a trimmed string, optionally de-HTML-ed and truncated.

    Sources send None, numbers, nested dicts and HTML fragments in fields that
    are documented as strings, so nothing here assumes the input type.
    """
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = ", ".join(str(item) for item in value if item)
    elif not isinstance(value, str):
        value = str(value)

    if strip_html:
        value = strip_tags(value)
    value = html.unescape(value)
    # Collapse the whitespace that HTML stripping leaves behind.
    value = " ".join(value.split())

    if max_length and len(value) > max_length:
        value = value[:max_length].rstrip()
    return value


def parse_timestamp(value):
    """Best-effort date parsing. Returns an aware UTC datetime or None.

    Handles the three formats we actually see:
      * unix seconds as int or numeric string (Arbeitnow `created_at`)
      * ISO 8601 with or without timezone (Remotive `publication_date`)
      * plain date strings

    A date we cannot read is not a reason to drop a job, so this returns None
    rather than raising, and `posted_at` on the model is nullable.
    """
    if value in (None, "", []):
        return None

    # Unix timestamp, as a number or a string of digits.
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().lstrip("-").isdigit()):
        try:
            return datetime.fromtimestamp(int(value), tz=timezone.utc)
        except (ValueError, OSError, OverflowError):
            return None

    if not isinstance(value, str):
        return None

    text = value.strip()
    try:
        parsed = parse_datetime(text)
        if parsed is None:
            date_only = parse_date(text)
            parsed = (
                datetime(date_only.year, date_only.month, date_only.day)
                if date_only
                else None
            )
    except ValueError:
        return None

    if parsed is None:
        return None
    if parsed.tzinfo is None:
        # Both APIs publish UTC; assume UTC rather than the server local zone.
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def normalize_tags(values):
    """Clean a tag list: strings only, trimmed, de-duplicated, capped."""
    if not values:
        return []
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple, set)):
        return []

    cleaned = []
    for item in values:
        tag = clean_text(item, max_length=50)
        if tag and tag.lower() not in {existing.lower() for existing in cleaned}:
            cleaned.append(tag)
        if len(cleaned) >= MAX_TAGS:
            break
    return cleaned


def build_external_id(source, *parts):
    """Deterministic fallback id for sources without a stable identifier.

    Hashing the URL (plus title/company as a tiebreaker) gives the same id for
    the same listing on every run, which is what keeps `update_or_create` from
    inserting duplicates. It is content-derived, so if the source silently
    changes the URL of a listing we will treat it as a new job - an accepted
    trade-off, documented in the README.
    """
    seed = "|".join(str(part).strip().lower() for part in parts if part)
    digest = hashlib.sha256(f"{source}|{seed}".encode("utf-8")).hexdigest()
    return f"{source}-{digest[:32]}"


def normalize_job(
    *,
    source,
    title,
    company,
    job_url,
    external_id=None,
    location=None,
    description=None,
    job_type=None,
    tags=None,
    posted_at=None,
    description_is_html=False,
):
    """Build a NormalizedJob from already-mapped source values.

    Raises InvalidJobError when the record is not worth storing. The bar is
    deliberately low - a title and a working link - because a listing missing
    its location is still useful to a job seeker, while a listing with no link
    is not.
    """
    clean_title = clean_text(title, MAX_TITLE, strip_html=True)
    clean_url = clean_text(job_url, MAX_URL)

    if not clean_title:
        raise InvalidJobError("missing title")
    if not clean_url.startswith(("http://", "https://")):
        raise InvalidJobError(f"missing or invalid job_url: {clean_url[:80]!r}")

    clean_company = clean_text(company, MAX_COMPANY, strip_html=True) or "Unknown company"

    resolved_id = clean_text(external_id, 255) or build_external_id(
        source, clean_url, clean_title, clean_company
    )

    return NormalizedJob(
        external_id=resolved_id,
        source=source,
        title=clean_title,
        company=clean_company,
        job_url=clean_url,
        location=clean_text(location, MAX_LOCATION, strip_html=True),
        description=clean_text(description, MAX_DESCRIPTION, strip_html=description_is_html),
        job_type=clean_text(job_type, MAX_JOB_TYPE),
        tags=normalize_tags(tags),
        posted_at=parse_timestamp(posted_at),
    )
