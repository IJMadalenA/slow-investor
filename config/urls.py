from django.contrib import admin
from django.http import HttpRequest, JsonResponse
from django.urls import path

from config.admin_views import company_detail, dashboard
from config.api import api


def health(_request: HttpRequest) -> JsonResponse:
    return JsonResponse({"status": "ok"})


urlpatterns = [
    path("admin/dashboard/", admin.site.admin_view(dashboard), name="admin_dashboard"),
    path(
        "admin/panorama/empresa/<str:ticker>/",
        admin.site.admin_view(company_detail),
        name="panorama_company",
    ),
    path("admin/", admin.site.urls),
    path("health", health),
    path("api/v1/", api.urls),
]
