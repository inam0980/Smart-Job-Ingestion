"""Orchestrates one ingestion run.

The flow, and the reason for each step:

    1. try the primary source (Arbeitnow)
    2. if it fails after its retries, try the next source in the chain
       (Greenhouse, then Remotive)
    3. save whatever came back, one job at a time
    4. record statistics, including errors we recovered from

It contains no knowledge of any API: it asks a source for NormalizedJob objects
and writes them. That is what made adding Greenhouse a new file plus one entry
in SOURCE_REGISTRY, with nothing below this line changing.

Failure semantics that matter:

* Every source failing  -> success=False. We never report a successful run with
  zero data, because "ingestion succeeded, 0 jobs" is how broken pipelines hide.
* A single job failing to save -> counted in jobs_skipped, run continues.
* The database failing entirely -> success=False with the error reported.
"""

import logging
from datetime import timezone as dt_timezone

from django.conf import settings
from django.db import DatabaseError, transaction
from django.utils import timezone

from ..models import IngestionRun, Job
from .arbeitnow_source import ArbeitnowSource
from .base_source import SourceError
from .greenhouse_source import GreenhouseSource
from .remotive_source import RemotiveSource

logger = logging.getLogger(__name__)

# Every source the app knows how to talk to. Adding a fourth means adding one
# class and one entry here - the code below never mentions a source by name.
SOURCE_REGISTRY = {
    ArbeitnowSource.name: ArbeitnowSource,
    GreenhouseSource.name: GreenhouseSource,
    RemotiveSource.name: RemotiveSource,
}

# Order matters: index 0 is primary, everything after it is a fallback.
DEFAULT_SOURCES = [ArbeitnowSource, GreenhouseSource, RemotiveSource]


def configured_sources():
    """Resolve INGESTION_SOURCES into source classes.

    Unknown names are ignored with a warning rather than crashing ingestion, and
    an empty or fully invalid setting falls back to the built-in order, so a
    typo in an environment variable cannot take the pipeline down.
    """
    names = getattr(settings, "INGESTION_SOURCES", None) or []
    resolved = []
    for name in names:
        source = SOURCE_REGISTRY.get(name)
        if source is None:
            logger.warning("ingestion: unknown source %r in INGESTION_SOURCES, ignoring", name)
        elif source not in resolved:
            resolved.append(source)
    return resolved or DEFAULT_SOURCES


class IngestionService:
    def __init__(self, sources=None):
        self.source_classes = sources or configured_sources()

    def run(self):
        """Execute one ingestion and return the statistics dict."""
        started_at = timezone.now()
        errors = []
        jobs = []
        source_used = ""
        fallback_used = False
        source_skipped = 0

        # -- fetch: primary first, then fallbacks ---------------------------
        for index, source_class in enumerate(self.source_classes):
            source = source_class()
            label = source.get_source_name()
            try:
                logger.info("ingestion: trying source %s", label)
                jobs = source.fetch_jobs()
                source_used = label
                fallback_used = index > 0
                source_skipped = getattr(source, "skipped", 0)
                errors.extend(getattr(source, "errors", []))
                break
            except SourceError as exc:
                # Expected failure mode: record it and try the next source.
                message = f"{label}: {exc}"
                logger.warning("ingestion: %s", message)
                errors.append(message)
            except Exception as exc:  # noqa: BLE001 - a bug in one source must not kill the run
                message = f"{label}: unexpected error: {exc.__class__.__name__}: {exc}"
                logger.exception("ingestion: %s", message)
                errors.append(message)

        if not jobs:
            # Every source failed. Report honestly rather than returning success.
            return self._finish(
                started_at=started_at,
                success=False,
                source_used=source_used,
                fallback_used=fallback_used,
                fetched=0,
                inserted=0,
                updated=0,
                skipped=source_skipped,
                errors=errors or ["all sources failed"],
            )

        # -- save ------------------------------------------------------------
        try:
            inserted, updated, save_skipped, save_errors = self._save(jobs)
        except DatabaseError as exc:
            # The database itself is unusable (locked, disk full, migration
            # missing). Nothing was reliably written, so this is not a success.
            message = f"database error: {exc}"
            logger.exception("ingestion: %s", message)
            errors.append(message)
            return self._finish(
                started_at=started_at,
                success=False,
                source_used=source_used,
                fallback_used=fallback_used,
                fetched=len(jobs),
                inserted=0,
                updated=0,
                skipped=source_skipped,
                errors=errors,
            )

        errors.extend(save_errors)

        return self._finish(
            started_at=started_at,
            success=True,
            source_used=source_used,
            fallback_used=fallback_used,
            fetched=len(jobs) + source_skipped,
            inserted=inserted,
            updated=updated,
            skipped=source_skipped + save_skipped,
            errors=errors,
        )

    # ------------------------------------------------------------------

    def _save(self, jobs):
        """Insert or update each job. Deduplication happens here.

        `update_or_create` on (source, external_id) is the whole dedup strategy:
        the same listing seen twice updates the existing row, so running
        ingestion repeatedly is safe and job_url stays stable for bookmarks.

        Duplicates *within* one payload are collapsed first, because two
        update_or_create calls for the same key in one run would report one
        insert and one update for what is really a single job.
        """
        inserted = updated = skipped = 0
        errors = []
        seen_keys = set()

        for job in jobs:
            key = (job.source, job.external_id)
            if key in seen_keys:
                skipped += 1
                continue
            seen_keys.add(key)

            try:
                # Each job is its own transaction: a constraint violation on one
                # row does not roll back the jobs already written.
                with transaction.atomic():
                    _, created = Job.objects.update_or_create(
                        source=job.source,
                        external_id=job.external_id,
                        defaults={**job.as_model_fields(), "fetched_at": timezone.now()},
                    )
                if created:
                    inserted += 1
                else:
                    updated += 1
            except DatabaseError:
                # Re-raised so run() can distinguish "the database is broken"
                # from "this one row is bad".
                raise
            except Exception as exc:  # noqa: BLE001
                skipped += 1
                message = f"failed to save {job.external_id}: {exc}"
                logger.warning("ingestion: %s", message)
                if len(errors) < 5:
                    errors.append(message)

        return inserted, updated, skipped, errors

    def _finish(self, *, started_at, success, source_used, fallback_used,
                fetched, inserted, updated, skipped, errors):
        """Persist the run and return its dict form.

        Statistics are written to the database before being returned so that
        `GET /api/stats/` can show the last run after a page reload, and so a
        failed run leaves evidence.
        """
        completed_at = timezone.now()
        duration = (completed_at - started_at).total_seconds()

        record = IngestionRun(
            started_at=started_at,
            completed_at=completed_at,
            duration_seconds=duration,
            success=success,
            source_used=source_used,
            fallback_used=fallback_used,
            jobs_fetched=fetched,
            jobs_inserted=inserted,
            jobs_updated=updated,
            jobs_skipped=skipped,
            errors=errors[:20],
        )
        try:
            record.save()
        except DatabaseError as exc:
            # If even the audit row cannot be written, still return the stats to
            # the caller rather than turning a partial success into a 500.
            logger.exception("ingestion: could not persist run record: %s", exc)
            record.started_at = started_at.astimezone(dt_timezone.utc)

        return record.as_dict()


def run_ingestion(sources=None):
    """Convenience entry point used by the view, tests and the shell."""
    return IngestionService(sources=sources).run()
