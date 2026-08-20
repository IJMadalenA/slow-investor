"""Tests de la ingesta del mapa de entidades SEC (F33).

Los mocks replican EXACTAMENTE la respuesta real de
company_tickers_exchange.json: {"fields": [...], "data": [[...], ...]}.
"""

from __future__ import annotations

from io import StringIO

import httpx
import pytest
import respx
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.core.services.client import UpstreamError
from apps.filings.models import Company
from apps.filings.services import sec_tickers as svc

ENTITIES_URL = "https://www.sec.gov/files/company_tickers_exchange.json"

SAMPLE = {
    "fields": ["cik", "name", "ticker", "exchange"],
    "data": [
        [320193, "Apple Inc.", "AAPL", "Nasdaq"],
        [789019, "Microsoft Corp", "MSFT", "Nasdaq"],
    ],
}


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    from django.core.cache import cache

    cache.clear()


@respx.mock
def test_fetch_entity_map_parses_real_sec_shape() -> None:
    respx.get(ENTITIES_URL).mock(return_value=httpx.Response(200, json=SAMPLE))
    entities = svc.fetch_entity_map()
    assert entities["AAPL"] == svc.EntityEntry(
        name="Apple Inc.", cik="0000320193", exchange="Nasdaq"
    )
    assert entities["MSFT"].name == "Microsoft Corp"


@respx.mock
def test_fetch_entity_map_sends_institutional_ua() -> None:
    respx.get(ENTITIES_URL).mock(return_value=httpx.Response(200, json=SAMPLE))
    svc.fetch_entity_map()
    assert "slow-investor" in respx.calls[0].request.headers["User-Agent"]


@respx.mock
def test_fetch_entity_map_tolerates_column_reorder() -> None:
    """Los índices se derivan de fields: un cambio de orden no rompe el parseo."""
    payload = {
        "fields": ["ticker", "exchange", "name", "cik"],
        "data": [["AAPL", "Nasdaq", "Apple Inc.", 320193]],
    }
    respx.get(ENTITIES_URL).mock(return_value=httpx.Response(200, json=payload))
    entities = svc.fetch_entity_map()
    assert entities["AAPL"] == svc.EntityEntry(
        name="Apple Inc.", cik="0000320193", exchange="Nasdaq"
    )


@respx.mock
def test_fetch_entity_map_rejects_non_dict_payload(monkeypatch) -> None:
    monkeypatch.setattr("apps.core.services.client.time.sleep", lambda s: None)
    respx.get(ENTITIES_URL).mock(return_value=httpx.Response(200, json=[[1, 2, 3]]))
    with pytest.raises(UpstreamError):
        svc.fetch_entity_map()


@respx.mock
def test_fetch_entity_map_rejects_missing_columns(monkeypatch) -> None:
    monkeypatch.setattr("apps.core.services.client.time.sleep", lambda s: None)
    respx.get(ENTITIES_URL).mock(
        return_value=httpx.Response(200, json={"fields": ["cik"], "data": [[1]]})
    )
    with pytest.raises(UpstreamError):
        svc.fetch_entity_map()


@pytest.mark.django_db
def test_sync_fills_only_empty_fields() -> None:
    aapl = Company.objects.create(ticker="AAPL", name="Ya Nombre")
    entities = {
        "AAPL": svc.EntityEntry(name="Otro Nombre", cik="0000320193", exchange="Nasdaq"),
        "MSFT": svc.EntityEntry(name="Microsoft Corp", cik="0000789019", exchange="Nasdaq"),
    }
    updated, created = svc.sync_companies(entities, create_missing=False)
    assert (updated, created) == (1, 0)
    aapl.refresh_from_db()
    assert aapl.name == "Ya Nombre"  # NO sobrescribe
    assert aapl.cik == "0000320193"
    assert aapl.exchange == "Nasdaq"
    assert not Company.objects.filter(ticker="MSFT").exists()


@pytest.mark.django_db
def test_sync_create_missing() -> None:
    Company.objects.create(ticker="AAPL")
    entities = {
        "AAPL": svc.EntityEntry(name="Apple Inc.", cik="0000320193", exchange="Nasdaq"),
        "MSFT": svc.EntityEntry(name="Microsoft Corp", cik="0000789019", exchange="Nasdaq"),
    }
    updated, created = svc.sync_companies(entities, create_missing=True)
    assert (updated, created) == (1, 1)
    msft = Company.objects.get(ticker="MSFT")
    assert msft.name == "Microsoft Corp"
    assert msft.cik == "0000789019"


@respx.mock
@pytest.mark.django_db
def test_command_updates_existing() -> None:
    respx.get(ENTITIES_URL).mock(return_value=httpx.Response(200, json=SAMPLE))
    Company.objects.create(ticker="AAPL")
    out = StringIO()
    call_command("fetch_sec_tickers", stdout=out)
    text = out.getvalue()
    assert "Mapa SEC: 2 entidades" in text
    assert "Empresas actualizadas: 1" in text
    aapl = Company.objects.get(ticker="AAPL")
    assert aapl.name == "Apple Inc."
    assert aapl.cik == "0000320193"


@respx.mock
@pytest.mark.django_db
def test_command_create_missing_flag() -> None:
    respx.get(ENTITIES_URL).mock(return_value=httpx.Response(200, json=SAMPLE))
    out = StringIO()
    call_command("fetch_sec_tickers", "--create-missing", stdout=out)
    assert "Empresas creadas: 2" in out.getvalue()
    assert Company.objects.count() == 2


@respx.mock
@pytest.mark.django_db
def test_command_failure_becomes_command_error(monkeypatch) -> None:
    monkeypatch.setattr("apps.core.services.client.time.sleep", lambda s: None)
    respx.get(ENTITIES_URL).mock(return_value=httpx.Response(500))
    with pytest.raises(CommandError):
        call_command("fetch_sec_tickers", stdout=StringIO())
