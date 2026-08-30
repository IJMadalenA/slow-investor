"""Tests de resiliencia del motor de ingesta (Fase B: B-1..B-6)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
import requests

from apps.core.models import SystemEvent
from apps.core.services.client import fetch_cached
from apps.core.services.json import to_json_safe
from apps.filings.models import Company
from apps.filings.services.block_ledger import NOT_FOUND, classify_failure
from apps.fundamentals.services.statements import (
    _implausible_shares,
    ingest_statements,
)
from apps.market.models import DailyPrice
from apps.market.services.prices import ingest_prices
from apps.tactics.services.atr import atr

# --- B-1: caché diferencial para payloads vacíos -----------------------------


class FakeCache:
    def __init__(self) -> None:
        self.store: dict[str, object] = {}
        self.ttls: dict[str, int] = {}

    def get(self, key: str) -> object:
        return self.store.get(key)

    def set(self, key: str, value: object, ttl: int) -> None:
        self.store[key] = value
        self.ttls[key] = ttl


@pytest.fixture
def fake_cache(monkeypatch):
    cache = FakeCache()
    monkeypatch.setattr("apps.core.services.client.cache", cache)
    return cache


def test_fetch_cached_empty_list_gets_protection_ttl(fake_cache: FakeCache) -> None:
    """B-1: [] se cachea 60s (anti-loop), no el TTL completo del proveedor."""
    calls: list[int] = []
    fetch_cached("k:vacio", lambda: calls.append(1) or [], ttl=3600)
    assert fake_cache.ttls["k:vacio"] == 60


def test_fetch_cached_full_payload_keeps_provider_ttl(fake_cache: FakeCache) -> None:
    fetch_cached("k:lleno", lambda: [{"a": 1}], ttl=3600)
    assert fake_cache.ttls["k:lleno"] == 3600


def test_fetch_cached_empty_dict_and_empty_str_also_short_ttl(
    fake_cache: FakeCache,
) -> None:
    fetch_cached("k:dict", dict, ttl=3600)
    fetch_cached("k:str", lambda: "", ttl=3600)
    assert fake_cache.ttls["k:dict"] == 60
    assert fake_cache.ttls["k:str"] == 60


# --- B-2: congelación doctrinal + RESTATEMENT auditado -----------------------


def _clear_cache() -> None:
    """El fetcher inyectable pasa por fetch_cached (contrato preexistente): el
    cache LocMem debe limpiarse entre ingestas para interrogar el nuevo payload."""
    from django.core.cache import cache

    cache.clear()


def _statement_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "period_ending": "2025-12-31",
        "fiscal_year": 2025,
        "fiscal_period": "FY",
        "reported_currency": "USD",
        "total_revenue": 1000.0,
        "net_income": 100.0,
        "total_assets": 5000.0,
        "total_liabilities": 2000.0,
        "research_and_development": 50.0,
    }
    payload.update(overrides)
    return payload


@pytest.mark.django_db
def test_restatement_of_critical_field_is_audited_not_rewritten() -> None:
    """B-2: el statement permanece congelado; la diferencia crítica se audita."""
    Company.objects.create(ticker="REST")
    first = [_statement_payload()]
    ingest_statements("REST", "income", fetcher=lambda: first)
    _clear_cache()
    restated = [_statement_payload(net_income=999.0)]
    ingest_statements("REST", "income", fetcher=lambda: restated)

    event = SystemEvent.objects.get(kind=SystemEvent.Kind.RESTATEMENT)
    assert "REST" in event.message
    assert event.payload["diffs"]["net_income"] == [100.0, 999.0]

    from apps.fundamentals.models import Statement

    stmt = Statement.objects.get(company__ticker="REST", statement_type="income")
    assert stmt.data["net_income"] == 100.0  # historia congelada: no se reescribe


@pytest.mark.django_db
def test_restatement_event_is_deduplicated_per_diff() -> None:
    Company.objects.create(ticker="REST2")
    ingest_statements("REST2", "income", fetcher=lambda: [_statement_payload()])
    _clear_cache()
    restated = [_statement_payload(net_income=999.0)]
    ingest_statements("REST2", "income", fetcher=lambda: restated)
    _clear_cache()
    ingest_statements("REST2", "income", fetcher=lambda: restated)  # re-corrida idéntica
    assert SystemEvent.objects.filter(kind=SystemEvent.Kind.RESTATEMENT).count() == 1


@pytest.mark.django_db
def test_non_critical_diff_is_silent() -> None:
    Company.objects.create(ticker="REST3")
    ingest_statements("REST3", "income", fetcher=lambda: [_statement_payload()])
    _clear_cache()
    ingest_statements(
        "REST3", "income", fetcher=lambda: [_statement_payload(research_and_development=60.0)]
    )
    assert not SystemEvent.objects.filter(kind=SystemEvent.Kind.RESTATEMENT).exists()


# --- B-3: fila OHLCV corrupta se omite sin bloquear la serie -----------------


@pytest.mark.django_db
def test_corrupt_ohlcv_row_skipped_and_rest_of_series_ingested() -> None:
    company = Company.objects.create(ticker="PRC")
    items = [
        {"date": "2026-08-10", "open": "n/a", "high": 11.0, "low": 9.0, "close": 10.0},
        {
            "date": "2026-08-11",
            "open": 10.5,
            "high": 12.0,
            "low": 10.0,
            "close": 11.0,
            "volume": 100,
        },
        {"date": "2026-08-12", "open": None, "high": 12.5, "low": 11.0, "close": 12.0},
    ]
    created, _updated = ingest_prices("PRC", fetcher=lambda: items)
    assert created == 2  # la fila corrupta no aborta la serie
    dates = set(DailyPrice.objects.filter(company=company).values_list("trade_date", flat=True))
    assert dates == {date(2026, 8, 11), date(2026, 8, 12)}


@pytest.mark.django_db
def test_corrupt_close_still_rejected() -> None:
    Company.objects.create(ticker="PRC2")
    items = [{"date": "2026-08-10", "open": 1.0, "high": 1.0, "low": 1.0, "close": 0}]
    created, _ = ingest_prices("PRC2", fetcher=lambda: items)
    assert created == 0


# --- B-4: clasificación por status_code, no por substring --------------------


def test_classify_failure_uses_http_status_code() -> None:
    class StatusError(Exception):
        status_code = 404

    assert classify_failure(StatusError("cualquier mensaje")) == NOT_FOUND

    http_exc = requests.HTTPError("boom")
    http_exc.response = requests.Response()
    http_exc.response.status_code = 404
    assert classify_failure(http_exc) == NOT_FOUND


def test_classify_failure_no_false_404_by_substring() -> None:
    """Un mensaje que contiene '404' como dato NO es un bloqueo estructural."""
    assert classify_failure(Exception("valor 40400 fuera de rango")) is None


def test_classify_failure_content_type_error_still_structural() -> None:
    """Regresión (B-4): ContentTypeError clasifica NOT_FOUND por NOMBRE del
    tipo, jamás por substring del mensaje."""

    class ContentTypeError(Exception):
        pass

    assert classify_failure(ContentTypeError("mensaje sin 404 dentro")) == NOT_FOUND


# --- B-5: guard BUDA con coerción estricta -----------------------------------


def test_implausible_shares_string_no_longer_bypasses_buda() -> None:
    assert _implausible_shares({"weighted_ave_diluted_shares_os": "5000"}) == 5000.0
    assert _implausible_shares({"weighted_ave_basic_shares_os": 2500}) == 2500.0


def test_plausible_and_empty_shares_pass() -> None:
    assert _implausible_shares({"weighted_ave_diluted_shares_os": 1_500_000_000}) is None
    assert _implausible_shares({"weighted_ave_diluted_shares_os": None}) is None
    assert _implausible_shares({"weighted_ave_diluted_shares_os": "n/a"}) is None


# --- B-6: to_json_safe serializa Decimal -------------------------------------


def test_to_json_safe_decimal_becomes_float() -> None:
    assert to_json_safe(Decimal("1.5")) == 1.5
    assert isinstance(to_json_safe(Decimal("2")), float)


def test_to_json_safe_decimal_nan_becomes_none() -> None:
    assert to_json_safe(Decimal("NaN")) is None


def test_to_json_safe_nested_decimal() -> None:
    payload = {"a": [Decimal("1.5")], "b": Decimal("3")}
    assert json.loads(json.dumps(to_json_safe(payload))) == {"a": [1.5], "b": 3.0}


# --- Fase G: B-9 shape hostil con diagnóstico, D-6 contrato ATR ---------------


def test_filings_hostile_shape_raises_structured_error() -> None:
    """B-9: un dict donde se espera lista → TypeError que NOMBRA la forma."""
    from apps.core.services.sec import get_company_filings

    with pytest.raises(TypeError, match="shape hostil en filings de XAMP: dict"):
        get_company_filings("XAMP", fetcher=lambda: {"accession_number": "no-soy-lista"})


def test_atr_accepts_numeric_strings() -> None:
    """D-6: strings numéricos fluyen por el contrato ATR como floats."""
    rows = [
        {"high": "10.0", "low": "9.0", "close": "9.5"},
        {"high": "11.0", "low": "10.0", "close": "10.5"},
        {"high": "10.5", "low": "9.8", "close": "10.0"},
        {"high": "12.0", "low": "11.5", "close": "11.8"},
    ]
    assert atr(rows, period=3) == pytest.approx(1.4)


def test_atr_garbage_string_raises_with_culprit() -> None:
    """D-6: basura no numérica → ValueError con el dato culpable, no un
    float() críptico."""
    rows = [{"high": "n/a", "low": 9.0, "close": 9.5} for _ in range(5)]
    with pytest.raises(ValueError, match="vela no numérica"):
        atr(rows, period=3)
