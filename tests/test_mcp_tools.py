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
        assert result.z_score is None
        assert result.zone is None
        assert result.warning is not None
        assert "Altman Z no aplica" in result.warning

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


class TestFase38MemoryAndHealth:
    """F38.1: memoria del Tribunal y salud del embudo expuestos como tools."""

    def _verdict(self, ticker="AAPL", verdict="BUY"):
        from apps.supply_chain.services.tribunal import TribunalResult

        return TribunalResult(
            ticker=ticker,
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict=verdict,
            rationale=f"sentencia {verdict}",
            model="deepseek/deepseek-v4-flash",
        )

    @pytest.mark.django_db
    def test_get_latest_verdict_routes_to_store(self, company) -> None:
        from apps.supply_chain.services import verdict_store

        verdict_store.record_verdict(self._verdict(), source="mcp")
        out = mcp_server.get_latest_verdict("aapl")
        assert out.verdict == "BUY"
        assert out.source == "mcp"

    @pytest.mark.django_db
    def test_get_latest_verdict_unknown_raises(self, db) -> None:
        with pytest.raises(ValueError, match="sin veredictos"):
            mcp_server.get_latest_verdict("NOPE")

    @pytest.mark.django_db
    def test_get_verdict_history_clamps_limit(self, company, monkeypatch) -> None:
        from apps.supply_chain.services import verdict_store

        seen = {}
        real = verdict_store.verdict_history

        def spy(ticker, *, limit=20):
            seen["limit"] = limit
            return real(ticker, limit=limit)

        monkeypatch.setattr("apps.supply_chain.services.verdict_store.verdict_history", spy)
        verdict_store.record_verdict(self._verdict(), source="mcp")
        rows = mcp_server.get_verdict_history("AAPL", limit=9999)
        assert seen["limit"] == 100
        assert len(rows) == 1

    @pytest.mark.django_db
    def test_get_ingestion_health_returns_payload(self) -> None:
        out = mcp_server.get_ingestion_health()
        assert out.blocks_total == 0
        assert out.last_24h.runs == 0


class TestEvaluateTicker:
    """F38.2: deliberación costosa con contrato exacto."""

    def _build(self):
        from apps.supply_chain.services.tribunal import TribunalResult

        return TribunalResult(
            ticker="MSFT",
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="STRONG_BUY",
            rationale="búnker",
            model="deepseek/deepseek-v4-flash",
        )

    @pytest.mark.django_db
    def test_evaluate_happy_path_persists_as_mcp_source(self, company, monkeypatch) -> None:
        captured = {}

        def fake_record(result, *, source):
            captured["source"] = source
            captured["verdict"] = result.verdict

            class Row:
                company = company
                verdict = result.verdict

            return Row()

        monkeypatch.setattr("apps.core.services.pipeline.ensure_data", lambda t: [])
        monkeypatch.setattr(
            "apps.supply_chain.services.tribunal.run_tribunal", lambda t, model=None: self._build()
        )
        monkeypatch.setattr("apps.supply_chain.services.verdict_store.record_verdict", fake_record)
        out = mcp_server.evaluate_ticker("msft")
        assert out.verdict == "STRONG_BUY"
        assert out.persisted is True
        assert captured["source"] == "mcp"

    @pytest.mark.django_db
    def test_evaluate_blocked_ticker_fails_without_llm(self, company, monkeypatch) -> None:
        from apps.filings.models import IngestionBlock

        IngestionBlock.objects.create(ticker="QQQ", reason="NOT_FOUND")

        def boom(*a, **k):
            raise AssertionError("no debe tocar el LLM")

        monkeypatch.setattr("apps.supply_chain.services.tribunal.run_tribunal", boom)
        with pytest.raises(ValueError, match="bloqueo estructural"):
            mcp_server.evaluate_ticker("qqq")

    @pytest.mark.django_db
    def test_evaluate_tribunal_error_translates(self, company, monkeypatch) -> None:
        from apps.supply_chain.services.llm import LLMError as TLLMError
        from apps.supply_chain.services.tribunal import TribunalError

        monkeypatch.setattr("apps.core.services.pipeline.ensure_data", lambda t: [])

        def boom(t, model=None):
            raise TribunalError("LLM call failed") from TLLMError("x")

        monkeypatch.setattr("apps.supply_chain.services.tribunal.run_tribunal", boom)
        with pytest.raises(ValueError, match="tribunal falló"):
            mcp_server.evaluate_ticker("MSFT")


class TestStaticTokenVerifier:
    """F38.3: bearer token opcional."""

    def test_match_and_mismatch(self) -> None:
        verifier = mcp_server._StaticTokenVerifier("secreto")
        ok = asyncio.run(verifier.verify_token("secreto"))
        assert ok is not None
        assert ok.token == "secreto"
        assert asyncio.run(verifier.verify_token("otro")) is None
