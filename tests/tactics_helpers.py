"""Helpers tácticos compartidos por los módulos de test (blueprint/broker).

Cero acoplamiento entre módulos de test: importan de aquí, no entre sí.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from apps.filings.models import Company
from apps.fundamentals.models import ValuationFact
from apps.market.models import DailyPrice
from apps.supply_chain.models import VerdictOutcome
from apps.supply_chain.services.tribunal import TribunalResult
from apps.supply_chain.services.verdict_store import record_verdict

TODAY = date.today()


def make_company(ticker: str) -> None:
    Company.objects.get_or_create(
        ticker=ticker, defaults={"name": f"{ticker} Corp", "exchange": "NASDAQ"}
    )


def make_prices(ticker: str, close: float, n: int = 16) -> None:
    """Serie de precios determinista con ATR ~0.5 (suficiente para sizing)."""
    company = Company.objects.get(ticker=ticker)
    if DailyPrice.objects.filter(company=company).exists():
        return
    for i in range(n):
        base = close - (n - i) * 0.25
        DailyPrice.objects.create(
            company=company,
            trade_date=TODAY - timedelta(days=n - i),
            open=base,
            high=base + 1.0,
            low=base - 1.0,
            close=base + 0.5,
            volume=100_000,
        )


def make_anchor(ticker: str, fair_value: float) -> None:
    company = Company.objects.get(ticker=ticker)
    ValuationFact.objects.get_or_create(
        company=company,
        period_end=TODAY - timedelta(days=30),
        defaults={
            "currency": "USD",
            "source": "drill",
            "graham_value": Decimal(str(fair_value)),
            "fair_value": Decimal(str(fair_value)),
            "model_used": "graham",
        },
    )


def make_verdict(ticker: str, verdict: str) -> VerdictOutcome:
    """Veredicto BUY-level con outcome VIGENTE (cadencia garantizada)."""
    make_company(ticker)
    outcome = record_verdict(
        TribunalResult(
            ticker=ticker,
            quant="t",
            supply="t",
            geopolitical="t",
            devil="t",
            verdict=verdict,
            rationale="drill",
            model="test",
        ),
        source="drill",
    )
    from apps.supply_chain.services.outcomes import ensure_outcomes

    ensure_outcomes()
    return VerdictOutcome.objects.get(verdict=outcome)
