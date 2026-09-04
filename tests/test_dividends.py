"""Tests de la columna vertebral de dividendos (Fase 45)."""

from __future__ import annotations

from datetime import date

import pytest
from django.test import Client
from django.utils import timezone as dj_timezone

from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.market.models import DividendPayment
from apps.market.services import dividends as dividends_svc
from apps.market.services.dividends import (
    annual_totals,
    dividend_label,
    dividend_note,
    dividend_profile,
    ingest_dividends,
    payout_ratio,
    streak_years,
)


@pytest.fixture(autouse=True)
def _isolated_cache():
    """fetch_cached (TTL 3d) contamina entre tests sin esto."""
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="KO", cik="0000021344")


def _pay(company: Company, year: int, month: int, amount: float, day: int = 15) -> None:
    DividendPayment.objects.create(company=company, ex_date=date(year, month, day), amount=amount)


def _seed_growing(company: Company, *, years: int, base: float = 1.0) -> None:
    """Racha limpia: cada año completo sube un 10% (4 pagos trimestrales)."""
    this_year = dj_timezone.now().date().year
    for offset in range(years):
        year = this_year - 1 - offset
        for q in range(1, 5):
            _pay(company, year, q * 3, round(base * (1.10 ** (years - 1 - offset)) / 4, 6))


@pytest.mark.django_db
def test_annual_totals_sums_by_calendar_year(company: Company) -> None:
    this_year = dj_timezone.now().date().year
    _seed_growing(company, years=3)
    totals = annual_totals(company)
    assert set(totals) == {this_year - 3, this_year - 2, this_year - 1}
    assert totals[this_year - 2] == pytest.approx(totals[this_year - 3] * 1.10)


def test_streak_years_counts_growth_and_stops_at_cut() -> None:
    growing = {2020: 1.0, 2021: 1.1, 2022: 1.25, 2023: 1.30}
    assert streak_years(growing, 2026) == 3
    cut = {2020: 1.0, 2021: 1.1, 2022: 0.9, 2023: 0.95}  # 2022 corta la racha
    assert streak_years(cut, 2026) == 1
    hole = {2020: 1.0, 2021: 1.1, 2023: 1.2}  # hueco 2022: continuidad rota → 0
    assert streak_years(hole, 2026) == 0


@pytest.mark.django_db
def test_streak_excludes_current_incomplete_year(company: Company) -> None:
    """El año en curso no juzga: pagos parciales del año actual son normales."""
    this_year = dj_timezone.now().date().year
    prev = this_year - 1
    DividendPayment.objects.create(company=company, ex_date=date(prev, 3, 15), amount=1.00)
    DividendPayment.objects.create(
        company=company,
        ex_date=date(this_year, 1, 15),
        amount=0.26,  # parcial, menor
    )
    totals = annual_totals(company)
    assert streak_years(totals, this_year) == 0  # solo 1 año completo: sin racha aún


@pytest.mark.django_db
def test_dividend_profile_labels(company: Company) -> None:
    profile = dividend_profile(company)
    assert profile["has_dividend"] is False
    assert profile["label"] == "Sin dividendo"

    _seed_growing(company, years=27)
    profile = dividend_profile(company)
    assert profile["has_dividend"] is True
    assert profile["streak_years"] == 26
    assert profile["label"] == "Aristócrata"
    assert profile["last_vs_prev_pct"] == pytest.approx(0.10)


def test_dividend_label_thresholds() -> None:
    assert dividend_label(51) == "Dividend King"
    assert dividend_label(25) == "Aristócrata"
    assert dividend_label(12) == "Grower 10y"
    assert dividend_label(6) == "Grower 5y"
    assert dividend_label(2) == "Novato"
    assert dividend_label(0) == "Sin racha"


@pytest.mark.django_db
def test_payout_ratio_with_and_without_eps(company: Company) -> None:
    this_year = dj_timezone.now().date().year
    # Dos pagos dentro de los últimos 365d: DPS trailing = 2.0.
    _pay(company, this_year - 1, 12, 1.0)
    _pay(company, this_year, 6, 1.0)

    assert payout_ratio(company) is None  # sin EPS en DB

    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=f"{this_year - 1}-12-31",
        fiscal_period="FY",
        data={"diluted_eps": 4.0},
    )
    assert payout_ratio(company) == pytest.approx(0.5)  # DPS 2.0 / EPS 4.0

    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=f"{this_year}-06-30",
        fiscal_period="FY",
        data={"diluted_eps": -1.0},
    )  # FY MÁS RECIENTE con pérdidas: sin payout honesto
    assert payout_ratio(company) is None


def test_ingest_dividends_idempotent_with_fake_fetcher(company: Company) -> None:
    def fake_fetcher():
        return [
            {"ex_dividend_date": "2026-03-15", "amount": 0.48},
            {"ex_dividend_date": "2026-06-15", "amount": 0.50},
            {"ex_dividend_date": "garbage", "amount": 0.5},  # fecha rota: fuera
            {"ex_dividend_date": "2026-09-15", "amount": 0},  # monto inválido: fuera
        ]

    first = ingest_dividends("KO", fetcher=fake_fetcher)
    second = ingest_dividends("KO", fetcher=fake_fetcher)
    assert first == (2, 0)
    assert second == (0, 2)
    assert DividendPayment.objects.filter(company=company).count() == 2


@pytest.mark.django_db
def test_dividend_note_variants(company: Company) -> None:
    assert dividend_note("GHOST") == ""

    note_empty = dividend_note("KO")
    assert "sin dividendo registrado" in note_empty

    _seed_growing(company, years=27)
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=f"{dj_timezone.now().date().year - 1}-12-31",
        fiscal_period="FY",
        data={"diluted_eps": 4.0},
    )
    note = dividend_note("KO")
    assert note.startswith("DIVIDENDOS:")
    assert "Aristócrata" in note
    assert "payout" in note


@pytest.mark.django_db
def test_dividends_endpoint(company: Company) -> None:
    _seed_growing(company, years=6)
    client = Client()
    response = client.get("/api/v1/companies/KO/dividends")
    assert response.status_code == 200
    body = response.json()
    assert body["ticker"] == "KO"
    assert body["has_dividend"] is True
    assert body["streak_years"] == 5
    assert len(body["payments"]) > 0
    missing = client.get("/api/v1/companies/GHOST/dividends")
    assert missing.status_code == 404


def test_ingest_accepts_date_objects_and_skips_non_positive(company: Company) -> None:
    def fake_fetcher():
        return [
            {"ex_dividend_date": date(2026, 3, 15), "amount": 0.48},
            {"ex_dividend_date": "2026-06-15", "amount": -1.0},  # negativo: fuera
        ]

    created, updated = ingest_dividends("KO", fetcher=fake_fetcher)
    assert (created, updated) == (1, 0)
    assert DividendPayment.objects.filter(company=company, ex_date=date(2026, 3, 15)).exists()


def test_ingest_skips_none_ex_date(company: Company) -> None:
    """F45/F4: fila sin fecha de ex-dividendo → skip, no crash."""

    def fake_fetcher():
        return [
            {"ex_dividend_date": None, "amount": 1.0},
            {"ex_dividend_date": "2026-03-15", "amount": 0.5},
        ]

    created, updated = ingest_dividends("KO", fetcher=fake_fetcher)
    assert (created, updated) == (1, 0)


@pytest.mark.django_db
def test_obb_fetch_real_body_with_fake_router(monkeypatch) -> None:
    """F45/F1: el cuerpo de _obb_fetch corre con un obb falso inyectado."""
    from types import SimpleNamespace

    import openbb
    from pydantic import BaseModel as PydanticBaseModel

    class _Item(PydanticBaseModel):
        ex_dividend_date: date | None = None
        amount: float | None = None

    calls: list[dict] = []

    def fake_dividends(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(results=[_Item(ex_dividend_date=date(2026, 3, 15), amount=0.48)])

    fake_obb = SimpleNamespace(
        equity=SimpleNamespace(fundamental=SimpleNamespace(dividends=fake_dividends))
    )
    monkeypatch.setattr(openbb, "obb", fake_obb)

    rows = dividends_svc.fetch_dividends("KO")
    assert len(rows) == 1
    assert rows[0]["amount"] == 0.48
    assert calls[0]["provider"] == "yfinance"  # SIEMPRE explícito: fmp está muerto


@pytest.mark.django_db
def test_obb_fetch_no_dividend_data_returns_empty(monkeypatch) -> None:
    """Empresa sin dividendo: 'No dividend data' es respuesta determinista,
    no fallo transitorio — devuelve [] sin reintentos ni UpstreamError."""
    from types import SimpleNamespace

    import openbb

    def fake_dividends(**kwargs):
        raise RuntimeError(
            "[Error] -> Error getting data for TSLA: No dividend data found for TSLA"
        )

    fake_obb = SimpleNamespace(
        equity=SimpleNamespace(fundamental=SimpleNamespace(dividends=fake_dividends))
    )
    monkeypatch.setattr(openbb, "obb", fake_obb)

    assert dividends_svc.fetch_dividends("TSLA") == []
    created, updated = ingest_dividends("TSLA")
    assert (created, updated) == (0, 0)


@pytest.mark.django_db
def test_obb_fetch_other_errors_still_raise(monkeypatch) -> None:
    """Otros fallos del proveedor (red, rate-limit) siguen lanzando."""
    from types import SimpleNamespace

    import openbb

    from apps.core.services.client import UpstreamError

    # fallo determinista: el retry del fetch_cached no puede ganar — sin backoff
    monkeypatch.setattr("time.sleep", lambda seconds: None)

    def fake_dividends(**kwargs):
        raise ConnectionError("network down")

    fake_obb = SimpleNamespace(
        equity=SimpleNamespace(fundamental=SimpleNamespace(dividends=fake_dividends))
    )
    monkeypatch.setattr(openbb, "obb", fake_obb)

    with pytest.raises(UpstreamError):
        dividends_svc.fetch_dividends("KO")
