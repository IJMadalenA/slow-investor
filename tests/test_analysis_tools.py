"""Tests de las herramientas de análisis (Fase 52: sección 21 del backlog)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.test import Client

from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.market.models import DailyPrice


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


@pytest.mark.django_db
def test_trends_reconstructs_mcap_and_scores_full_statements() -> None:
    """Con shares y campos Altman completos: mcap histórico → Z real, no None."""
    company = _company()
    period_end = date(2024, 12, 31)
    common = {
        "total_assets": 5000.0,
        "total_liabilities": 2000.0,
        "total_current_assets": 1500.0,
        "total_current_liabilities": 800.0,
        "retained_earnings": 1200.0,
    }
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=period_end,
        fiscal_period="FY",
        data={
            **common,
            "total_revenue": 4000.0,
            "total_operating_income": 600.0,
            "weighted_ave_diluted_shares_os": 1000.0,
        },
    )
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end=period_end,
        fiscal_period="FY",
        data={**common, "total_equity": 3000.0},
    )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end=period_end,
        fiscal_period="FY",
        data={"net_cash_from_operating_activities": 700.0},
    )
    # Close 5 días después del period_end, dentro de la ventana ±30d.
    DailyPrice.objects.create(company=company, trade_date=date(2025, 1, 5), close=3.0)

    from apps.fundamentals.services.trends import quality_trends

    row = quality_trends("TND")[0]
    assert row["revenue"] == 4000.0
    assert row["altman_z_score"] is not None  # mcap = 1000 x 3.0 reconstruido
    assert row["altman_zone"] in ("safe", "grey", "distress")


@pytest.mark.django_db
def test_trends_unknown_ticker_raises() -> None:
    from apps.fundamentals.services.trends import quality_trends

    with pytest.raises(ValueError, match="empresa no ingerida"):
        quality_trends("GHOST")


@pytest.mark.django_db
def test_trends_shares_without_nearby_price_z_is_none() -> None:
    """Shares presentes pero sin precio en ±30d → mcap None → Z None."""
    company = _company()
    period_end = date(2024, 12, 31)
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=period_end,
        fiscal_period="FY",
        data={"total_revenue": 4000.0, "weighted_ave_diluted_shares_os": 1000.0},
    )
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end=period_end,
        fiscal_period="FY",
        data={},
    )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end=period_end,
        fiscal_period="FY",
        data={},
    )
    DailyPrice.objects.create(company=company, trade_date=date(2024, 6, 1), close=9.0)

    from apps.fundamentals.services.trends import quality_trends

    assert quality_trends("TND")[0]["altman_z_score"] is None


@pytest.mark.django_db
def test_historical_mcap_picks_closest_price_not_oldest() -> None:
    """Auditoría F52: la ventana tiene precio a -25d y a +2d — gana el +2d.

    Con order_by("trade_date").first() (bug original) habría ganado el viejo.
    """
    from apps.fundamentals.services.trends import _historical_market_cap

    company = _company()
    period_end = date(2024, 12, 31)
    DailyPrice.objects.create(company=company, trade_date=date(2024, 12, 6), close=50.0)
    DailyPrice.objects.create(company=company, trade_date=date(2025, 1, 2), close=10.0)

    mcap = _historical_market_cap(company.id, period_end, 1000.0)

    assert mcap == 10_000.0  # 1000 x 10.0 (close más cercana), no x 50.0


@pytest.mark.django_db
def test_sweep_compare_nulls_last() -> None:
    """Auditoría F52: sin métricas no encabeza — NULLS LAST sobre fcf_yield."""
    with_metrics = _company("METR", sic="3674")
    without = _company("NULL", sic="3812")
    today = date.today()
    _survivor(without, today, None)  # sin fcf_yield
    _survivor(with_metrics, today, 0.05)

    from apps.market.services.radar import sweep_compare

    rows = sweep_compare(days=7)
    assert [r["ticker"] for r in rows] == ["METR", "NULL"]


@pytest.mark.django_db
def test_upcoming_events_skips_unknown_and_dividendless() -> None:
    """Ticker fantasma se salta; empresa real sin pagos no genera ex-div."""
    from apps.core.services.margin_watch import WATCHLIST_PATH

    Company.objects.create(ticker="REAL", cik="0000000077")
    original = WATCHLIST_PATH.read_text(encoding="utf-8")
    WATCHLIST_PATH.write_text('{"tickers": ["GHOST", "REAL"]}', encoding="utf-8")
    try:
        from apps.market.services.calendar import upcoming_events

        events = upcoming_events(days_ahead=30)
        assert events["dividends"] == []
        assert events["filings"] == []
    finally:
        WATCHLIST_PATH.write_text(original, encoding="utf-8")


# --- 52.2 Comparador de candidatos + 52.3 Rotación sectorial ---


def _survivor(company: Company, swept_at: date, fcf: float | None) -> None:
    from apps.market.models import SweepSurvivor

    SweepSurvivor.objects.create(
        company=company,
        swept_at=swept_at,
        fcf_yield=fcf,
        debt_to_equity=0.4,
    )


@pytest.mark.django_db
def test_sweep_compare_orders_and_maps_metrics() -> None:
    a = _company("CMPA", sic="3674")
    b = _company("CMPB", sic="3812")
    today = date.today()
    _survivor(a, today, 0.10)
    _survivor(b, today, 0.20)
    # Precio para que quick_metrics calcule algo (statements vacíos → métricas None).
    DailyPrice.objects.create(company=a, trade_date=today, close=25.0)

    from apps.market.services.radar import sweep_compare

    rows = sweep_compare(days=7)

    assert len(rows) == 2
    # Mismo día → orden por fcf_yield descendente.
    assert rows[0]["ticker"] == "CMPB"
    assert rows[0]["fcf_yield_pct"] is None  # sin statements: métrica None, fila viva
    assert rows[1]["ticker"] == "CMPA"
    assert rows[1]["sector"] == "36"


@pytest.mark.django_db
def test_sweep_compare_window_recuts() -> None:
    company = _company()
    old = date.today() - timedelta(days=30)
    recent = date.today()
    _survivor(company, old, 0.30)
    _survivor(company, recent, 0.10)

    from apps.market.services.radar import sweep_compare

    assert [c["swept_at"] for c in sweep_compare(days=7)] == [str(recent)]
    assert len(sweep_compare(days=60)) == 2


@pytest.mark.django_db
def test_sector_rotation_buckets_by_iso_week() -> None:
    tech_a = _company("TECA", sic="3674")
    tech_b = _company("TECB", sic="3674")
    health = _company("HEAA", sic="3841")
    monday = date.today() - timedelta(days=date.today().weekday())
    _survivor(tech_a, monday, 0.15)
    _survivor(tech_b, monday, 0.12)
    _survivor(health, monday, 0.09)
    last_week = monday - timedelta(days=7)
    _survivor(health, last_week, 0.20)

    from apps.market.services.radar import sector_rotation

    out = sector_rotation(months=3)

    assert len(out["weeks"]) == 2
    current = out["weeks"][-1]
    assert current["sectors"] == {"36": 2, "38": 1}
    assert current["total"] == 3
    previous = out["weeks"][0]
    assert previous["sectors"] == {"38": 1}


@pytest.mark.django_db
def test_radar_endpoints_validate_params(client: Client) -> None:
    assert client.get("/api/v1/radar/compare?days=999").status_code == 422
    assert client.get("/api/v1/radar/sectors?months=0").status_code == 422
    assert client.get("/api/v1/radar/compare").status_code == 200
    body = client.get("/api/v1/radar/sectors").json()
    assert body == {"weeks": []}


@pytest.mark.django_db
def test_radar_panel_view(client: Client, db, admin_user) -> None:
    """Vista Radar del panel: tablas con datos y estado vacío elegante."""
    company = _company("RADA", sic="3674")
    _survivor(company, date.today(), 0.18)

    client.force_login(admin_user)
    content = client.get("/admin/radar/").content.decode()
    assert "CANDIDATES" in content or "Candidatos" in content
    assert "RADA" in content
    assert "ROTATION" in content or "Rotación sectorial" in content


# --- 52.4 Calendario de eventos próximos ---


def _payment(company: Company, ex_date: date) -> None:
    from apps.market.models import DividendPayment

    DividendPayment.objects.create(company=company, ex_date=ex_date, amount=0.5)


def _filing(company: Company, form_type: str, filing_date: date) -> None:
    from apps.filings.models import Filing

    Filing.objects.create(
        company=company,
        accession_number=f"{company.ticker}-{form_type}-{filing_date}",
        form_type=form_type,
        filing_date=filing_date,
    )


def test_projected_ex_date_regular_payer() -> None:
    """Pagador regular anual: hueco mediano ~365d → próximo año misma fecha."""
    from apps.market.services.calendar import _projected_ex_date

    projected, gap = _projected_ex_date([date(2023, 9, 15), date(2024, 9, 13), date(2025, 9, 12)])
    assert gap == 364.0  # ambos huecos de 364d
    assert projected == date(2026, 9, 11)


def test_filing_window_by_form_type() -> None:
    from apps.market.services.calendar import _filing_window

    expected_10k, tolerance = _filing_window(date(2025, 2, 20), "10-K")
    assert expected_10k == date(2026, 2, 21)  # +366d (2025 no bisiesto en tramo)
    assert tolerance == 14
    expected_10q, tolerance_q = _filing_window(date(2025, 11, 1), "10-Q")
    assert expected_10q is not None
    assert (expected_10q - date(2025, 11, 1)).days == 95
    assert tolerance_q == 14


@pytest.mark.django_db
def test_upcoming_events_full_flow() -> None:
    """Ex-div en ventana + filing en ventana aparecen; fuera de ella no."""
    from apps.core.services.margin_watch import WATCHLIST_PATH
    from apps.filings.models import Company

    company = Company.objects.create(ticker="CALC", cik="0000000099")
    today = date.today()
    last_ex = today - timedelta(days=360)
    _payment(company, last_ex - timedelta(days=365))
    _payment(company, last_ex)
    _filing(company, "10-K", today + timedelta(days=30))  # esperado: +366 → lejos

    # Watchlist manual apunta a CALC (única vía sin Position). Se preserva y
    # restaura el contenido original del fixture (es archivo trackeado).
    original = WATCHLIST_PATH.read_text(encoding="utf-8")
    WATCHLIST_PATH.write_text('{"tickers": ["CALC"]}', encoding="utf-8")
    try:
        from apps.market.services.calendar import upcoming_events

        events = upcoming_events(days_ahead=45)

        assert len(events["dividends"]) == 1
        div = events["dividends"][0]
        assert div["ticker"] == "CALC"
        assert div["estimated"] is True
        assert div["has_position"] is False
        assert div["estimated_ex_date"] == str(last_ex + timedelta(days=365))

        # El 10-K acaba de presentarse → su ventana cae fuera del horizonte.
        assert events["filings"] == []

        # Un 10-Q viejo sí proyecta ventana dentro del horizonte.
        _filing(company, "10-Q", today - timedelta(days=100))  # +95d → dentro
        events2 = upcoming_events(days_ahead=45)
        forms = [f["form_type"] for f in events2["filings"]]
        assert "10-Q" in forms
    finally:
        WATCHLIST_PATH.write_text(original, encoding="utf-8")


@pytest.mark.django_db
def test_upcoming_events_empty_universe_is_quiet(db) -> None:
    from apps.core.services.margin_watch import WATCHLIST_PATH
    from apps.market.services.calendar import upcoming_events

    original = WATCHLIST_PATH.read_text(encoding="utf-8")
    WATCHLIST_PATH.write_text('{"tickers": []}', encoding="utf-8")
    try:
        events = upcoming_events()
        assert events == {"dividends": [], "filings": []}
    finally:
        WATCHLIST_PATH.write_text(original, encoding="utf-8")


@pytest.mark.django_db
def test_calendar_endpoint_and_panel(client: Client, admin_user) -> None:
    assert client.get("/api/v1/calendar/upcoming?days_ahead=999").status_code == 422

    client.force_login(admin_user)
    content = client.get("/admin/calendar/").content.decode()
    assert "EX-DIVIDENDS" in content or "Ex-dividendos proyectados" in content
    assert "todo estimado" in content.lower()
