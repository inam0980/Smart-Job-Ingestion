"""HTML pages and JSON endpoints.

The page views and the JSON API share one filtering function, `filter_jobs`, so
the server-rendered first page and the JavaScript-filtered results can never
disagree about what "source=remotive" means.

The dashboard is server-rendered first and enhanced by JavaScript afterwards:
open it with JavaScript disabled and the job list, filters and pagination still
work through plain query strings. JS then takes over to avoid full page reloads.
"""

import logging

from django.core.paginator import Paginator
from django.db import DatabaseError
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET, require_POST

from .models import IngestionRun, Job, JobSource
from .services.ingestion_service import run_ingestion

logger = logging.getLogger(__name__)

DEFAULT_PAGE_SIZE = 12
MAX_PAGE_SIZE = 50


# ---------------------------------------------------------------------------
# Shared query helpers
# ---------------------------------------------------------------------------

def filter_jobs(params):
    """Build the job queryset from request query parameters.

    All inputs are treated as untrusted text. They are only ever used through
    the ORM (which parameterises the SQL), trimmed, and length-capped so a
    multi-megabyte `q` cannot be used to make the database do pointless work.
    """
    queryset = Job.objects.all()

    search = (params.get("q") or "").strip()[:120]
    location = (params.get("location") or "").strip()[:120]
    source = (params.get("source") or "").strip()[:32]
    job_type = (params.get("job_type") or "").strip()[:100]

    if search:
        # Title is the primary target, but matching company too is what users
        # expect when they type "Google" into a job search box.
        queryset = queryset.filter(Q(title__icontains=search) | Q(company__icontains=search))
    if location:
        queryset = queryset.filter(location__icontains=location)
    if source in dict(JobSource.choices):
        # Only accept a known source; an unknown value would silently return
        # zero results and look like a bug.
        queryset = queryset.filter(source=source)
    if job_type:
        queryset = queryset.filter(job_type__icontains=job_type)

    # Newest first by default. Jobs with no usable date sort last rather than
    # first, which is what "-posted_at" alone would do on SQLite.
    if (params.get("sort") or "") == "oldest":
        queryset = queryset.order_by("posted_at", "fetched_at")
    else:
        queryset = queryset.order_by("-posted_at", "-fetched_at")

    return queryset, {
        "q": search,
        "location": location,
        "source": source if source in dict(JobSource.choices) else "",
        "job_type": job_type,
        "sort": "oldest" if (params.get("sort") or "") == "oldest" else "newest",
    }


def paginate(queryset, params):
    try:
        page_size = int(params.get("page_size", DEFAULT_PAGE_SIZE))
    except (TypeError, ValueError):
        page_size = DEFAULT_PAGE_SIZE
    page_size = max(1, min(page_size, MAX_PAGE_SIZE))

    paginator = Paginator(queryset, page_size)
    try:
        page_number = int(params.get("page", 1))
    except (TypeError, ValueError):
        page_number = 1
    # get_page clamps out-of-range pages instead of raising, so a bookmarked
    # ?page=999 shows the last page rather than a 404.
    page = paginator.get_page(page_number)
    return page, {
        "page": page.number,
        "pages": paginator.num_pages,
        "page_size": page_size,
        "total": paginator.count,
        "has_next": page.has_next(),
        "has_previous": page.has_previous(),
    }


def serialize_job(job):
    """One job as JSON. Description is truncated: the card does not need 20KB."""
    return {
        "id": job.pk,
        "title": job.title,
        "company": job.company,
        "location": job.location,
        "source": job.source,
        "source_label": job.get_source_display(),
        "job_type": job.job_type,
        "tags": job.tag_list[:6],
        "job_url": job.job_url,
        "detail_url": f"/jobs/{job.pk}/",
        "posted_at": job.posted_at.isoformat() if job.posted_at else None,
        "description": job.description[:220],
    }


def build_facets():
    """Distinct values for the filter dropdowns, taken from real stored data.

    Built from the database rather than hard-coded, so the filters stay correct
    when a source starts sending a new job type.
    """
    job_types = (
        Job.objects.exclude(job_type="")
        .values_list("job_type", flat=True)
        .distinct()
        .order_by("job_type")[:40]
    )
    locations = (
        Job.objects.exclude(location="")
        .values("location")
        .annotate(count=Count("id"))
        .order_by("-count")[:40]
    )
    sources = (
        Job.objects.values("source").annotate(count=Count("id")).order_by("-count")
    )
    labels = dict(JobSource.choices)
    return {
        "job_types": list(job_types),
        "locations": [row["location"] for row in locations],
        "sources": [
            {
                "value": row["source"],
                "label": labels.get(row["source"], row["source"]),
                "count": row["count"],
            }
            for row in sources
        ],
    }


def build_stats():
    """Everything the dashboard header shows."""
    last_run = IngestionRun.objects.first()
    facets = build_facets()
    return {
        "total_jobs": Job.objects.count(),
        "source_count": len(facets["sources"]),
        "sources": facets["sources"],
        "last_run": last_run.as_dict() if last_run else None,
        "facets": facets,
    }


# ---------------------------------------------------------------------------
# HTML pages
# ---------------------------------------------------------------------------

@require_GET
def index(request):
    """Dashboard. Also serves /jobs/ - same view, same filters, same template."""
    queryset, applied = filter_jobs(request.GET)
    page, pagination = paginate(queryset, request.GET)
    return render(request, "jobs/index.html", {
        "jobs": page.object_list,
        "pagination": pagination,
        "filters": applied,
        "stats": build_stats(),
    })


@require_GET
def job_detail(request, pk):
    job = get_object_or_404(Job, pk=pk)
    return render(request, "jobs/job_detail.html", {"job": job})


# ---------------------------------------------------------------------------
# JSON API
# ---------------------------------------------------------------------------

@require_GET
def api_jobs(request):
    queryset, applied = filter_jobs(request.GET)
    page, pagination = paginate(queryset, request.GET)
    return JsonResponse({
        "results": [serialize_job(job) for job in page.object_list],
        "pagination": pagination,
        "filters": applied,
    })


@require_GET
def api_stats(request):
    return JsonResponse(build_stats())


@require_POST
def api_ingest(request):
    """Trigger one ingestion run.

    POST-only and CSRF-protected: it changes server state and calls external
    APIs, so it must not be triggerable by a GET from a random page.

    Returns HTTP 502 when every source failed, so the failure is visible to
    anything reading status codes, while the body keeps the same shape either
    way for the frontend.
    """
    try:
        result = run_ingestion()
    except Exception as exc:  # noqa: BLE001 - the endpoint must never 500 silently
        logger.exception("ingest endpoint failed: %s", exc)
        return JsonResponse(
            {"success": False, "errors": [f"unexpected server error: {exc}"]},
            status=500,
        )

    result["stats"] = build_stats()
    return JsonResponse(result, status=200 if result.get("success") else 502)


@require_GET
def health(request):
    """Liveness probe for the deployment platform.

    Touches the database, because a process that is running but cannot reach
    its database is not healthy in any useful sense.
    """
    try:
        job_count = Job.objects.count()
    except DatabaseError as exc:
        logger.error("health check failed: %s", exc)
        return JsonResponse({"status": "unhealthy", "database": str(exc)}, status=503)
    return JsonResponse({"status": "healthy", "database": "ok", "jobs": job_count})
