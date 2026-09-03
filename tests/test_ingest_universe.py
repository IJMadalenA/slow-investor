"""F62 — ingesta paralela del universo (endpoint de orquestación WF01)."""

import pytest
from django.test import Client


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
