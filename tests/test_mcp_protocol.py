"""Smoke de protocolo MCP (dogfood F52): las tools vía cliente real, no wrappers.

tests/test_mcp_tools.py prueba los wrappers 1:1; este archivo ejercita el
cableado completo — registro, esquemas, serialización JSON y errores — usando
un Client fastmcp in-memory contra mcp_server.mcp.
"""

import asyncio
from datetime import date

import pytest

import mcp_server
from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.market.models import DailyPrice, SweepSurvivor
from apps.portfolio.models import Position
from apps.supply_chain.models import TribunalVerdict

NEW_TOOLS = [
    "get_portfolio_stress",
    "get_quality_trends",
    "get_sweep_compare",
    "get_sector_rotation",
    "get_upcoming_events",
]


def call(name: str, args: dict | None = None):
    """Llamada protocolo real → payload parseado.

    fastmcp 3 eleva los errores de tool como ToolError al consumidor —
    exactamente lo que vería un agente real.
    """

    async def _inner():
        from fastmcp import Client
        from fastmcp.exceptions import ToolError

        async with Client(mcp_server.mcp) as client:
            try:
                result = await client.call_tool(name, args or {})
                return result.data, result.is_error
            except ToolError as exc:
                return str(exc), True

    return asyncio.run(_inner())


def list_tool_names() -> set[str]:
    async def _inner():
        from fastmcp import Client

        async with Client(mcp_server.mcp) as client:
            return {t.name for t in await client.list_tools()}

    return asyncio.run(_inner())


# transaction=True: las tools corren en otro hilo (anyio) y solo ven datos
# COMMITEADOS — la transacción por-test de pytest-django les es invisible.
@pytest.fixture
def scenario(transactional_db):
    """Escenario mínimo no vacío: posición DCA, statements 2 años, joyas."""
    company = Company.objects.create(ticker="DOGF", cik="0000000420", sic="3310")
    peer = Company.objects.create(ticker="PEER", cik="0000000421", sic="3320")
    Position.objects.create(
        company=company,
        average_buy_price="100",
        shares="10",
        entry_date=date(2026, 1, 15),
    )
    DailyPrice.objects.create(company=company, trade_date=date(2026, 8, 20), close=110)
    for year, revenue in ((2024, 1000.0), (2025, 1200.0)):
        period_end = date(year, 12, 31)
        for statement_type, data in (
            ("income", {"total_revenue": revenue}),
            ("balance", {}),
            ("cash", {}),
        ):
            Statement.objects.create(
                company=company,
                statement_type=statement_type,
                period_end=period_end,
                fiscal_period="FY",
                data=data,
            )
    SweepSurvivor.objects.create(company=company, swept_at=date.today(), fcf_yield=0.12)
    SweepSurvivor.objects.create(company=peer, swept_at=date.today(), fcf_yield=0.08)
    TribunalVerdict.objects.create(
        company=company,
        source="hunt",
        verdict="SELL",
        rationale="r",
        model="deepseek/deepseek-v4-flash",
    )
    return {"company": company, "peer": peer}


def test_protocol_lists_new_tools(scenario) -> None:
    names = list_tool_names()
    missing = [t for t in NEW_TOOLS if t not in names]
    assert not missing


def test_stress_via_protocol_returns_payload(scenario) -> None:
    payload, is_error = call("get_portfolio_stress")
    assert not is_error
    assert payload["totals"]["tickers"] == 1
    row = payload["positions"][0]
    assert row["ticker"] == "DOGF"
    # Veredicto SELL sobre posición activa: sin cap y señalizada (F50).
    assert row["max_weight_pct"] is None
    assert payload["non_buy_holdings"] == [{"ticker": "DOGF", "verdict": "SELL"}]


def test_quality_trends_via_protocol(scenario) -> None:
    payload, is_error = call("get_quality_trends", {"ticker": "DOGF"})
    assert not is_error
    periods = [row["period_end"] for row in payload]
    assert periods == ["2024-12-31", "2025-12-31"]
    # Statements sin campos críticos → scores None y gaps explicítos por fila.
    first = payload[0]
    assert first["piotroski_f_score"] is None
    assert "total_current_assets" in first["data_gaps"]
    assert "total_revenue" not in first["data_gaps"]  # sí estaba presente


def test_radar_via_protocol(scenario) -> None:
    compare, is_error = call("get_sweep_compare", {"days": 7})
    assert not is_error
    tickers = [row["ticker"] for row in compare]
    assert tickers == ["DOGF", "PEER"]

    rotation, _ = call("get_sector_rotation", {"months": 3})
    current_weeks = rotation["weeks"]
    assert current_weeks
    assert current_weeks[-1]["total"] >= 2


def test_calendar_via_protocol_empty_watchlist_quiet(db, monkeypatch) -> None:
    from apps.core.services import margin_watch

    monkeypatch.setattr(margin_watch, "build_watchlist", lambda: set(), raising=True)
    payload, is_error = call("get_upcoming_events", {"days_ahead": 30})
    assert not is_error
    assert payload == {"dividends": [], "filings": []}


def test_unknown_ticker_error_is_controlled_via_protocol(db) -> None:
    payload, is_error = call("get_quality_trends", {"ticker": "NOPE9"})
    assert is_error
    # El wrapper del server traduce ValueError → error de tool con mensaje.
    assert "ticker no ingerido: NOPE9" in str(payload)
