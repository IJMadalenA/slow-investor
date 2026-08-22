"""Tests F20: cascada de providers anti-NULL y reconstrucción TTM."""

from datetime import date

import pytest

from apps.core.services.client import RATE_LIMIT_DELAYS
from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.fundamentals.services import statements as svc
from apps.fundamentals.services.scoring import _ttm_snapshot, scoring_snapshot
from apps.market.models import DailyPrice

SEC_GOOD = [
    {
        "period_ending": "2025-09-27",
        "total_revenue": 100.0,
        "net_income": 10.0,
        "fiscal_period": "FY",
    }
]
SEC_BAD = [{"period_ending": "2025-09-27", "total_revenue": None, "net_income": None}]
FMP_GOOD = [{"date": "2025-09-27", "revenue": 100.0, "bottom_line_net_income": 10.0}]
FMP_BAD = [{"date": "2025-09-27", "revenue": None, "net_income": None}]


class TestCascade:
    def test_map_fmp_fields(self) -> None:
        mapped = svc._map_fmp(
            {
                "revenue": 100,
                "gross_profit": 40,
                "bottom_line_net_income": 10,
                "weighted_average_diluted_shares_outstanding": 500,
                "purchase_of_property_plant_and_equipment": 20,
            }
        )
        assert mapped["total_revenue"] == 100
        assert mapped["total_gross_profit"] == 40
        assert mapped["net_income"] == 10
        assert mapped["weighted_ave_diluted_shares_os"] == 500
        assert mapped["purchase_of_plant_property_and_equipment"] == 20

    def test_map_fmp_consolidated_net_income_fallback(self) -> None:
        mapped = svc._map_fmp({"consolidated_net_income": 7})
        assert mapped["net_income"] == 7

    def test_is_incomplete_detects_none_and_nan(self) -> None:
        assert svc._is_incomplete([], "income")
        assert svc._is_incomplete(SEC_BAD, "income")
        nan_item = [
            {"period_ending": "2025-09-27", "total_revenue": float("nan"), "net_income": 1.0}
        ]
        assert svc._is_incomplete(nan_item, "income")
        assert not svc._is_incomplete(SEC_GOOD, "income")

    def test_obb_fetch_falls_back_to_fmp(self, monkeypatch, caplog) -> None:
        calls: list[tuple[str, str, str]] = []

        def fake_fetch(symbol: str, statement_type: str, provider: str, *, period: str = "annual"):
            calls.append((symbol, statement_type, provider))
            return FMP_GOOD if provider == "fmp" else SEC_BAD

        monkeypatch.setattr(svc, "_fetch_from_provider", fake_fetch)
        with caplog.at_level("WARNING"):
            items = svc._obb_fetch("AAPL", "income")
        assert calls == [("AAPL", "income", "sec"), ("AAPL", "income", "fmp")]
        assert items[0]["total_revenue"] == 100
        assert items[0]["net_income"] == 10
        assert "trying FMP" in caplog.text

    def test_obb_fetch_keeps_sec_when_fmp_also_incomplete(self, monkeypatch, caplog) -> None:
        def fake_fetch(symbol: str, statement_type: str, provider: str, *, period: str = "annual"):
            return FMP_BAD if provider == "fmp" else SEC_BAD

        monkeypatch.setattr(svc, "_fetch_from_provider", fake_fetch)
        with caplog.at_level("ERROR"):
            items = svc._obb_fetch("AAPL", "income")
        assert items == SEC_BAD
        assert "FMP data also incomplete" in caplog.text

    def test_obb_fetch_no_cascade_on_quarter(self, monkeypatch, caplog) -> None:
        def fake_fetch(symbol: str, statement_type: str, provider: str, *, period: str = "annual"):
            if provider == "fmp":
                raise AssertionError("quarter no debe llamar a FMP")
            return []

        monkeypatch.setattr(svc, "_fetch_from_provider", fake_fetch)
        with caplog.at_level("WARNING"):
            items = svc._obb_fetch("AAPL", "income", period="quarter")
        assert items == []

    def test_ingest_quarterly_uses_fiscal_period(self, db, monkeypatch) -> None:
        def fake_fetch(ticker: str, statement_type: str, *, fetcher=None, period: str = "annual"):
            return [
                {
                    "period_ending": "2025-06-28",
                    "total_revenue": 25.0,
                    "net_income": 2.0,
                    "fiscal_period": "Q3",
                    "reported_currency": "USD",
                }
            ]

        monkeypatch.setattr(svc, "fetch_statements", fake_fetch)
        created, existing = svc.ingest_statements("AAPL", "income", period="quarter")
        assert (created, existing) == (1, 0)
        stmt = Statement.objects.get(company__ticker="AAPL", statement_type="income")
        assert stmt.fiscal_period == "Q3"


@pytest.fixture
def quarterly_company(db) -> Company:
    return Company.objects.create(ticker="QTTM")


@pytest.fixture
def eight_quarters(db, quarterly_company) -> None:
    ends = [
        date(2025, 9, 27),
        date(2025, 6, 28),
        date(2025, 3, 29),
        date(2024, 12, 28),
        date(2024, 9, 28),
        date(2024, 6, 29),
        date(2024, 3, 30),
        date(2023, 12, 30),
    ]
    for i, period_end in enumerate(ends):
        Statement.objects.create(
            company=quarterly_company,
            statement_type="income",
            period_end=period_end,
            fiscal_year=period_end.year,
            fiscal_period="Q1",
            data={
                "total_revenue": 100.0 + i,
                "net_income": 10.0,
                "total_gross_profit": 40.0,
                "total_operating_income": 15.0,
                "weighted_ave_diluted_shares_os": 1_000.0,
            },
        )
        Statement.objects.create(
            company=quarterly_company,
            statement_type="cash",
            period_end=period_end,
            fiscal_year=period_end.year,
            fiscal_period="Q1",
            data={"net_cash_from_operating_activities": 20.0},
        )
        Statement.objects.create(
            company=quarterly_company,
            statement_type="balance",
            period_end=period_end,
            fiscal_year=period_end.year,
            fiscal_period="Q1",
            data={
                "total_assets": 500.0 + i,
                "total_liabilities": 200.0,
                "retained_earnings": 50.0,
                "total_current_assets": 150.0,
                "total_current_liabilities": 100.0,
                "long_term_debt": 80.0,
            },
        )


class TestTTM:
    def test_ttm_snapshot_sums_flows(self, quarterly_company, eight_quarters) -> None:
        snapshot = _ttm_snapshot(quarterly_company)
        assert snapshot is not None
        assert snapshot.current["total_revenue"] == pytest.approx(100 + 101 + 102 + 103)
        assert snapshot.previous["total_revenue"] == pytest.approx(104 + 105 + 106 + 107)
        assert snapshot.current["total_assets"] == pytest.approx(500.0)
        assert snapshot.current["net_cash_from_operating_activities"] == pytest.approx(80.0)
        assert snapshot.current["weighted_ave_diluted_shares_os"] == 1_000.0

    def test_ttm_snapshot_insufficient_quarters(self, db, quarterly_company) -> None:
        assert _ttm_snapshot(quarterly_company) is None

    def test_scoring_snapshot_falls_back_to_ttm(self, quarterly_company, eight_quarters) -> None:
        DailyPrice.objects.create(
            company=quarterly_company, trade_date=date(2025, 9, 27), close=10.0
        )
        snapshot = scoring_snapshot(quarterly_company)
        assert snapshot is not None
        assert snapshot.current["total_revenue"] == pytest.approx(406.0)
        assert snapshot.market_cap == pytest.approx(10_000.0)


class TestApiIngestPeriod:
    def test_ingest_period_param(self, client, monkeypatch) -> None:
        captured: dict[str, str] = {}

        def fake_ingest(ticker: str, statement_type: str, *, period: str = "annual"):
            captured.setdefault("period", period)
            return (0, 0)

        monkeypatch.setattr("apps.fundamentals.api.ingest_statements", fake_ingest)
        resp = client.post("/api/v1/companies/aapl/financials/ingest?period=quarter")
        assert resp.status_code == 200
        assert captured["period"] == "quarter"

    def test_ingest_invalid_period_422(self, client) -> None:
        resp = client.post("/api/v1/companies/aapl/financials/ingest?period=bogus")
        assert resp.status_code == 422


class TestProviderPeriodMapping:
    def test_quarter_maps_to_quarterly_for_sec(self, monkeypatch) -> None:
        captured: dict[str, str] = {}

        class FakeFundamental:
            @staticmethod
            def income(**kwargs):
                captured.update(kwargs)
                return None

            balance = income
            cash = income

        from openbb import obb

        monkeypatch.setattr(type(obb.equity), "fundamental", FakeFundamental)  # ty: ignore[unresolved-attribute]
        svc._fetch_from_provider("ORCL", "income", "sec", period="quarter")
        assert captured["period"] == "quarterly"

    def test_annual_omits_period_kwarg(self, monkeypatch) -> None:
        captured: dict[str, str] = {}

        class FakeFundamental:
            @staticmethod
            def income(**kwargs):
                captured.update(kwargs)
                return None

            balance = income
            cash = income

        from openbb import obb

        monkeypatch.setattr(type(obb.equity), "fundamental", FakeFundamental)  # ty: ignore[unresolved-attribute]
        svc._fetch_from_provider("ORCL", "income", "sec", period="annual")
        assert "period" not in captured


class TestFMPRequestDelay:
    def test_fmp_provider_sleeps_before_request(self, monkeypatch) -> None:
        sleeps: list[float] = []

        class FakeFundamental:
            @staticmethod
            def income(**kwargs):
                return None

            balance = income
            cash = income

        from openbb import obb

        monkeypatch.setattr(type(obb.equity), "fundamental", FakeFundamental)  # ty: ignore[unresolved-attribute]
        monkeypatch.setattr(svc.time, "sleep", lambda s: sleeps.append(s))
        svc._fetch_from_provider("ORCL", "income", "fmp", period="annual")
        assert sleeps == [RATE_LIMIT_DELAYS["fmp"]]

    def test_sec_provider_does_not_sleep(self, monkeypatch) -> None:
        sleeps: list[float] = []

        class FakeFundamental:
            @staticmethod
            def income(**kwargs):
                return None

            balance = income
            cash = income

        from openbb import obb

        monkeypatch.setattr(type(obb.equity), "fundamental", FakeFundamental)  # ty: ignore[unresolved-attribute]
        monkeypatch.setattr(svc.time, "sleep", lambda s: sleeps.append(s))
        svc._fetch_from_provider("ORCL", "income", "sec", period="annual")
        assert sleeps == []


class TestBudaSharesGuard:
    """Fase 37.2: shares mal escalados abortan la ingesta, sin auto-escalar."""

    def test_ingest_statements_rejects_implausible_shares(self, db) -> None:
        buda = Company.objects.create(ticker="BUDA")
        items = [
            {
                "period_ending": "2025-09-27",
                "total_revenue": 2_900_000.0,
                "net_income": 500_000.0,
                "weighted_ave_diluted_shares_os": 14_000,
                "fiscal_period": "FY",
            }
        ]
        with pytest.raises(svc.CorruptStatementError, match="shares implausibles"):
            svc.ingest_statements("buda", "income", fetcher=lambda: items)
        assert not Statement.objects.filter(company=buda).exists()

    def test_ingest_statements_accepts_plausible_shares(self, db) -> None:
        okco = Company.objects.create(ticker="OKCO")
        items = [
            {
                "period_ending": "2025-09-27",
                "total_revenue": 3_000_000_000.0,
                "net_income": 500_000_000.0,
                "weighted_ave_diluted_shares_os": 160_000_000,
                "fiscal_period": "FY",
            }
        ]
        created, _ = svc.ingest_statements("okco", "income", fetcher=lambda: items)
        assert created == 1
        row = Statement.objects.get(company=okco)
        assert row.data["weighted_ave_diluted_shares_os"] == 160_000_000

    def test_missing_shares_do_not_trigger_guard(self, db) -> None:
        """Caso ONON: IFRS sin shares → ingesta normal; el firewall de cap decide aguas abajo."""
        Company.objects.create(ticker="ONON")
        items = [
            {
                "period_ending": "2025-12-31",
                "total_revenue": 3_014_000_000.0,
                "net_income": 400_000_000.0,
                "weighted_ave_diluted_shares_os": None,
                "fiscal_period": "FY",
            }
        ]
        created, _ = svc.ingest_statements("onon", "income", fetcher=lambda: items)
        assert created == 1
