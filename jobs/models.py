"""Database models for the ingestion service.

Two models:

* Job          - one normalized job listing, whatever source it came from.
* IngestionRun - one execution of the ingestion pipeline, kept so the dashboard
                 can show real historical statistics instead of only the result
                 of the request the user just made.
"""

from django.db import models


class JobSource(models.TextChoices):
    """Sources we are allowed to ingest from.

    Kept as a choices class rather than free text so a typo in a new source
    class cannot silently create a fourth "source" in the database.
    """

    ARBEITNOW = "arbeitnow", "Arbeitnow"
    GREENHOUSE = "greenhouse", "Greenhouse"
    REMOTIVE = "remotive", "Remotive"


class Job(models.Model):
    """A single job listing, normalized into one shape for every source."""

    # Identity ------------------------------------------------------------
    # external_id is the source's own id where one exists, otherwise a
    # deterministic hash built by the normalizer (see normalizer.build_external_id).
    # Together with `source` it is what makes ingestion idempotent: running
    # ingestion twice updates rows instead of duplicating them.
    external_id = models.CharField(max_length=255)
    source = models.CharField(max_length=32, choices=JobSource.choices)

    # Core content --------------------------------------------------------
    title = models.CharField(max_length=300)
    company = models.CharField(max_length=200)
    location = models.CharField(max_length=200, blank=True)
    description = models.TextField(blank=True)
    job_url = models.URLField(max_length=1000)

    # Classification ------------------------------------------------------
    job_type = models.CharField(max_length=100, blank=True)
    # Tags arrive as a list from both APIs. JSONField keeps that shape without
    # a join table; SQLite stores it as JSON text and we only ever filter with
    # an icontains match, which is enough for this dataset size.
    tags = models.JSONField(default=list, blank=True)

    # Timestamps ----------------------------------------------------------
    # posted_at is nullable because some listings have no usable date and we
    # would rather store the job with an unknown date than drop it.
    posted_at = models.DateTimeField(null=True, blank=True)
    fetched_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-posted_at", "-fetched_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["source", "external_id"],
                name="unique_job_per_source",
            )
        ]
        indexes = [
            # Default dashboard ordering.
            models.Index(fields=["-posted_at"], name="job_posted_at_desc_idx"),
            # Dashboard filters.
            models.Index(fields=["source"], name="job_source_idx"),
            models.Index(fields=["job_type"], name="job_type_idx"),
            models.Index(fields=["location"], name="job_location_idx"),
            # Title search is the most common query on the dashboard.
            models.Index(fields=["title"], name="job_title_idx"),
        ]

    def __str__(self):
        return f"{self.title} at {self.company} ({self.source})"

    @property
    def tag_list(self):
        """Tags as a plain list, even if a source ever stores something odd."""
        return self.tags if isinstance(self.tags, list) else []


class IngestionRun(models.Model):
    """Statistics for one ingestion execution.

    Persisted so `GET /api/stats/` can answer "when did this last run and did it
    fall back?" after a page reload, and so a failed run leaves a trace instead
    of vanishing with the HTTP response.
    """

    started_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.FloatField(default=0.0)

    success = models.BooleanField(default=False)
    source_used = models.CharField(max_length=32, blank=True)
    fallback_used = models.BooleanField(default=False)

    jobs_fetched = models.PositiveIntegerField(default=0)
    jobs_inserted = models.PositiveIntegerField(default=0)
    jobs_updated = models.PositiveIntegerField(default=0)
    jobs_skipped = models.PositiveIntegerField(default=0)

    # Every error hit during the run, including ones we recovered from by
    # falling back. Stored so a "successful" run still shows that the primary
    # source was broken.
    errors = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-started_at"]
        indexes = [models.Index(fields=["-started_at"], name="run_started_at_desc_idx")]

    def __str__(self):
        state = "success" if self.success else "failed"
        return f"Run {self.pk} [{state}] via {self.source_used or 'none'}"

    def as_dict(self):
        """Shape returned by the JSON APIs and rendered by the frontend."""
        return {
            "success": self.success,
            "source_used": self.source_used,
            "fallback_used": self.fallback_used,
            "jobs_fetched": self.jobs_fetched,
            "jobs_inserted": self.jobs_inserted,
            "jobs_updated": self.jobs_updated,
            "jobs_skipped": self.jobs_skipped,
            "errors": self.errors if isinstance(self.errors, list) else [],
            "ingestion_duration": round(self.duration_seconds, 2),
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
        }
