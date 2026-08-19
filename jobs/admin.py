"""Admin registration.

The admin is the inspection tool for this project: when the dashboard shows an
odd job, this is where you check what the source actually sent.
"""

from django.contrib import admin
from django.utils.html import format_html

from .models import IngestionRun, Job


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display = ("title", "company", "location", "source", "job_type", "posted_at", "created_at")
    list_filter = ("source", "job_type", "posted_at", "created_at")
    search_fields = ("title", "company", "location", "external_id")
    date_hierarchy = "posted_at"
    ordering = ("-posted_at",)
    list_per_page = 50
    # Ingestion owns these; editing them by hand would be silently overwritten
    # on the next run, so they are shown read-only instead.
    readonly_fields = ("external_id", "source", "fetched_at", "created_at", "updated_at", "open_link")

    fieldsets = (
        ("Identity", {"fields": ("source", "external_id", "open_link")}),
        ("Content", {"fields": ("title", "company", "location", "job_type", "tags", "description")}),
        ("Links & dates", {"fields": ("job_url", "posted_at", "fetched_at", "created_at", "updated_at")}),
    )

    @admin.display(description="Original listing")
    def open_link(self, obj):
        if not obj.job_url:
            return "-"
        return format_html('<a href="{}" target="_blank" rel="noopener">{}</a>', obj.job_url, obj.job_url)


@admin.register(IngestionRun)
class IngestionRunAdmin(admin.ModelAdmin):
    list_display = (
        "started_at", "success", "source_used", "fallback_used",
        "jobs_fetched", "jobs_inserted", "jobs_updated", "jobs_skipped", "duration_seconds",
    )
    list_filter = ("success", "fallback_used", "source_used", "started_at")
    ordering = ("-started_at",)
    # A run record is history. It is written by the ingestion service and should
    # never be edited afterwards.
    readonly_fields = [field.name for field in IngestionRun._meta.fields]

    def has_add_permission(self, request):
        return False
