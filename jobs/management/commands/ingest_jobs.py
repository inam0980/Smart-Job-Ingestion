"""Run ingestion from the command line.

Used by the deployment build step to seed the database, and useful for testing
a source without going through the browser:

    python manage.py ingest_jobs
"""

import json

from django.core.management.base import BaseCommand

from jobs.services.ingestion_service import run_ingestion


class Command(BaseCommand):
    help = "Fetch jobs from the configured sources and store them."

    def handle(self, *args, **options):
        result = run_ingestion()
        self.stdout.write(json.dumps(result, indent=2))

        if not result["success"]:
            # Non-zero exit so a failed seed is visible in build logs and CI.
            self.stderr.write(self.style.ERROR("Ingestion failed."))
            return

        style = self.style.WARNING if result["fallback_used"] else self.style.SUCCESS
        self.stdout.write(style(
            f"{result['jobs_inserted']} inserted, {result['jobs_updated']} updated "
            f"via {result['source_used']}"
        ))
