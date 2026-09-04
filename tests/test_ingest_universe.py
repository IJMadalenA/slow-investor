"""F62 — ingesta paralela del universo (endpoint de orquestación WF01)."""

import pytest
from django.test import Client


@pytest.fixture(autouse=True)
def _no_telegram(monkeypatch):
    """El digest Telegram de _notify jamás sale de los tests (los endpoints
    notifican al terminar). Los escenarios de fallo se prueban en su fichero."""
    monkeypatch.setattr("apps.core.api_orchestration.send_telegram_alert", lambda text: True)


@pytest.mark.django_db
def test_ingest_universe_parallel_counts(admin_client: Client, monkeypatch) -> None:
    from apps.core.services import pipeline

    tickers = ["AAA", "BBB", "CCC", "DDD", "EEE"]
    monkeypatch.setattr(
        "apps.core.services.universe.active_universe",
        lambda: {"tickers": tickers, "sources": {}, "total": len(tickers)},
    )

    def ensure_ok(symbol: str) -> list[str]:
        return []

    monkeypatch.setattr(pipeline, "ensure_data", ensure_ok)
    r = admin_client.post("/api/v1/ingest-universe")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 5
    assert body["ok"] == 5
    assert body["failed"] == 0


@pytest.mark.django_db
def test_ingest_universe_partial_failure(admin_client: Client, monkeypatch) -> None:
    """Ticker con errores de ingesta y ticker que explota: contados, no tumbados."""
    from apps.core.services import pipeline

    tickers = ["AAA", "BBB", "CCC"]
    monkeypatch.setattr(
        "apps.core.services.universe.active_universe",
        lambda: {"tickers": tickers, "sources": {}, "total": len(tickers)},
    )

    def ensure(symbol: str) -> list[str]:
        if symbol == "AAA":
            return ["prices: fetch failed"]
        if symbol == "BBB":
            raise RuntimeError("boom de red")
        return []

    monkeypatch.setattr(pipeline, "ensure_data", ensure)
    r = admin_client.post("/api/v1/ingest-universe")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] == 1  # CCC
    assert body["failed"] == 2
    assert any("AAA" in e for e in body["errors"])
    assert any("BBB" in e for e in body["errors"])


@pytest.mark.django_db
def test_ingest_universe_empty(admin_client: Client, monkeypatch) -> None:
    from apps.core.services import pipeline

    monkeypatch.setattr(
        "apps.core.services.universe.active_universe",
        lambda: {"tickers": [], "sources": {}, "total": 0},
    )
    monkeypatch.setattr(
        pipeline,
        "ensure_data",
        lambda symbol: (_ for _ in ()).throw(AssertionError("no debe llamarse")),
    )
    r = admin_client.post("/api/v1/ingest-universe")
    assert r.status_code == 200
    assert r.json() == {"ok": 0, "failed": 0, "errors": [], "total": 0}


@pytest.mark.django_db
def test_ingest_universe_single_flight(admin_client: Client, monkeypatch) -> None:
    """C3: con la ingesta en curso, el 2º POST se salta sin tocar ensure_data."""
    from apps.core import api_orchestration
    from apps.core.services import pipeline

    monkeypatch.setattr(
        "apps.core.services.universe.active_universe",
        lambda: {"tickers": ["AAA"], "sources": {}, "total": 1},
    )
    calls: list[str] = []
    monkeypatch.setattr(pipeline, "ensure_data", lambda symbol: calls.append(symbol) or [])

    api_orchestration._ingest_universe_running.set()
    r = admin_client.post("/api/v1/ingest-universe")
    assert r.status_code == 200
    body = r.json()
    assert body["skipped"] is True
    assert calls == []  # ensure_data jamás tocado
    api_orchestration._ingest_universe_running.clear()

    r2 = admin_client.post("/api/v1/ingest-universe")
    assert r2.status_code == 200
    assert r2.json()["ok"] == 1  # liberado → ejecuta normal
