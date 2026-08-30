from __future__ import annotations

import hmac
from collections.abc import Callable

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse


class ApiKeyMiddleware:
    PUBLIC_PATHS = ("/health", "/admin")

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        api_key = settings.API_KEY
        if not api_key or any(request.path.startswith(p) for p in self.PUBLIC_PATHS):
            return self.get_response(request)
        supplied = request.headers.get("X-API-Key", "")
        # Bytes, no str: compare_digest lanza TypeError con no-ASCII (Fase A,
        # A-6) y un header hostil respondería 500 en vez de 401.
        if not hmac.compare_digest(supplied.encode("latin-1"), api_key.encode("utf-8")):
            return JsonResponse({"detail": "Unauthorized"}, status=401)
        return self.get_response(request)
