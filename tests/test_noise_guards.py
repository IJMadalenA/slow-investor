"""Calmar el ruido de GlitchTip sin perder la señal (Fase Ruido).

Tres curas selladas:
- fingerprinting por familia de guarda en before_send (715 tickers → 2 issues)
- DATA_SCALE baja a warning (la corrección ya se aplicó, vive en el fact)
- fetch_cached congela el fallo 24h (los CIK muertos dejan de cobrar 3 reintentos)
"""

from __future__ import annotations

import pytest

from apps.core.services.client import UpstreamError, fetch_cached

# --- before_send: agrupación por familia -------------------------------------


def _log_event(formatted: str) -> dict:
    return {"logentry": {"formatted": formatted, "message": ""}}


class TestBeforeSend:
    def test_data_scale_gets_family_fingerprint(self) -> None:
        from config.settings.base import _before_send

        event = _log_event("V: DATA_SCALE: statement shares 4.7e8 vs mercado 1.7e9 (x0.28)")
        assert _before_send(event, {}) is event
        assert event["fingerprint"] == ["data-scale"]

    def test_data_corrupted_gets_family_fingerprint(self) -> None:
        from config.settings.base import _before_send

        event = _log_event("GMM: DATA_CORRUPTED: ancla 97.08 a 38.1x del cierre 2.55")
        assert _before_send(event, {}) is event
        assert event["fingerprint"] == ["data-corrupted"]

    def test_upstream_error_gets_family_fingerprint(self) -> None:
        from config.settings.base import _before_send

        event = {"exception": {"values": [{"type": "UpstreamError", "value": "fetch failed"}]}}
        assert _before_send(event, {}) is event
        assert event["fingerprint"] == ["dei-upstream"]

    def test_real_crash_passes_untouched(self) -> None:
        from config.settings.base import _before_send

        event = {"exception": {"values": [{"type": "ValueError", "value": "boom"}]}}
        assert _before_send(event, {}) is event
        assert "fingerprint" not in event


# --- fetch_cached: fallo en frío 24h -----------------------------------------


class _Fake404Error(Exception):
    """Error de red con status 404 (httpx/requests ambas cuelgan .response)."""

    def __init__(self) -> None:
        super().__init__("not found")
        self.response = type("R", (), {"status_code": 404})()


class TestFetchCachedFailureFreeze:
    def test_404_pays_once_per_day(self, monkeypatch) -> None:
        """Un 404 es permanente: ni reintentos ni repeticiones por día."""
        from apps.core.services import client as client_mod
        from tests.test_ingestion_resilience import FakeCache

        cache = FakeCache()
        monkeypatch.setattr(client_mod, "cache", cache)
        calls: list[int] = []

        def gone() -> list[int]:
            calls.append(1)
            raise _Fake404Error()

        with pytest.raises(UpstreamError):
            fetch_cached("k:404", gone, ttl=3600, retries=3, base_delay=0.0)
        assert len(calls) == 1  # 404: cero reintentos, cero backoff

        with pytest.raises(UpstreamError):
            fetch_cached("k:404", gone, ttl=3600, retries=3, base_delay=0.0)
        assert len(calls) == 1  # el congelador se traga la repetición: cero red
        assert cache.ttls["k:404:fail"] == 86_400

    def test_network_blip_retries_but_freezes(self, monkeypatch) -> None:
        from apps.core.services import client as client_mod
        from tests.test_ingestion_resilience import FakeCache

        cache = FakeCache()
        monkeypatch.setattr(client_mod, "cache", cache)
        calls: list[int] = []

        def dead() -> list[int]:
            calls.append(1)
            raise OSError("connection reset")

        with pytest.raises(UpstreamError):
            fetch_cached("k:red", dead, ttl=3600, retries=2, base_delay=0.0)
        assert len(calls) == 2  # un fallo transitorio aún merece reintentos

        with pytest.raises(UpstreamError):
            fetch_cached("k:red", dead, ttl=3600, retries=2, base_delay=0.0)
        assert len(calls) == 2  # la repetición sale del congelador
