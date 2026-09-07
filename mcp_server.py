#!/usr/bin/env python
"""Servidor MCP slow-investor — tools sobre services puros.

Uso: python mcp_server.py [--transport stdio|sse] [--host 0.0.0.0] [--port 8002]
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
from datetime import date

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

import django

django.setup()

from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken, TokenVerifier
from pydantic import BaseModel

from apps.core.api import HealthIngestionOut
from apps.core.services import ingestion_telemetry
from apps.filings.api import FilingContextOut
from apps.filings.models import Company
from apps.market.models import DividendPayment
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
from apps.portfolio.services import proposal
from apps.supply_chain.api import VerdictOut
from apps.supply_chain.services import outcomes, verdict_store
from apps.supply_chain.services.extract import (
    LLMError,
    SupplyChainResult,
    analyze_company,
)

mcp = FastMCP(
    name="slow-investor",
    version="0.3.0",
    instructions=(
        "Data engine Deep Value: fundamentales SEC (XBRL), ratios, scoring "
        "determinista (Piotroski/Altman), valuación, cadena de suministro con "
        "veredicto estratégico y Tribunal de inversión (5 roles LLM) con "
        "memoria auditable y outcome tracking (hit-rate vs mercado, Fase 40). "
        "Incluye radar geopolítico, salud del embudo de ingesta, scorecard del "
        "comité y propuesta de sizing determinista. Las herramientas de "
        "deliberación son costosas: lee primero, delibera después."
    ),
)


class _StaticTokenVerifier(TokenVerifier):
    """Bearer token estático opcional (F38.3): activa MCP_AUTH_TOKEN."""

    def __init__(self, expected: str) -> None:
        super().__init__()
        self._expected = expected

    async def verify_token(self, token: str) -> AccessToken | None:
        if secrets.compare_digest(token, self._expected):
            return AccessToken(token=token, client_id="slow-investor-client", scopes=[])
        return None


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


class TradeBlueprintOut(BaseModel):
    ticker: str
    verdict: str
    thesis_state: str
    status: str
    order_status: str | None
    entry_price: float
    atr_value: float
    atr_multiple: float
    sl_price: float
    stop_distance: float
    tp_price: float
    fair_value_price: float
    shares: int
    capital_at_risk: float
    position_value: float
    risk_pct: float
    equity_value: float
    order_type: str
    limit_price: float
    entry_tif: str
    oco_tif: str
    oco_spec: dict


@mcp.tool()
def get_trade_blueprint(ticker: str) -> TradeBlueprintOut:
    """Póliza táctica Risk-First (Fase 58) del último veredicto BUY vigente:
    ATR, SL inmutable, TP con techo en fair_value, tamaño geométrico y
    especificación LIMIT+OCO (entrada DAY, protección GTC). 404 si no existe."""
    from apps.tactics.models import TradeBlueprint

    symbol = ticker.strip().upper()
    bp = (
        TradeBlueprint.objects.filter(outcome__verdict__company__ticker=symbol)
        .select_related("outcome__verdict__company")
        .first()
    )
    if bp is None:
        raise ValueError(f"sin blueprint táctico para {symbol}")
    return TradeBlueprintOut(
        ticker=bp.outcome.verdict.company.ticker,
        verdict=bp.outcome.verdict.verdict,
        thesis_state=bp.outcome.thesis_state,
        status=bp.status,
        order_status=bp.order_status,
        entry_price=float(bp.entry_price),
        atr_value=float(bp.atr_value),
        atr_multiple=float(bp.atr_multiple),
        sl_price=float(bp.sl_price),
        stop_distance=float(bp.stop_distance),
        tp_price=float(bp.tp_price),
        fair_value_price=float(bp.fair_value_price),
        shares=bp.shares,
        capital_at_risk=float(bp.capital_at_risk),
        position_value=float(bp.position_value),
        risk_pct=float(bp.risk_pct),
        equity_value=float(bp.equity_value),
        order_type=bp.order_type,
        limit_price=float(bp.limit_price),
        entry_tif=bp.entry_tif,
        oco_tif=bp.oco_tif,
        oco_spec=bp.oco_spec,
    )


class IntrinsicValueOut(BaseModel):
    ticker: str
    period_end: str
    model_used: str
    fair_value: float
    dcf_value: float | None
    graham_value: float | None
    fcf: float | None
    net_debt: float | None
    eps_diluted: float | None
    shares_outstanding_diluted: float | None
    tangible_book_value: float | None
    warnings: list[str]


@mcp.tool()
def get_intrinsic_value(ticker: str) -> IntrinsicValueOut:
    """Ancla de valor intrínseco (Fase 59 + Reapertura Táctica 2026-09): DCF
    de dos fases para el negocio ligero, mixto min(DCF, Graham) para el
    pesado. Facts XBRL crudos. DCF: 5 años explícitos al crecimiento
    g1=clamp(ROIC proxy=FCF/(deuda_neta+book_tangible), 4.5%, 10%) — fallback
    CAGR FCF histórico, luego 4.5% — seguidos de terminal Gordon tg=2.5%.
    Descuento dinámico: r=8.5% si market cap ≥ $10B, r=10% el resto.
    Graham: sqrt(22.5 x EPS x BVPS tangible). La deuda neta usa SOLO deuda
    financiera (jamás total_liabilities). 404 si no hay ancla calculada."""
    from apps.fundamentals.services.intrinsic import intrinsic_anchor

    symbol = ticker.strip().upper()
    company = Company.objects.filter(ticker=symbol).first()
    if company is None:
        raise ValueError(f"empresa no ingerida: {symbol}")
    fact = intrinsic_anchor(company)
    if fact is None or fact.fair_value is None:
        raise ValueError(f"sin ancla intrínseca para {symbol}: ejecuta fetch_intrinsic_anchors")
    return IntrinsicValueOut(
        ticker=company.ticker,
        period_end=str(fact.period_end),
        model_used=fact.model_used,
        fair_value=float(fact.fair_value),
        dcf_value=float(fact.dcf_value) if fact.dcf_value is not None else None,
        graham_value=float(fact.graham_value) if fact.graham_value is not None else None,
        fcf=float(fact.fcf) if fact.fcf is not None else None,
        net_debt=float(fact.net_debt) if fact.net_debt is not None else None,
        eps_diluted=float(fact.eps_diluted) if fact.eps_diluted is not None else None,
        shares_outstanding_diluted=(
            float(fact.shares_outstanding_diluted)
            if fact.shares_outstanding_diluted is not None
            else None
        ),
        tangible_book_value=(
            float(fact.tangible_book_value) if fact.tangible_book_value is not None else None
        ),
        warnings=fact.warnings or [],
    )


@mcp.tool()
def get_portfolio_positions(ticker: str | None = None) -> list[PositionOut]:
    """Posiciones activas del portfolio (opcionalmente filtradas por ticker). Solo lectura."""
    return active_positions(ticker)


@mcp.tool()
def get_portfolio_stress() -> dict:
    """Estrés de cartera (Fase 50): vista agregada de posiciones activas.

    Por ticker: P/L latente, peso vs cap del nivel, zona Altman, upside vs
    ancla y warnings. Agregados: valor total, brechas de cap, holdings en
    distress y cheap (≥+25% vs ancla). Composición pura, cero red.
    """
    from apps.portfolio.services.stress import portfolio_stress

    return portfolio_stress()


@mcp.tool()
def get_quality_trends(ticker: str, years: int = 5) -> list[dict]:
    """Tendencia multi-año de calidad (Fase 52): Piotroski F y Altman Z por
    periodo anual completo. Market cap histórico reconstruido determinísticamente
    (shares x close cercana al period_end +/-30d); sin precio cercano el Z es None.
    Ticker no ingerido → error."""
    from apps.fundamentals.services.trends import quality_trends

    company = _company(ticker)
    return quality_trends(company.ticker, years=years)


@mcp.tool()
def get_sweep_compare(days: int = 7, limit: int = 12) -> list[dict]:
    """Comparador de candidatos (Fase 52): últimos supervivientes del radar
    ordenados por fecha/FCF yield con P/E, EV/EBITDA y FCF yield lado a lado.
    Solo lectura sobre el sweep ya ejecutado; sin joyas recientes → lista vacía."""
    from apps.market.services.radar import sweep_compare

    return sweep_compare(days=days, limit=limit)


@mcp.tool()
def get_sector_rotation(months: int = 6) -> dict:
    """Rotación sectorial del radar (Fase 52): conteo de joyas del sweep por
    sector (SIC-2) agrupado por semana ISO. Muestra hacia dónde se mueve la caza."""
    from apps.market.services.radar import sector_rotation

    return sector_rotation(months=months)


@mcp.tool()
def get_whale_consensus(ticker: str, days: int = 90) -> dict:
    """Consenso de compra de ballenas sobre un ticker (Fase 56.d): insiders
    (Form 4, cluster si ≥2 reporteros y ≥$10k), superinversores (deltas 13F)
    y políticos (STOCK Act). whale_count = filers totales comprando."""
    from apps.whales.services.consensus import get_whale_consensus

    return get_whale_consensus(ticker, days)


@mcp.tool()
def get_upcoming_events(days_ahead: int = 45) -> dict:
    """Calendario de eventos próximos (Fase 52): ex-dividendos proyectados y
    ventanas esperadas del próximo 10-K/10-Q para posiciones activas y watchlist.
    Proyección determinista desde historial local, siempre marcada estimated=true."""
    from apps.market.services.calendar import upcoming_events

    return upcoming_events(days_ahead=days_ahead)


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


# --- Fase 38: memoria del Tribunal, salud y deliberación ---


@mcp.tool()
def get_latest_verdict(ticker: str) -> VerdictOut:
    """Último veredicto del Tribunal para un ticker, con rationale.
    Error si la empresa nunca fue evaluada."""
    row = verdict_store.latest_verdict(ticker)
    if row is None:
        raise ValueError(f"sin veredictos registrados para {ticker.strip().upper()}")
    return VerdictOut(
        ticker=row.company.ticker,
        verdict=row.verdict,
        rationale=row.rationale,
        model=row.model,
        source=row.source,
        estimated_cost=float(row.estimated_cost),
        created_at=row.created_at,
    )


@mcp.tool()
def get_verdict_history(ticker: str, limit: int = 20) -> list[VerdictOut]:
    """Historial de veredictos del Tribunal (más reciente primero).
    Muestra la deriva del comité a lo largo del tiempo."""
    rows = verdict_store.verdict_history(ticker, limit=min(max(limit, 1), 100))
    if not rows:
        raise ValueError(f"sin veredictos registrados para {ticker.strip().upper()}")
    return [
        VerdictOut(
            ticker=row.company.ticker,
            verdict=row.verdict,
            rationale=row.rationale,
            model=row.model,
            source=row.source,
            estimated_cost=float(row.estimated_cost),
            created_at=row.created_at,
        )
        for row in rows
    ]


@mcp.tool()
def get_ingestion_health() -> HealthIngestionOut:
    """Salud del embudo de ingesta: bloqueos estructurales por razón y
    métricas de corridas 24h/7d (exitosas/fallidas, intercepciones BUDA)."""
    return HealthIngestionOut(**ingestion_telemetry.build_report())


@mcp.tool()
def get_tribunal_scorecard() -> dict:
    """Precisión histórica del Tribunal (Fase 40): hit-rate y alpha mediano
    vs equal-weight del universo, por source, nivel de veredicto y modelo.
    Lee esto antes de fiarte de un veredicto aislado."""
    return outcomes.build_scorecard()


class ProposalOut(BaseModel):
    ticker: str
    verdict: str
    verdict_source: str
    verdict_age_days: int
    action: str
    current_weight_pct: float
    max_weight_pct: float
    suggested_weight_pct: float
    headroom_pct: float
    hit_rate_level: float | None
    level_samples: int
    fair_value_price: float | None
    upside_pct: float | None
    vs_sector: dict
    warnings: list[str]
    rationale: str


@mcp.tool()
def get_position_proposal(ticker: str) -> ProposalOut:
    """Propuesta de sizing (Fase 40) para el subagente Quant: acción sugerida
    (OPEN_NEW/ADD_DCA/HOLD_OBSERVE/NONE), peso máximo por nivel de veredicto
    (STRONG_BUY 5% · BUY 3% · SPECULATIVE_BUY 1.5%), guardas Altman, hit-rate
    histórico del nivel y ancla de fair value con upside (Fase 41).
    Solo lectura: nunca escribe en la cartera."""
    return ProposalOut(**proposal.position_proposal(ticker))


@mcp.tool()
def get_insider_activity(ticker: str, days: int = 90) -> dict:
    """Convicción interna (Fase 44): compras open-market Form 4 (código P)
    de directivos en los últimos N días. Devuelve agregado (compras, valor
    total, desglose por cargo) + últimas transacciones. Sin registros →
    agregado en cero (no es error)."""
    from apps.filings.services.insider import conviction_note, insider_summary

    company = _company(ticker)
    summary = insider_summary(company.ticker, days=days)
    summary["days"] = days
    summary["quant_note"] = conviction_note(company.ticker, days=days)
    return summary


@mcp.tool()
def get_dividend_profile(ticker: str) -> dict:
    """Columna vertebral de dividendos (Fase 45): racha de años consecutivos
    de subida, etiqueta (King/Aristócrata/Grower), payout ratio sobre EPS y
    totales anuales. Sin historial → 'Sin dividendo' (no es error)."""
    from apps.market.services import dividends as dividends_svc

    company = _company(ticker)
    profile = dividends_svc.dividend_profile(company)
    payments = DividendPayment.objects.filter(company=company).order_by("-ex_date")[:12]
    profile["recent_payments"] = [
        {"ex_date": str(row.ex_date), "amount": row.amount} for row in payments
    ]
    profile["quant_note"] = dividends_svc.dividend_note(company.ticker)
    return profile


@mcp.tool()
def get_company_brief(ticker: str, days: int = 90) -> dict:
    """⭐ Briefing compuesto (Fase 46): TODO el contexto del Quant en una
    llamada — ratios, scoring, valuation, fair value, último veredicto,
    hit-rate histórico, propuesta de sizing, insiders, dividendos y noticias.
    Solo lectura sobre datos ya ingestados: sin LLM y sin red (salvo
    noticias). Rationale recortado; el íntegro vía get_latest_verdict.
    Secciones degradadas llevan {"error": ...} en su bloque."""
    from apps.core.services.brief import company_brief

    return company_brief(ticker, days=days)


class EvaluateOut(BaseModel):
    ticker: str
    verdict: str
    rationale: str
    model: str
    persisted: bool


@mcp.tool()
def evaluate_ticker(ticker: str, model: str | None = None) -> EvaluateOut:
    """⚠️ ACCIÓN COSTOSA — Tribunal completo (5 roles LLM) sobre un ticker:
    ingesta de datos + deliberación paralela + persistencia del veredicto.
    LATENCIA: 1-5 minutos. COSTE: ~$0.025 por llamada (DeepSeek V4 Pro,
    Fase LLM); el Juez K3 solo entra por compuerta y sube el total.
    Si el ticker tiene defecto estructural conocido o la ingesta falla,
    error sin gastar LLM."""
    from apps.supply_chain.services.tribunal import evaluate_and_record

    result = evaluate_and_record(ticker, model, source="mcp")
    return EvaluateOut(**result)


def main() -> None:
    parser = argparse.ArgumentParser(description="Servidor MCP slow-investor")
    parser.add_argument("--transport", default="stdio", choices=["stdio", "sse", "http"])
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args()
    token = os.environ.get("MCP_AUTH_TOKEN")
    if token and args.transport in ("sse", "http"):
        mcp.auth = _StaticTokenVerifier(token)
        print(f"MCP: bearer auth activo en {args.transport} ({args.host}:{args.port})")
    if args.transport == "sse":
        mcp.run(transport="sse", host=args.host, port=args.port)
    elif args.transport == "http":
        # Streamable-http: el transport que consumen los clientes MCP remotos
        # modernos (opencode, Claude, etc.). Endpoint en /mcp.
        mcp.run(transport="http", host=args.host, port=args.port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
