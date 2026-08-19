"""Root URL configuration.

All application routes live in jobs/urls.py so the project package stays thin.
"""

from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("jobs.urls")),
]
