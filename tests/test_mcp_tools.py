"""Tests de enrutamiento de las tools MCP (sin levantar el server).

Cada tool es un wrapper 1:1 de services ya testeados; aquí verificamos
que el wrapper conecta el service correcto y traduce errores a ValueError.
"""

import asyncio
from datetime import date

import pytest

import mcp_server
from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.portfolio.models import Position


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="AAPL")


@pytest.fixture
def annual_statements(db, company) -> None:
    for period_end in (date(2024, 9, 28), date(2025, 9, 27)):
        for statement_type, data in {
            "income": {
                "net_income": 100_000_000,
                "total_revenue": 390_000_000,
                "total_gross_profit": 170_000_000,
                "total_operating_income": 130_000_000,
                "diluted_eps": 7.0,
                "weighted_ave_diluted_shares_os": 15_000_000_000,
            },
            "balance": {
                "total_current_assets": 150_000_000_000,
                "total_current_liabilities": 180_000_000_000,
                "retained_earnings": 10_000_000_000,
                "total_assets": 365_000_000_000,
                "total_liabilities": 300_000_000_000,
                "long_term_debt": 90_000_000_000,
            },
            "cash": {
                "net_cash_from_operating_activities": 120_000_000_000,
                "purchase_of_plant_property_and_equipment": 10_000_000_000,
            },
        }.items():
            mcp_server.Statement.objects.create(
                company=company,
                statement_type=statement_type,
                period_end=period_end,
                fiscal_year=period_end.year,
                fiscal_period="FY",
                data=data,
            )


class TestToolRouting:
    def test_get_ratios_routes_to_compute_ratios(self, company, annual_statements) -> None:
        result = mcp_server.get_ratios("aapl")
        assert result.ticker == "AAPL"
        assert result.period_end == date(2025, 9, 27)
        assert result.ratios["current_ratio"] == pytest.approx(150_000_000_000 / 180_000_000_000)

    def test_get_piotroski_routes_to_scoring(self, company, annual_statements) -> None:
        result = mcp_server.get_piotroski_f_score("aapl")
        assert result.ticker == "AAPL"
        assert result.period_end == date(2025, 9, 27)
        assert result.previous_period_end == date(2024, 9, 28)
        assert isinstance(result.score, int)

    def test_get_altman_routes_to_scoring(self, company, annual_statements) -> None:
        DailyPrice.objects.create(company=company, trade_date=date(2025, 9, 27), close=200.0)
        result = mcp_server.get_altman_z_score("aapl")
        assert result.ticker == "AAPL"
        assert result.market_cap == pytest.approx(3_000_000_000_000)
        assert result.zone in {"safe", "grey", "distress"}

    def test_get_valuation_routes_to_valuation(self, company, annual_statements) -> None:
        DailyPrice.objects.create(company=company, trade_date=date(2025, 9, 27), close=200.0)
        result = mcp_server.get_valuation("aapl")
        assert result.ticker == "AAPL"
        assert result.market_cap == pytest.approx(3_000_000_000_000)
        assert result.pe_ratio is not None

    def test_get_portfolio_positions_routes_to_service(self, company) -> None:
        Position.objects.create(
            company=company,
            average_buy_price="150.0000",
            shares="10.0000",
            entry_date=date(2025, 1, 15),
        )
        result = mcp_server.get_portfolio_positions()
        assert len(result) == 1
        assert result[0].ticker == "AAPL"
        filtered = mcp_server.get_portfolio_positions("aapl")
        assert len(filtered) == 1

    def test_unknown_ticker_raises_value_error(self, db) -> None:
        with pytest.raises(ValueError, match="ticker no ingerido"):
            mcp_server.get_ratios("ZZZZ")

    def test_invalid_ticker_format_raises_value_error(self, db) -> None:
        with pytest.raises(ValueError, match="ticker inválido"):
            mcp_server.get_ratios("bad ticker!")

    def test_empty_ticker_raises_value_error(self, db) -> None:
        with pytest.raises(ValueError, match="ticker inválido"):
            mcp_server.get_ratios("")

    def test_get_latest_10k_context_routes_to_document(self, monkeypatch, company) -> None:
        from apps.filings.services.document import FilingContext

        ctx = FilingContext(
            ticker="AAPL",
            accession_number="0000320193-25-000079",
            form_type="10-K",
            filing_date=date(2025, 10, 31),
            primary_document="aapl-20250927.htm",
            sections={"business": "text", "risk_factors": "risk"},
            char_counts={"business": 4, "risk_factors": 4},
        )
        monkeypatch.setattr(mcp_server.document_svc, "get_latest_annual_context", lambda t: ctx)
        result = mcp_server.get_latest_10k_context("aapl")
        assert result.ticker == "AAPL"
        assert result.sections["business"] == "text"

    def test_mcp_registers_all_tools(self) -> None:
        tool_names = {tool.name for tool in asyncio.run(mcp_server.mcp.list_tools())}
        assert {
            "get_ratios",
            "get_piotroski_f_score",
            "get_altman_z_score",
            "get_valuation",
            "get_latest_10k_context",
            "analyze_supply_chain",
            "get_portfolio_positions",
            "search_company_news",
        } <= tool_names

    def test_get_ratios_ignores_quarterly(self, company, annual_statements) -> None:
        """Bug c55d104 en MCP: quarters más recientes no deben contaminar ratios anuales."""
        mcp_server.Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=date(2026, 3, 31),
            fiscal_period="Q2",
            data={"net_income": 5.0, "total_revenue": 7.0},
        )
        result = mcp_server.get_ratios("aapl")
        assert result.period_end == date(2025, 9, 27)
        assert result.ratios["net_margin"] == pytest.approx(100_000_000 / 390_000_000)

    def test_search_company_news_prefers_company_name(self, company, monkeypatch) -> None:
        company.name = "Apple Inc."
        company.save(update_fields=["name"])
        captured: dict[str, str | None] = {}

        def fake_news(symbol: str, company_name: str | None) -> list[dict[str, str]]:
            captured["symbol"] = symbol
            captured["name"] = company_name
            return []

        monkeypatch.setattr(mcp_server, "get_company_news", fake_news)
        mcp_server.search_company_news("aapl")
        assert captured == {"symbol": "AAPL", "name": "Apple Inc."}


class TestAltmanFinancialWarning:
    def test_altman_masks_for_financial_sic(self, company, annual_statements) -> None:
        company.sic = "6021"
        company.save(update_fields=["sic"])
        DailyPrice.objects.create(company=company, trade_date=date(2025, 9, 27), close=200.0)
        result = mcp_server.get_altman_z_score("aapl")
        assert result.z_score == 3.0
        assert result.zone == "SAFE (BANKING EXEMPTION)"
        assert result.warning is not None
        assert "structural placeholder" in result.warning

    def test_altman_no_warning_for_non_financial(self, company, annual_statements) -> None:
        company.sic = "3571"
        company.save(update_fields=["sic"])
        DailyPrice.objects.create(company=company, trade_date=date(2025, 9, 27), close=200.0)
        result = mcp_server.get_altman_z_score("aapl")
        assert result.warning is None
        assert result.z_score is not None

    def test_ratios_mask_bank_metrics_for_financial_sic(self, db) -> None:
        company = Company.objects.create(ticker="JPM", sic="6021")
        for statement_type, data in {
            "income": {"total_revenue": 1000.0, "total_gross_profit": 400.0, "net_income": 100.0},
            "balance": {
                "total_current_assets": 100.0,
                "total_current_liabilities": 50.0,
                "total_assets": 200.0,
                "total_liabilities": 100.0,
                "retained_earnings": 20.0,
            },
            "cash": {"net_cash_from_operating_activities": 300.0},
        }.items():
            mcp_server.Statement.objects.create(
                company=company,
                statement_type=statement_type,
                period_end=date(2025, 9, 27),
                fiscal_year=2025,
                fiscal_period="FY",
                data=data,
            )
        result = mcp_server.get_ratios("jpm")
        assert result.ratios["debt_to_equity"] is None
        assert result.ratios["current_ratio"] is None
        assert result.ratios["net_margin"] == pytest.approx(0.1)
