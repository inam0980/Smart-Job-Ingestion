"""URL routes for the jobs app.

/ and /jobs/ intentionally point at the same view: the dashboard *is* the job
listing, and having two near-identical pages would be duplication rather than a
feature.
"""

from django.urls import path

from . import views

app_name = "jobs"

urlpatterns = [
    path("", views.index, name="index"),
    path("jobs/", views.index, name="job_list"),
    path("jobs/<int:pk>/", views.job_detail, name="job_detail"),

    path("api/jobs/", views.api_jobs, name="api_jobs"),
    path("api/stats/", views.api_stats, name="api_stats"),
    path("api/ingest/", views.api_ingest, name="api_ingest"),

    path("health/", views.health, name="health"),
]
