"""El Ancla de la Realidad (Fase 41): valor relativo sectorial y precio objetivo.

Agrupación por prefijo SIC-2 (presente en toda entidad SEC; el GICS de FMP solo
cubre empresas enriquecidas). Los financieros quedan fuera del ancla: FCF,
EV/EBITDA y deuda neta no significan nada en bancos — misma dogmática que Altman.

Precio objetivo = mediana de hasta 3 anclas independientes (FCF yield, P/E y
EV/EBITDA del sector aplicados a los fundamentales del ticker). La mediana es
robusta ante un ancla rota; con una sola ancla se emite pero se avisa.

# ponytail: escaneo de hasta 400 empresas x 4 queries con cache 24h; si algún
día pesa, materializar métricas en tabla y refrescar por cron.
"""

from __future__ import annotations

import statistics
from typing import Any

from django.core.cache import cache

from apps.filings.models import Company
from apps.filings.services.dei_shares import dei_shares_outstanding
from apps.fundamentals.services.intrinsic import (
    ANCHOR_MAX_AGE_DAYS,
    intrinsic_anchor,
    obsolete_anchor,
)
from apps.fundamentals.services.ratios import _div
from apps.fundamentals.services.scoring import is_financial_sic
from apps.fundamentals.services.statements import latest_statement_data
from apps.market.models import DailyPrice

SCAN_LIMIT = 400
MIN_SAMPLES = 8
CACHE_TTL = 86_400


def sector_key(company: Any) -> str:
    """Grupo sectorial: primeros 2 dígitos del SIC, 'unknown' si está vacío."""
    sic = (company.sic or "").strip()
    return sic[:2] if len(sic) >= 2 else "unknown"


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def quick_metrics(company: Any) -> dict[str, float | None]:
    """P/E, EV/EBITDA y FCF yield sin red (sin fallback DEI) para medianas."""
    income = latest_statement_data(company.id, "income") or {}
    balance = latest_statement_data(company.id, "balance") or {}
    cash = latest_statement_data(company.id, "cash") or {}
    price_row = (
        DailyPrice.objects.filter(company=company)
        .order_by("-trade_date")
        .values_list("close", flat=True)
        .first()
    )
    price = float(price_row) if price_row else None
    shares = _num(income.get("weighted_ave_diluted_shares_os")) or _num(
        income.get("weighted_ave_basic_shares_os")
    )
    mcap = price * shares if price and shares and shares > 0 else None
    eps = _num(income.get("diluted_eps")) or _num(income.get("basic_eps"))
    op_income = _num(income.get("total_operating_income"))
    d_a = _num(cash.get("depreciation_and_amortization"))
    ebitda = op_income + abs(d_a) if op_income is not None and d_a is not None else op_income
    liabilities = _num(balance.get("total_liabilities"))
    cash_eq = _num(balance.get("cash_and_equivalents"))
    ev = (
        mcap + liabilities - cash_eq
        if mcap is not None and liabilities is not None and cash_eq is not None
        else None
    )
    ocf = _num(cash.get("net_cash_from_operating_activities"))
    capex = _num(cash.get("purchase_of_plant_property_and_equipment"))
    fcf = ocf - abs(capex) if ocf is not None and capex is not None else None
    return {
        "pe": _div(price, eps) if price and eps and eps > 0 else None,
        "ev_to_ebitda": _div(ev, ebitda) if ev is not None and ebitda and ebitda > 0 else None,
        "fcf_yield": _div(fcf, mcap) if fcf is not None and mcap else None,
    }


def _median_or_none(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def sector_medians(sic_key: str, *, exclude_ticker: str | None = None) -> dict[str, float | None]:
    """Medianas P/E / EV/EBITDA / FCF yield del grupo SIC-2, cacheadas 24h.

    El ticker evaluado se excluye del grupo: su propia anomalía no debe
    distorsionar el benchmark contra el que se mide.
    """
    excluded = (exclude_ticker or "").upper()
    cache_key = f"fair_value:medians:{sic_key}:{excluded}"
    hit = cache.get(cache_key)
    if hit is not None:
        return hit
    collected: dict[str, list[float]] = {"pe": [], "ev_to_ebitda": [], "fcf_yield": []}
    # Orden determinista: sin él, Postgres decide qué 400 entran al corte.
    companies = Company.objects.filter(sic__startswith=sic_key).order_by("ticker")[:SCAN_LIMIT]
    for company in companies:
        if company.ticker == excluded:
            continue
        if not company.sic or is_financial_sic(company.sic):
            continue
        metrics = quick_metrics(company)
        for key, value in metrics.items():
            if value is not None and value > 0:
                collected[key].append(value)
    result = {
        key: _median_or_none(values) if len(values) >= MIN_SAMPLES else None
        for key, values in collected.items()
    }
    cache.set(cache_key, result, CACHE_TTL)
    return result


def _ticker_inputs(company: Any) -> dict[str, Any]:
    """Inputs completos del ticker (aquí sí importa la precisión): anclas.

    Shares: income primero; si el statement IFRS no los declara, portada SEC
    (dei) como en F39 — solo para el ticker evaluado, nunca en las medianas.
    """
    income = latest_statement_data(company.id, "income") or {}
    balance = latest_statement_data(company.id, "balance") or {}
    cash = latest_statement_data(company.id, "cash") or {}
    price_row = (
        DailyPrice.objects.filter(company=company)
        .order_by("-trade_date")
        .values_list("close", flat=True)
        .first()
    )
    shares = _num(income.get("weighted_ave_diluted_shares_os")) or _num(
        income.get("weighted_ave_basic_shares_os")
    )
    if shares is None:
        shares = dei_shares_outstanding(company.cik)
    op_income = _num(income.get("total_operating_income"))
    d_a = _num(cash.get("depreciation_and_amortization"))
    ocf = _num(cash.get("net_cash_from_operating_activities"))
    capex = _num(cash.get("purchase_of_plant_property_and_equipment"))
    liabilities = _num(balance.get("total_liabilities"))
    cash_eq = _num(balance.get("cash_and_equivalents"))
    return {
        "price": float(price_row) if price_row else None,
        "shares": shares,
        "eps": _num(income.get("diluted_eps")) or _num(income.get("basic_eps")),
        "ebitda": (
            op_income + abs(d_a) if op_income is not None and d_a is not None else op_income
        ),
        "net_debt": (
            liabilities - cash_eq if liabilities is not None and cash_eq is not None else None
        ),
        "fcf": ocf - abs(capex) if ocf is not None and capex is not None else None,
        "own": quick_metrics(company),
    }


def fair_value(ticker: str) -> dict[str, Any]:
    """Precio justo determinista y descuento vs mercado para un ticker.

    Jerarquía F59 con asignación Fase Z: el ancla INTRÍNSECA (ValuationFact:
    DCF para el negocio ligero, mixto min entre DCF y
    Graham) gana sobre las medianas sectoriales — el valor deriva del
    negocio, no de la opinión del mercado sobre sus comparables. Sin ancla
    intrínseca se conserva el camino de múltiplos sectoriales. Nunca lanza
    salvo ticker desconocido. Sin datos suficientes los campos son None:
    no hay precio justo inventado.

    Fase C (C-2, doctrina de obsolescencia): una ancla con period_end de más
    de 540 días se trata como AUSENTE (intrinsic_anchor devuelve None) y el
    payload explica el porqué vía warnings — vieja ≠ ausente. El motor
    táctico aborta su ticket, como con cualquier ausencia de ancla.

    Frontera de tipos (C-5): los payloads JSON no hablan Decimal — el ancla
    Decimal(4dp) sale como float y el consumidor táctico re-convierte con
    Decimal(str(x)). Para 4dp el round-trip str(float) es exacto: sin
    pérdida real; esta conversión es de presentación, no de cálculo.
    """
    symbol = ticker.strip().upper()
    company = Company.objects.filter(ticker=symbol).first()
    if company is None:
        raise ValueError(f"empresa no ingerida: {symbol}")
    warnings: list[str] = []
    base = {
        "ticker": symbol,
        "sector_key": sector_key(company),
        "price": None,
        "fair_price": None,
        "upside_pct": None,
        "anchors": {},
        "vs_sector": {},
        "warnings": warnings,
    }
    # Ancla intrínseca (F59): aplica a TODA empresa con fact — incluidas las
    # financieras, para las que Graham es el modelo clásico y las medianas
    # de múltiplos no aplican.
    fact = intrinsic_anchor(company)
    if fact is None:
        # C-2: explicar si la ausencia es obsolescencia, no falta de datos.
        stale = obsolete_anchor(company)
        if stale is not None:
            warnings.append(
                f"ancla intrínseca obsoleta ignorada: period_end={stale.period_end} "
                f"(>{ANCHOR_MAX_AGE_DAYS} días) — arqueología, no verdad"
            )
    if fact is not None and fact.fair_value is not None:
        price_row = (
            DailyPrice.objects.filter(company=company)
            .order_by("-trade_date")
            .values_list("close", flat=True)
            .first()
        )
        price = float(price_row) if price_row else None
        fair = float(fact.fair_value)
        base["price"] = price
        base["fair_price"] = fair
        if price and price > 0:
            base["upside_pct"] = round((fair / price - 1) * 100, 2)
        base["model"] = f"intrinsic_{fact.model_used}"
        base["as_of_period"] = str(fact.period_end)
        return base
    if is_financial_sic(company.sic or ""):
        warnings.append("sector financiero: sin ancla de múltiplos (FCF/EV/EBITDA no aplican)")
        return base
    inputs = _ticker_inputs(company)
    price = inputs["price"]
    base["price"] = price
    if price is None or price <= 0:
        warnings.append("sin precio local")
        return base
    own = inputs["own"]
    medians = sector_medians(base["sector_key"], exclude_ticker=symbol)

    base["vs_sector"] = {
        key: {"value": own.get(key), "sector_median": medians.get(key)}
        for key in ("pe", "ev_to_ebitda", "fcf_yield")
    }

    anchors: dict[str, float] = {}
    shares = inputs["shares"]
    if shares and shares > 0:
        fcf, target = inputs["fcf"], medians.get("fcf_yield")
        if fcf is not None and fcf > 0 and target and target > 0:
            anchors["fcf"] = (fcf / shares) / target
        eps, pe_median = inputs["eps"], medians.get("pe")
        if eps is not None and eps > 0 and pe_median:
            anchors["pe"] = eps * pe_median
        ebitda, ev_multiple = inputs["ebitda"], medians.get("ev_to_ebitda")
        net_debt = inputs["net_debt"]
        if ebitda and ebitda > 0 and ev_multiple and net_debt is not None:
            equity_target = ebitda * ev_multiple - net_debt
            if equity_target > 0:
                anchors["ev_ebitda"] = equity_target / shares
    elif any(medians.get(key) for key in ("pe", "ev_to_ebitda", "fcf_yield")):
        warnings.append("sin shares declarados: imposible repartir el valor por acción")

    base["anchors"] = anchors
    if not anchors:
        warnings.append("sin anclas válidas (faltan fundamentales o mediana sectorial)")
        return base
    if len(anchors) == 1:
        warnings.append("ancla única: precio objetivo de baja confianza")

    fair = statistics.median(anchors.values())
    base["fair_price"] = round(fair, 4)
    base["upside_pct"] = round((fair / price - 1) * 100, 2)
    return base
