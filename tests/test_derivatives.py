"""Tests del motor de derivadas locales (CAGR, FCF/NI)."""

from __future__ import annotations

import pytest

from apps.fundamentals.services.derivatives import (
    cagr,
    derivatives_snapshot,
    fcf_to_net_income,
    revenue_cagr,
    sentiment_flags,
    system_flags,
)


def test_cagr_exact() -> None:
    assert cagr(100.0, 121.0, 2) == pytest.approx(0.1)
    assert cagr(100.0, 100.0, 3) == pytest.approx(0.0)


def test_cagr_none_safe() -> None:
    assert cagr(None, 121.0, 2) is None
    assert cagr(100.0, None, 2) is None
    assert cagr(0.0, 121.0, 2) is None
    assert cagr(-5.0, 121.0, 2) is None
    assert cagr(100.0, 121.0, 0) is None


def test_cagr_negative_end_does_not_crash() -> None:
    # Regresión F25.5: base negativa con exponente fraccionario -> complejo -> TypeError.
    assert cagr(100.0, -50.0, 3) is None
    assert cagr(121.0, 0.0, 5) is None


def test_fcf_to_net_income_exact() -> None:
    assert fcf_to_net_income(80.0, 100.0) == pytest.approx(0.8)
    assert fcf_to_net_income(None, 100.0) is None
    assert fcf_to_net_income(80.0, 0.0) is None


@pytest.mark.django_db
def test_revenue_cagr_3y_from_fy_history() -> None:
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="AAPL")
    for i, revenue in enumerate([100.0, 110.0, 121.0, 133.1]):
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=f"{2022 + i}-09-28",
            fiscal_period="FY",
            data={"total_revenue": revenue},
        )
    assert revenue_cagr(company, 3) == pytest.approx(0.1)


@pytest.mark.django_db
def test_revenue_cagr_positive_growth_pltr_style() -> None:
    # Regresión F25.6: crecimiento real (PLTR 2019-2024) jamás debe dar negativo.
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="PLTR")
    revenues = [0.74, 1.09, 1.54, 1.91, 2.23, 2.87]
    for i, revenue in enumerate(revenues):
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=f"{2019 + i}-12-31",
            fiscal_period="FY",
            data={"total_revenue": revenue},
        )
    assert revenue_cagr(company, 5) == pytest.approx(0.3115, rel=0.01)
    cagr_3y = revenue_cagr(company, 3)
    assert cagr_3y is not None
    assert cagr_3y > 0


@pytest.mark.django_db
def test_revenue_cagr_rejects_gap_in_history() -> None:
    # F25.5: 4 filas FY pero con un hueco (2023 falta) -> span real 5 años, NO 3.
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="GAPY")
    for period_end, revenue in [
        ("2025-09-28", 133.1),
        ("2024-09-28", 121.0),
        ("2022-09-28", 110.0),
        ("2020-09-28", 100.0),
    ]:
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=period_end,
            fiscal_period="FY",
            data={"total_revenue": revenue},
        )
    assert revenue_cagr(company, 3) is None


@pytest.mark.django_db
def test_revenue_cagr_rejects_short_span() -> None:
    # F25.5: 4 filas FY en menos de 3 años -> no es un CAGR de 3 años.
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="SHORT")
    for period_end, revenue in [
        ("2025-09-28", 133.1),
        ("2025-06-30", 121.0),
        ("2025-03-31", 110.0),
        ("2024-12-31", 100.0),
    ]:
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=period_end,
            fiscal_period="FY",
            data={"total_revenue": revenue},
        )
    assert revenue_cagr(company, 3) is None


@pytest.mark.django_db
def test_revenue_cagr_insufficient_history() -> None:
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="NEW")
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end="2025-09-28",
        fiscal_period="FY",
        data={"total_revenue": 100.0},
    )
    assert revenue_cagr(company, 3) is None


@pytest.mark.django_db
def test_derivatives_snapshot_full() -> None:
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="MSFT")
    for i, revenue in enumerate([100.0, 110.0, 121.0, 133.1]):
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=f"{2022 + i}-06-30",
            fiscal_period="FY",
            data={"total_revenue": revenue, "net_income": 50.0},
        )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end="2025-06-30",
        fiscal_period="FY",
        data={
            "net_cash_from_operating_activities": 90.0,
            "purchase_of_plant_property_and_equipment": 10.0,
        },
    )
    snapshot = derivatives_snapshot(company)
    assert snapshot["revenue_cagr_3y"] == pytest.approx(0.1)
    assert snapshot["fcf_to_net_income"] == pytest.approx(80.0 / 50.0)


@pytest.mark.django_db
def test_derivatives_snapshot_rejects_misaligned_cash() -> None:
    # F25.5: cash flow de otro FY -> fcf_to_net_income debe ser None.
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="MIS")
    for i in range(4):
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=f"{2022 + i}-06-30",
            fiscal_period="FY",
            data={"total_revenue": 100.0 + i, "net_income": 50.0},
        )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end="2024-06-30",
        fiscal_period="FY",
        data={
            "net_cash_from_operating_activities": 90.0,
            "purchase_of_plant_property_and_equipment": 10.0,
        },
    )
    snapshot = derivatives_snapshot(company)
    assert snapshot["fcf_to_net_income"] is None


@pytest.mark.django_db
def test_derivatives_snapshot_none_safe() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="EMPTY")
    snapshot = derivatives_snapshot(company)
    assert snapshot == {
        "revenue_cagr_3y": None,
        "revenue_cagr_5y": None,
        "fcf_to_net_income": None,
        "fcf": None,
        "operating_margin": None,
    }


# --- capa heurística determinista [SYSTEM FLAG] (F26.2) ---


def _create_fy_history(
    company,
    revenues: list[float],
    *,
    start_year: int = 2019,
    operating_income: float | None = None,
) -> None:
    from apps.fundamentals.models import Statement

    for i, revenue in enumerate(revenues):
        data: dict[str, float] = {"total_revenue": revenue}
        if operating_income is not None:
            data["total_operating_income"] = operating_income
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=f"{start_year + i}-12-31",
            fiscal_period="FY",
            data=data,
        )


def _create_cash(company, period_end: str, ocf: float, capex: float) -> None:
    from apps.fundamentals.models import Statement

    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end=period_end,
        fiscal_period="FY",
        data={
            "net_cash_from_operating_activities": ocf,
            "purchase_of_plant_property_and_equipment": capex,
        },
    )


def _create_balance(company, period_end: str, liab: float, equity: float) -> None:
    from apps.fundamentals.models import Statement

    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end=period_end,
        fiscal_period="FY",
        data={"total_liabilities": liab, "total_equity": equity},
    )


@pytest.mark.django_db
def test_system_flags_value_trap_caps_rating() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="DINO")
    _create_fy_history(company, [100.0, 102.0, 104.0, 106.0, 108.0, 110.0])
    _create_cash(company, "2024-12-31", ocf=5e9, capex=1e9)
    flags = system_flags(company)
    assert "DECLINING VALUE TRAP" in flags
    assert "ABSOLUTE MAXIMUM RATING ALLOWED: WEAK_SELL" in flags


@pytest.mark.django_db
def test_system_flags_bunker_exempts_flat_growth() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="BUNK")
    _create_fy_history(company, [100.0, 102.0, 104.0, 106.0, 108.0, 110.0], operating_income=50.0)
    _create_cash(company, "2024-12-31", ocf=25e9, capex=1e9)
    flags = system_flags(company)
    assert "DOMINANT MATURE BUNKER" in flags
    assert "EXEMPT FROM FLAT-GROWTH PENALTY" in flags


@pytest.mark.django_db
def test_system_flags_hypergrowth_wins_over_flat() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="HYPE")
    _create_fy_history(company, [40.0, 70.0, 122.0, 214.0, 214.0, 214.0])
    _create_balance(company, "2024-12-31", liab=50.0, equity=100.0)
    flags = system_flags(company)
    assert "VOLATILE HYPERGROWTH TRAJECTORY" in flags
    assert "SPECULATIVE_BUY IS PERMITTED" in flags
    assert "VALUE TRAP" not in flags


@pytest.mark.django_db
def test_system_flags_hypergrowth_blocked_by_debt() -> None:
    # F34.2: WBD-style — 5Y alto con D/E 175.2% no recibe pase de hipercrecimiento.
    from apps.filings.models import Company

    company = Company.objects.create(ticker="HYPEDEBT")
    _create_fy_history(company, [40.0, 70.0, 122.0, 214.0, 214.0, 214.0])
    _create_balance(company, "2024-12-31", liab=175.2, equity=100.0)
    flags = system_flags(company)
    assert "VOLATILE HYPERGROWTH" not in flags
    assert "SPECULATIVE_BUY" not in flags


@pytest.mark.django_db
def test_system_flags_hypergrowth_blocked_by_weak_3y() -> None:
    # F34.2: regresión WBD — 5Y artefacto de fusión, 3Y 3.3%, 1Y plano.
    from apps.filings.models import Company

    company = Company.objects.create(ticker="WBDX")
    _create_fy_history(company, [40.0, 95.0, 100.0, 110.3, 110.3, 110.3])
    _create_balance(company, "2024-12-31", liab=50.0, equity=100.0)
    flags = system_flags(company)
    assert "VOLATILE HYPERGROWTH" not in flags
    assert "SPECULATIVE_BUY" not in flags
    assert flags == ""


@pytest.mark.django_db
def test_system_flags_hypergrowth_blocked_by_missing_balance() -> None:
    # F34.2: sin balance auditable no hay pase de hipercrecimiento (conservador).
    from apps.filings.models import Company

    company = Company.objects.create(ticker="HYPENOBAL")
    _create_fy_history(company, [40.0, 70.0, 122.0, 214.0, 214.0, 214.0])
    flags = system_flags(company)
    assert "VOLATILE HYPERGROWTH" not in flags
    assert flags == ""


@pytest.mark.django_db
def test_system_flags_hypergrowth_ok_with_sane_debt() -> None:
    # Guard contra sobre-bloqueo: deuda sana y 3Y real mantienen la bandera.
    from apps.filings.models import Company

    company = Company.objects.create(ticker="HYPEOK")
    _create_fy_history(company, [40.0, 70.0, 122.0, 214.0, 214.0, 214.0])
    _create_balance(company, "2024-12-31", liab=50.0, equity=100.0)
    flags = system_flags(company)
    assert "VOLATILE HYPERGROWTH TRAJECTORY" in flags
    assert "SPECULATIVE_BUY IS PERMITTED" in flags


@pytest.mark.django_db
def test_system_flags_empty_when_growing() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="GROW")
    _create_fy_history(company, [100.0, 125.0, 156.0, 195.0, 244.0, 305.0])
    assert system_flags(company) == ""


@pytest.mark.django_db
def test_system_flags_protects_flat_industrials() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="DEFENSE", sector="Industrials")
    _create_fy_history(company, [100.0, 102.0, 104.0, 106.0, 108.0, 110.0])
    _create_cash(company, "2024-12-31", ocf=6e9, capex=1e9)
    assert system_flags(company) == ""


@pytest.mark.django_db
def test_system_flags_declining_industrials_still_trap() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="DINOD", sector="Industrials")
    _create_fy_history(company, [110.0, 106.0, 102.0, 98.0, 94.0, 90.0])
    _create_cash(company, "2024-12-31", ocf=3e9, capex=1e9)
    flags = system_flags(company)
    assert "DECLINING VALUE TRAP" in flags


@pytest.mark.django_db
def test_system_flags_requires_both_windows_flat() -> None:
    # NEE: 3Y plano (~2%) pero 5Y crece (~6%) -> sin flag.
    from apps.filings.models import Company

    company = Company.objects.create(ticker="NEE", sector="Utilities")
    _create_fy_history(company, [100.0, 108.0, 117.0, 126.0, 130.0, 134.0])
    assert system_flags(company) == ""


@pytest.mark.django_db
def test_system_flags_negative_capex_is_outflow() -> None:
    # T: capex llega negativo desde el provider -> FCF no debe inflarse.
    from apps.filings.models import Company

    company = Company.objects.create(ticker="TELE")
    _create_fy_history(company, [100.0, 101.0, 102.0, 103.0, 104.0, 105.0])
    _create_cash(company, "2024-12-31", ocf=38e9, capex=-23e9)
    flags = system_flags(company)
    assert "DECLINING VALUE TRAP" in flags
    assert derivatives_snapshot(company)["fcf"] == pytest.approx(15e9)


@pytest.mark.django_db
def test_system_flags_empty_without_data() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="EMPTY")
    assert system_flags(company) == ""


# --- matriz heurística sentimiento x fundamentales (F28) ---


@pytest.mark.django_db
def test_sentiment_flags_pr_crisis_with_intact_fundamentals() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="PRCRIS")
    _create_fy_history(company, [100.0, 101.0, 102.0, 103.0, 104.0, 105.0])
    _create_cash(company, "2024-12-31", ocf=25e9, capex=1e9)
    flags = sentiment_flags(company, -0.6)
    assert "OPORTUNIDAD ASIMÉTRICA" in flags


@pytest.mark.django_db
def test_sentiment_flags_confirmed_value_trap() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="MEDIATOX")
    _create_fy_history(company, [110.0, 106.0, 102.0, 98.0, 94.0, 90.0])
    _create_cash(company, "2024-12-31", ocf=3e9, capex=1e9)
    flags = sentiment_flags(company, -0.7)
    assert "TRAMPA DE VALOR CONFIRMADA POR SENTIMIENTO MEDIÁTICO" in flags


@pytest.mark.django_db
def test_sentiment_flags_ignores_neutral_sentiment() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="CALM")
    _create_fy_history(company, [100.0, 101.0, 102.0, 103.0, 104.0, 105.0])
    assert sentiment_flags(company, -0.1) == ""
    assert sentiment_flags(company, None) == ""


@pytest.mark.django_db
def test_sentiment_flags_toxic_but_healthy_growth_silent() -> None:
    from apps.filings.models import Company

    company = Company.objects.create(ticker="GROWX")
    _create_fy_history(company, [100.0, 125.0, 156.0, 195.0, 244.0, 305.0])
    _create_cash(company, "2024-12-31", ocf=5e9, capex=1e9)
    assert sentiment_flags(company, -0.3) == ""


@pytest.mark.django_db
def test_sentiment_flags_extreme_panic_without_deterioration() -> None:
    # F30.A: caso Realty Income — tóxico extremo, revenue crece, FCF moderado.
    from apps.filings.models import Company

    company = Company.objects.create(ticker="REIT")
    _create_fy_history(company, [100.0, 110.0, 121.0, 133.0, 146.0, 160.0])
    _create_cash(company, "2024-12-31", ocf=3e9, capex=2e9)
    flags = sentiment_flags(company, -0.59)
    assert "EXTREME MEDIA PANIC" in flags
    assert "ASYMMETRIC ENTRY OR CONFIRMATION" in flags


@pytest.mark.django_db
def test_sentiment_flags_moderate_toxic_silent() -> None:
    # -0.3: tóxico pero no extremo, sin declive ni FCF masivo -> sin bandera.
    from apps.filings.models import Company

    company = Company.objects.create(ticker="MID")
    _create_fy_history(company, [100.0, 110.0, 121.0, 133.0, 146.0, 160.0])
    _create_cash(company, "2024-12-31", ocf=3e9, capex=2e9)
    assert sentiment_flags(company, -0.3) == ""
