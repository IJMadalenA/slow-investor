#!/usr/bin/env python
"""Servidor MCP slow-investor — tools sobre services puros.

Uso: python mcp_server.py [--transport stdio|sse] [--host 0.0.0.0] [--port 8002]
"""

from __future__ import annotations

import argparse
import os
import re
from datetime import date

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

import django

django.setup()

from fastmcp import FastMCP
from pydantic import BaseModel

from apps.filings.api import FilingContextOut
from apps.filings.models import Company
from apps.filings.services import document as document_svc
from apps.fundamentals.api import RatiosOut
from apps.fundamentals.models import Statement
from apps.fundamentals.services.ratios import compute_ratios
from apps.fundamentals.services.scoring import (
    altman_zone,
    calculate_altman_z_score,
    calculate_piotroski_f_score,
    is_financial_sic,
    scoring_snapshot,
)
from apps.fundamentals.services.statements import common_periods
from apps.market.api import ValuationOut
from apps.market.services.news import get_company_news
from apps.market.services.valuation import valuation_snapshot
from apps.portfolio.schemas import PositionOut
from apps.portfolio.services.positions import active_positions
from apps.supply_chain.services.extract import (
    LLMError,
    SupplyChainResult,
    analyze_company,
)

mcp = FastMCP(
    name="slow-investor",
    version="0.1.0",
    instructions=(
        "Data engine Deep Value: fundamentales SEC (XBRL), ratios, scoring "
        "determinista (Piotroski/Altman), valuación y análisis de cadena de "
        "suministro con veredicto estratégico."
    ),
)


class PiotroskiOut(BaseModel):
    ticker: str
    period_end: date
    previous_period_end: date | None
    score: int | None


class AltmanOut(BaseModel):
    ticker: str
    period_end: date
    z_score: float | None
    zone: str | None
    market_cap: float | None
    warning: str | None = None


def _company(ticker: str) -> Company:
    symbol = ticker.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.\-]{1,16}", symbol):
        raise ValueError(f"ticker inválido: {ticker!r} (formato A-Za-z0-9.-, 1-16 chars)")
    company = Company.objects.filter(ticker=symbol).first()
    if company is None:
        raise ValueError(f"ticker no ingerido: {symbol}")
    return company


@mcp.tool()
def get_ratios(ticker: str) -> RatiosOut:
    """Ratios financieros del último anual (10-K): liquidez, márgenes, ROE/ROA, FCF."""
    company = _company(ticker)
    statements = Statement.objects.filter(company=company, fiscal_period="FY")
    common = common_periods(statements)
    if not common:
        raise ValueError("faltan statements: ejecuta POST /financials/ingest antes")
    period_end = common[-1]
    income = statements.get(period_end=period_end, statement_type="income")
    balance = statements.get(period_end=period_end, statement_type="balance")
    cash = statements.get(period_end=period_end, statement_type="cash")
    ratios = compute_ratios(income.data, balance.data, cash.data)
    if is_financial_sic(company.sic):
        for key in ("debt_to_equity", "current_ratio"):
            if key in ratios:
                ratios[key] = None
    return RatiosOut(
        ticker=company.ticker,
        period_end=period_end,
        ratios=ratios,
    )


@mcp.tool()
def get_piotroski_f_score(ticker: str) -> PiotroskiOut:
    """Piotroski F-Score (0-9) del último anual vs anterior. None si faltan datos críticos."""
    company = _company(ticker)
    snapshot = scoring_snapshot(company)
    if snapshot is None:
        raise ValueError("faltan statements: ejecuta POST /financials/ingest antes")
    score = calculate_piotroski_f_score(snapshot.current, snapshot.previous)
    return PiotroskiOut(
        ticker=company.ticker,
        period_end=snapshot.period_end,
        previous_period_end=snapshot.previous_period_end,
        score=score,
    )


@mcp.tool()
def get_altman_z_score(ticker: str) -> AltmanOut:
    """Altman Z-Score público no financiero + zona (safe/grey/distress). None sin datos."""
    company = _company(ticker)
    snapshot = scoring_snapshot(company)
    if snapshot is None:
        raise ValueError("faltan statements: ejecuta POST /financials/ingest antes")
    if is_financial_sic(company.sic):
        return AltmanOut(
            ticker=company.ticker,
            period_end=snapshot.period_end,
            z_score=None,
            zone=None,
            market_cap=snapshot.market_cap,
            warning=(
                f"Sector financiero/seguros (SIC {company.sic}): Altman Z no aplica. "
                "Usa get_ratios y el dominio bancario (ROE, NIM, LDR, provisiones)."
            ),
        )
    z_score = calculate_altman_z_score(snapshot.current, snapshot.market_cap)
    return AltmanOut(
        ticker=company.ticker,
        period_end=snapshot.period_end,
        z_score=z_score,
        zone=altman_zone(z_score),
        market_cap=snapshot.market_cap,
    )


@mcp.tool()
def get_valuation(ticker: str) -> ValuationOut:
    """Valuación on-the-fly: P/E, P/B, P/S, EV/EBITDA, dividend yield. None sin precios."""
    company = _company(ticker)
    result = valuation_snapshot(company)
    if result is None:
        raise ValueError("no hay precios: ejecuta POST /prices/ingest antes")
    return ValuationOut(**result)


@mcp.tool()
def get_latest_10k_context(ticker: str) -> FilingContextOut:
    """Último 10-K/20-F: Item 1 Business + 1A Risk Factors, texto limpio listo para LLM."""
    try:
        ctx = document_svc.get_latest_annual_context(ticker)
    except document_svc.FilingNotFoundError:
        raise ValueError(f"sin 10-K/20-F ingerido para {ticker.upper()}") from None
    return FilingContextOut(**document_svc.filing_context_to_dict(ctx))


@mcp.tool()
def analyze_supply_chain(ticker: str, refresh: bool = False) -> SupplyChainResult:
    """Análisis LLM (3 llamadas): proveedores, clientes, riesgos y veredicto estratégico."""
    try:
        return analyze_company(ticker, refresh=refresh)
    except document_svc.FilingNotFoundError:
        raise ValueError(f"sin 10-K/20-F ingerido para {ticker.upper()}") from None
    except LLMError as exc:
        raise ValueError(f"análisis LLM falló: {exc}") from exc


@mcp.tool()
def get_portfolio_positions(ticker: str | None = None) -> list[PositionOut]:
    """Posiciones activas del portfolio (opcionalmente filtradas por ticker). Solo lectura."""
    return active_positions(ticker)


@mcp.tool()
def search_company_news(ticker: str, company_name: str | None = None) -> list[dict[str, str]]:
    """Noticias en tiempo real de una empresa vía SearXNG interno (radar geopolítico).

    Devuelve hasta 7 items {title, snippet, url}. Si SearXNG no responde,
    lista vacía (sin error).
    """
    symbol = ticker.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.\-]{1,16}", symbol):
        raise ValueError(f"ticker inválido: {ticker!r} (formato A-Za-z0-9.-, 1-16 chars)")
    company = Company.objects.filter(ticker=symbol).first()
    if company is None:
        raise ValueError(f"ticker no ingerido: {symbol}")
    return get_company_news(symbol, company_name or company.name or symbol)


def main() -> None:
    parser = argparse.ArgumentParser(description="Servidor MCP slow-investor")
    parser.add_argument("--transport", default="stdio", choices=["stdio", "sse"])
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args()
    if args.transport == "sse":
        mcp.run(transport="sse", host=args.host, port=args.port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
