"""Tests de resiliencia de infraestructura núcleo (Fase A: A-5 y A-6)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from django.test import Client

from apps.core.services import alerts as alerts_svc

# --- A-5: Telegram con cuerpo hostil -----------------------------------------


class _HostileResponse:
    """HTTP 200 con cuerpo no-JSON (proxy corporativo, HTML de error)."""

    status_code = 200

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        raise ValueError("Expecting value: line 1 column 1 (char 0)")


@pytest.mark.django_db
def test_telegram_non_json_body_never_raises(settings, monkeypatch) -> None:
    """A-5: un 200 con HTML en vez de JSON lanza ValueError en resp.json().

    La alerta jamás debe tumbar al llamador (comandos de cron): devuelve
    False con log, sin excepción.
    """
    settings.TELEGRAM_BOT_TOKEN = "tok"
    settings.TELEGRAM_CHAT_ID = "chat"
    monkeypatch.setattr(alerts_svc.httpx, "post", lambda *a, **kw: _HostileResponse())
    assert alerts_svc.send_telegram_alert("hola") is False


@pytest.mark.django_db
def test_telegram_network_error_never_raises(settings, monkeypatch) -> None:
    """Comportamiento previo preservado: fallo de red → False, sin lanzar."""
    settings.TELEGRAM_BOT_TOKEN = "tok"
    settings.TELEGRAM_CHAT_ID = "chat"

    def boom(*a: object, **kw: object) -> object:
        raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(alerts_svc.httpx, "post", boom)
    assert alerts_svc.send_telegram_alert("hola") is False


# --- A-6: header no-ASCII contra ApiKeyMiddleware ----------------------------


@pytest.mark.django_db
def test_api_key_non_ascii_header_is_401_not_500(settings, client: Client) -> None:
    """A-6: hmac.compare_digest(str, str) lanza TypeError con no-ASCII.

    Un header X-API-Key con caracteres latinos debe responder 401 limpio,
    jamás 500.
    """
    settings.API_KEY = "secreto"
    response = client.get("/other", headers={"X-API-Key": "cláve-ñ"})
    assert response.status_code == 401


@pytest.mark.django_db
def test_api_key_valid_and_wrong_ascii(settings, client: Client) -> None:
    """Regresión: key válida pasa (404 de ruta inexistente), incorrecta en 401."""
    settings.API_KEY = "secreto"
    # 404 = el middleware dejó pasar la petición (la ruta no existe).
    assert client.get("/other", headers={"X-API-Key": "secreto"}).status_code == 404
    assert client.get("/other", headers={"X-API-Key": "mala"}).status_code == 401
