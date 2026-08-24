"""Briefing compuesto (Fase 46): una llamada, todo el contexto del Quant.

Contrato: solo lectura sobre la DB existente — SIN ingesta y SIN LLM. La
frescura es responsabilidad del flujo previo (ingesta diaria 02:00 /
evaluate_ticker). ~100ms frente a los 1-5 min de un tribunal.

Cada sección se aísla con _safe(): un fallo parcial devuelve
{"error": ...} en su bloque y nunca tumba el briefing completo. La única
excepción que propaga es ticker desconocido.

Economía de tokens: rationale del veredicto recortado a 300 chars (el texto
íntegro sigue disponible vía get_latest_verdict).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from django.utils import timezone

logger = logging.getLogger(__name__)

RATIONALE_MAX_CHARS = 300


def _safe(section: str, fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception:
        logger.warning("briefing sección %s falló", section, exc_info=True)
        return {"error": f"sección {section} indisponible"}


def _trim(text: str, limit: int = RATIONALE_MAX_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def company_brief(ticker: str, days: int = 90) -> dict[str, Any]:
    """Briefing completo de una empresa para subagentes. Solo un ticker
    desconocido lanza ValueError; todo lo demás se degrada con elegancia."""
    from apps.filings.models import Company
    from apps.filings.services.insider import conviction_note, insider_summary
    from apps.fundamentals.services.ratios import compute_ratios
    from apps.fundamentals.services.scoring import (
        altman_zone,
        calculate_altman_z_score,
        calculate_piotroski_f_score,
        is_financial_sic,
        scoring_snapshot,
    )
    from apps.fundamentals.services.sector_profile import sector_note_for
    from apps.fundamentals.services.statements import latest_annual_statements
    from apps.market.services import dividends as dividends_svc
    from apps.market.services import fair_value as fair_value_svc
    from apps.market.services.news import get_company_news
    from apps.portfolio.services import proposal as proposal_svc
    from apps.supply_chain.services.verdict_store import latest_verdict

    symbol = ticker.strip().upper()
    company = Company.objects.filter(ticker=symbol).first()
    if company is None:
        raise ValueError(f"empresa no ingerida: {symbol}")
    assert company is not None  # narrowing para las closures de sección

    def ratios_section() -> dict[str, Any]:
        income, balance, cash = latest_annual_statements(company.id)
        if income is None:
            return {"error": "sin statements anuales completos"}
        ratios = compute_ratios(income, balance or {}, cash or {})
        if is_financial_sic(company.sic):
            for key in ("debt_to_equity", "current_ratio"):
                ratios[key] = None
        return ratios

    def scoring_section() -> dict[str, Any]:
        snapshot = scoring_snapshot(company)
        if snapshot is None:
            return {"note": "scoring indisponible (faltan statements)"}
        z = calculate_altman_z_score(snapshot.current, snapshot.market_cap)
        return {
            "piotroski_f_score": calculate_piotroski_f_score(snapshot.current, snapshot.previous),
            "altman_z_score": z,
            "altman_zone": altman_zone(z) if z is not None else None,
        }

    def valuation_section() -> dict[str, Any]:
        from apps.market.services.valuation import valuation_snapshot

        result = valuation_snapshot(company)
        if result is None:
            return {"note": "sin precios locales"}
        return dict(result)

    def verdict_section() -> dict[str, Any]:
        row = latest_verdict(symbol)
        if row is None:
            return {"note": "sin veredictos registrados"}
        return {
            "verdict": row.verdict,
            "source": row.source,
            "created_at": row.created_at.isoformat(),
            "rationale": _trim(row.rationale),
        }

    def outcome_stats_section() -> dict[str, Any] | None:
        from apps.supply_chain.services import outcomes

        row = latest_verdict(symbol)
        if row is None:
            return None
        return outcomes.build_scorecard().get("by_verdict_level", {}).get(row.verdict)

    def news_section() -> list[dict[str, str]]:
        items = get_company_news(symbol, company.name or symbol)
        return [
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("snippet", "")[:120],
            }
            for item in items[:5]
        ]

    div_profile = dividends_svc.dividend_profile(company)
    brief: dict[str, Any] = {
        "ticker": symbol,
        "name": company.name,
        "sector": company.sector,
        "sic": company.sic,
        "exchange": company.exchange,
        "generated_at": timezone.now().isoformat(),
        "ratios": _safe("ratios", ratios_section),
        "scoring": _safe("scoring", scoring_section),
        "valuation": _safe("valuation", valuation_section),
        "fair_value": _safe("fair_value", lambda: fair_value_svc.fair_value(symbol)),
        "verdict": _safe("verdict", verdict_section),
        "outcome_stats": _safe("outcome_stats", outcome_stats_section),
        "proposal": _safe("proposal", lambda: proposal_svc.position_proposal(symbol)),
        "insiders": _safe("insiders", lambda: insider_summary(symbol, days=days)),
        "dividends": _safe(
            "dividends",
            lambda: {
                key: div_profile[key]
                for key in ("has_dividend", "streak_years", "label", "payout_ratio")
            },
        ),
        "news": _safe("news", news_section),
        "quant_context": [
            sector_note_for(company),
            conviction_note(symbol),
            dividends_svc.dividend_note(symbol),
        ],
    }
    return brief
