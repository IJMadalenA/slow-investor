"""Pacing de SEC (auditoría 2026-10-19): el sweep mensual con 5 workers
tripeó el fair-access de data.sec.gov — 849 fallos el 1 y 2 de octubre.

fetch_cached infiere el proveedor del prefijo de la cache_key y duerme el
delay del proveedor ANTES de la primera red (solo en miss, jamás en hit).
"""

from __future__ import annotations

from apps.core.services.client import RATE_LIMIT_DELAYS, fetch_cached


def test_sec_delay_declared() -> None:
    assert RATE_LIMIT_DELAYS["sec"] > 0


def test_sec_key_sleeps_on_miss(monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("apps.core.services.client.time.sleep", sleeps.append)

    fetch_cached("openbb:sec:company_filings:TEST", lambda: [{"ok": 1}], ttl=1)

    assert sleeps == [RATE_LIMIT_DELAYS["sec"]]


def test_dei_key_sleeps_on_miss(monkeypatch) -> None:
    """sec:dei_shares (httpx directo a data.sec.gov) también paced."""
    sleeps: list[float] = []
    monkeypatch.setattr("apps.core.services.client.time.sleep", sleeps.append)

    fetch_cached("sec:dei_shares:0001699136", lambda: {"ok": 1}, ttl=1)

    assert sleeps == [RATE_LIMIT_DELAYS["sec"]]


def test_non_sec_key_no_pacing(monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("apps.core.services.client.time.sleep", sleeps.append)

    fetch_cached("openbb:prices:historical:TEST:2024:2025", list, ttl=1)

    assert sleeps == []


def test_cache_hit_skips_pacing(monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("apps.core.services.client.time.sleep", sleeps.append)

    fetch_cached("openbb:sec:company_filings:HIT", lambda: [{"ok": 1}], ttl=60)
    fetch_cached("openbb:sec:company_filings:HIT", lambda: [{"ok": 1}], ttl=60)

    assert len(sleeps) == 1  # solo el miss; el hit es instantáneo
