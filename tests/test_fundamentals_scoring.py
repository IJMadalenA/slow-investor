"""Tests de skills deterministas (Piotroski F-Score / Altman Z-Score).

Funciones puras con dicts hardcodeados, sin base de datos.
Solo los tests de API usan fixtures de DB (patrón del proyecto).
"""

from datetime import date

import pytest

from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.fundamentals.services.scoring import (
    altman_zone,
    calculate_altman_z_score,
    calculate_piotroski_f_score,
    is_financial_sic,
    mask_bank_fields,
)
from apps.market.models import DailyPrice


def _period(
    *,
    net_income: float,
    ocf: float,
    total_assets: float,
    long_term_debt: float,
    current_assets: float,
    current_liabilities: float,
    gross_profit: float,
    revenue: float,
    shares: float,
) -> dict:
    return {
        "net_income": net_income,
        "net_cash_from_operating_activities": ocf,
        "total_assets": total_assets,
        "long_term_debt": long_term_debt,
        "total_current_assets": current_assets,
        "total_current_liabilities": current_liabilities,
        "total_gross_profit": gross_profit,
        "total_revenue": revenue,
        "weighted_ave_diluted_shares_os": shares,
    }


GOOD_PREV = _period(
    net_income=100,
    ocf=90,
    total_assets=1000,
    long_term_debt=500,
    current_assets=200,
    current_liabilities=100,
    gross_profit=300,
    revenue=1000,
    shares=100,
)

GOOD_CUR = _period(
    net_income=150,
    ocf=200,
    total_assets=1000,
    long_term_debt=400,
    current_assets=250,
    current_liabilities=100,
    gross_profit=400,
    revenue=1100,
    shares=100,
)

BAD_PREV = _period(
    net_income=150,
    ocf=200,
    total_assets=1000,
    long_term_debt=400,
    current_assets=250,
    current_liabilities=100,
    gross_profit=400,
    revenue=1100,
    shares=100,
)

BAD_CUR = _period(
    net_income=-50,
    ocf=-70,
    total_assets=1000,
    long_term_debt=500,
    current_assets=150,
    current_liabilities=100,
    gross_profit=200,
    revenue=900,
    shares=150,
)


class TestPiotroski:
    def test_perfect_score_9(self) -> None:
        assert calculate_piotroski_f_score(GOOD_CUR, GOOD_PREV) == 9

    def test_zero_score(self) -> None:
        assert calculate_piotroski_f_score(BAD_CUR, BAD_PREV) == 0

    def test_missing_critical_field_returns_none(self) -> None:
        current = {k: v for k, v in GOOD_CUR.items() if k != "long_term_debt"}
        assert calculate_piotroski_f_score(current, GOOD_PREV) is None

    def test_none_field_returns_none(self) -> None:
        previous = {**GOOD_PREV, "net_income": None}
        assert calculate_piotroski_f_score(GOOD_CUR, previous) is None

    def test_nan_field_returns_none(self) -> None:
        current = {**GOOD_CUR, "total_assets": float("nan")}
        assert calculate_piotroski_f_score(current, GOOD_PREV) is None

    def test_shares_fallback_to_basic(self) -> None:
        current = {k: v for k, v in GOOD_CUR.items() if k != "weighted_ave_diluted_shares_os"}
        current["weighted_ave_basic_shares_os"] = 100
        assert calculate_piotroski_f_score(current, GOOD_PREV) == 9


class TestAltman:
    def test_safe_zone(self) -> None:
        statement = {
            "total_current_assets": 300,
            "total_current_liabilities": 100,
            "retained_earnings": 200,
            "total_assets": 1000,
            "total_liabilities": 400,
            "total_operating_income": 150,
            "total_revenue": 1200,
        }
        z = calculate_altman_z_score(statement, 2000)
        assert z is not None
        assert z > 2.99
        assert altman_zone(z) == "safe"

    def test_distress_zone(self) -> None:
        statement = {
            "total_current_assets": 100,
            "total_current_liabilities": 300,
            "retained_earnings": -500,
            "total_assets": 1000,
            "total_liabilities": 900,
            "total_operating_income": -50,
            "total_revenue": 800,
        }
        z = calculate_altman_z_score(statement, 100)
        assert z is not None
        assert z < 1.81
        assert altman_zone(z) == "distress"

    def test_grey_zone(self) -> None:
        assert altman_zone(2.5) == "grey"
        assert altman_zone(None) is None

    def test_zero_total_assets_returns_none(self) -> None:
        statement = {
            "total_current_assets": 300,
            "total_current_liabilities": 100,
            "retained_earnings": 200,
            "total_assets": 0,
            "total_liabilities": 400,
            "total_operating_income": 150,
            "total_revenue": 1200,
        }
        assert calculate_altman_z_score(statement, 2000) is None

    def test_zero_liabilities_returns_none(self) -> None:
        statement = {
            "total_current_assets": 300,
            "total_current_liabilities": 100,
            "retained_earnings": 200,
            "total_assets": 1000,
            "total_liabilities": 0,
            "total_operating_income": 150,
            "total_revenue": 1200,
        }
        assert calculate_altman_z_score(statement, 2000) is None

    def test_invalid_market_cap_returns_none(self) -> None:
        statement = {
            "total_current_assets": 300,
            "total_current_liabilities": 100,
            "retained_earnings": 200,
            "total_assets": 1000,
            "total_liabilities": 400,
            "total_operating_income": 150,
            "total_revenue": 1200,
        }
        assert calculate_altman_z_score(statement, None) is None
        assert calculate_altman_z_score(statement, 0) is None

    def test_nan_field_returns_none(self) -> None:
        statement = {
            "total_current_assets": 300,
            "total_current_liabilities": 100,
            "retained_earnings": float("nan"),
            "total_assets": 1000,
            "total_liabilities": 400,
            "total_operating_income": 150,
            "total_revenue": 1200,
        }
        assert calculate_altman_z_score(statement, 2000) is None


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="AAPL")


@pytest.fixture
def annual_periods(db, company) -> None:
    prev = date(2024, 9, 28)
    cur = date(2025, 9, 27)
    for period_end in (prev, cur):
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=period_end,
            fiscal_year=period_end.year,
            fiscal_period="FY",
            data={
                "net_income": 100_000_000,
                "net_cash_from_operating_activities": 120_000_000,
                "total_gross_profit": 170_000_000,
                "total_revenue": 390_000_000,
                "total_operating_income": 130_000_000,
                "weighted_ave_diluted_shares_os": 15_000_000_000,
            },
        )
        Statement.objects.create(
            company=company,
            statement_type="balance",
            period_end=period_end,
            fiscal_year=period_end.year,
            fiscal_period="FY",
            data={
                "total_current_assets": 150_000_000_000,
                "total_current_liabilities": 180_000_000_000,
                "retained_earnings": 10_000_000_000,
                "total_assets": 365_000_000_000,
                "total_liabilities": 300_000_000_000,
                "long_term_debt": 90_000_000_000,
            },
        )
        Statement.objects.create(
            company=company,
            statement_type="cash",
            period_end=period_end,
            fiscal_year=period_end.year,
            fiscal_period="FY",
            data={
                "net_cash_from_operating_activities": 120_000_000_000,
                "purchase_of_plant_property_and_equipment": 10_000_000_000,
            },
        )


class TestScoringApi:
    def test_scoring_200(self, client, company, annual_periods) -> None:
        DailyPrice.objects.create(company=company, trade_date=date(2025, 9, 27), close=200.0)
        resp = client.get("/api/v1/companies/aapl/scoring")
        assert resp.status_code == 200
        body = resp.json()
        assert body["ticker"] == "AAPL"
        assert body["period_end"] == "2025-09-27"
        assert body["previous_period_end"] == "2024-09-28"
        assert isinstance(body["piotroski_score"], int)
        assert body["altman_z_score"] is not None
        assert body["altman_zone"] in {"safe", "grey", "distress"}
        assert body["market_cap"] == pytest.approx(3_000_000_000_000)

    def test_scoring_404_without_statements(self, client, company) -> None:
        resp = client.get("/api/v1/companies/aapl/scoring")
        assert resp.status_code == 404

    def test_scoring_single_period_piotroski_none(self, client, company, annual_periods) -> None:
        Statement.objects.filter(company=company, period_end=date(2024, 9, 28)).delete()
        resp = client.get("/api/v1/companies/aapl/scoring")
        assert resp.status_code == 200
        body = resp.json()
        assert body["previous_period_end"] is None
        assert body["piotroski_score"] is None


class TestFinancialSIC:
    @pytest.mark.parametrize(
        ("sic", "expected"),
        [
            ("6021", True),
            ("6311", True),
            ("6719", True),
            ("6000", True),
            ("6499", True),
            ("6799", True),
            ("7372", False),
            ("3571", False),
            ("5999", False),
            ("6800", False),
            ("", False),
            ("abc", False),
            (None, False),
        ],
    )
    def test_is_financial_sic(self, sic, expected) -> None:
        assert is_financial_sic(sic) is expected

    def test_mask_bank_fields_masks_for_bank(self) -> None:
        data = {
            "altman_z_score": 3.5,
            "z_score": 3.5,
            "debt_to_equity": 2.1,
            "current_ratio": 0.9,
            "total_debt": 500.0,
            "net_margin": 0.2,
        }
        masked = mask_bank_fields(data, "6021")
        assert masked["altman_z_score"] == 3.0
        assert masked["z_score"] == 3.0
        assert masked["zone"] == "SAFE (BANKING EXEMPTION)"
        assert masked["warning"] == (
            "Bank detected. 3.0 is a structural placeholder to bypass missing data. "
            "Evaluate strictly using Net Income."
        )
        assert masked["debt_to_equity"] == "N/A - Banking Sector Exception"
        assert masked["current_ratio"] == "N/A - Banking Sector Exception"
        assert masked["total_debt"] == "N/A - Banking Sector Exception"
        assert masked["net_margin"] == 0.2
        assert data["debt_to_equity"] == 2.1  # original no mutado

    def test_mask_bank_fields_passthrough_non_financial(self) -> None:
        data = {"debt_to_equity": 2.1, "current_ratio": 0.9, "net_margin": 0.2}
        assert mask_bank_fields(data, "3571") == data
