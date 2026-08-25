"""Tests de las herramientas de análisis (Fase 52: sección 21 del backlog)."""

from __future__ import annotations

from datetime import date

import pytest
from django.test import Client

from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.market.models import DailyPrice
from tests.test_admin import admin_user  # noqa: F401 — fixture compartida


def _company(ticker: str = "TND", sic: str = "3674") -> Company:
    return Company.objects.create(ticker=ticker, cik="0000000032", sic=sic)


def _fy_statements(company: Company, year: int, revenue: float, net_income: float) -> None:
    period_end = date(year, 12, 31)
    for statement_type, data in (
        ("income", {"total_revenue": revenue, "net_income": net_income}),
        ("balance", {}),
        ("cash", {}),
    ):
        Statement.objects.create(
            company=company,
            statement_type=statement_type,
            period_end=period_end,
            fiscal_year=year,
            fiscal_period="FY",
            data=data,
        )


# --- 52.1 Tendencias multi-año ---


@pytest.mark.django_db
def test_trends_exact_series_with_reconstructed_mcap() -> None:
    company = _company()
    _fy_statements(company, 2023, 1000.0, 100.0)
    _fy_statements(company, 2024, 1200.0, 150.0)
    # Precios cerca de cada period_end → market cap histórico reconstruido.
    DailyPrice.objects.create(
        company=company, trade_date=date(2024, 1, 5), close=10.0
    )  # cercana a period_end 2023-12-31
    DailyPrice.objects.create(
        company=company, trade_date=date(2025, 1, 2), close=20.0
    )  # cercana a 2024-12-31

    from apps.fundamentals.services.trends import quality_trends

    trends = quality_trends("TND")

    assert [t["period_end"] for t in trends] == ["2023-12-31", "2024-12-31"]
    assert trends[0]["revenue"] == 1000.0
    assert trends[1]["net_income"] == 150.0
    # Primer año sin previo → Piotroski None; segundo con previo → int o None
    # según campos críticos ausentes (aquí faltan → None, jamás número parcial).
    assert trends[0]["piotroski_f_score"] is None
    assert "piotroski_f_score" in trends[1]
    # Z presente si el mcap reconstruido alimenta todos los componentes; con el
    # balance vacío los componentes críticos faltan → None defensivo.
    assert trends[0]["altman_z_score"] is None


@pytest.mark.django_db
def test_trends_without_nearby_price_keeps_row_alive() -> None:
    """Sin precio ±30d del period_end → Z None, la fila sobrevive intacta."""
    company = _company()
    _fy_statements(company, 2023, 500.0, 50.0)
    DailyPrice.objects.create(
        company=company, trade_date=date(2023, 6, 1), close=99.0
    )  # lejos del period_end

    from apps.fundamentals.services.trends import quality_trends

    trends = quality_trends("TND")
    assert len(trends) == 1
    assert trends[0]["altman_z_score"] is None
    assert trends[0]["revenue"] == 500.0


@pytest.mark.django_db
def test_trends_years_caps_window() -> None:
    company = _company()
    for year in range(2019, 2025):
        _fy_statements(company, year, 100.0 * year, 10.0)

    from apps.fundamentals.services.trends import quality_trends

    assert len(quality_trends("TND", years=3)) == 3
    assert len(quality_trends("TND", years=0)) == 6  # 0 = sin recorte


@pytest.mark.django_db
def test_trends_endpoint(client: Client) -> None:
    company = _company()
    _fy_statements(company, 2024, 800.0, 80.0)

    response = client.get("/api/v1/companies/TND/trends?years=3")

    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["period_end"] == "2024-12-31"


@pytest.mark.django_db
def test_trends_endpoint_validates_years_and_404(client: Client) -> None:
    _company()

    assert client.get("/api/v1/companies/TND/trends?years=0").status_code == 422
    assert client.get("/api/v1/companies/NOPE9/trends").status_code == 404
