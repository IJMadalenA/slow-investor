from django.contrib import admin
from django.http import HttpRequest, JsonResponse
from django.urls import path

from config.admin_views import calendar_view, company_detail, dashboard, evaluate_view, radar_view
from config.api import api


def health(_request: HttpRequest) -> JsonResponse:
    return JsonResponse({"status": "ok"})


urlpatterns = [
    path("admin/dashboard/", admin.site.admin_view(dashboard), name="admin_dashboard"),
    path("admin/radar/", admin.site.admin_view(radar_view), name="admin_radar"),
    path("admin/calendar/", admin.site.admin_view(calendar_view), name="admin_calendar"),
    path("admin/evaluate/", admin.site.admin_view(evaluate_view), name="admin_evaluate"),
    path(
        "admin/panorama/empresa/<str:ticker>/",
        admin.site.admin_view(company_detail),
        name="panorama_company",
    ),
    path("admin/", admin.site.urls),
    path("health", health),
    path("api/v1/", api.urls),
]
