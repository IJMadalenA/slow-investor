"""Ingestión de estados financieros XBRL vía openbb (SEC primario, FMP fallback).

Cascada anti-NULL: si SEC devuelve campos críticos nulos, se reintenta
con FMP y se mapean sus nombres de campo a los canónicos de SEC.
"""

from __future__ import annotations

import contextlib
import logging
import math
import statistics
import time
from collections.abc import Callable
from datetime import date
from typing import Any

from openbb import obb

from apps.core.services.client import RATE_LIMIT_DELAYS, UpstreamError, cascade, fetch_cached
from apps.core.services.json import to_json_safe
from apps.filings.models import Company
from apps.fundamentals.models import Statement

logger = logging.getLogger(__name__)

STATEMENT_TYPES = ("income", "balance", "cash")

# Fase 37.2 (doctrina BUDA): shares declarados por debajo de este suelo son
# unidades corruptas (reportados en miles/millones). Se rechaza la ingesta
# COMPLETA del statement: prohibido auto-escalar o adivinar multiplicadores.
MIN_PLAUSIBLE_SHARES = 100_000


class CorruptStatementError(Exception):
    """Statement con métricas estructuralmente imposibles (shares mal escalados)."""


def _implausible_shares(item: dict[str, Any]) -> float | None:
    """Devuelve el valor corrupto si las shares presentes son implausibles.

    Fase B (B-5): coerción estricta previa — un string numérico ("5000") del
    proveedor ya no burla el guard BUDA; no coercible (bool/"n/a") se ignora
    aquí y el filtro de frontera de downstream decide.
    """
    for field in ("weighted_ave_diluted_shares_os", "weighted_ave_basic_shares_os"):
        value = item.get(field)
        if value is None or isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if 0 < number < MIN_PLAUSIBLE_SHARES:
            return number
    return None


# Fase N: openbb-sec devuelve las weighted_ave_*_shares_os en MILES para
# filings antiguos (era pre-2012) y en unidades para los recientes — un solo
# periodo de 2010 no puede matar la ingesta entera (hallazgo del sweep del
# 03-09: 74 tickers con ingesta muerta, 69% de las corridas).
_SHARE_FIELDS = ("weighted_ave_diluted_shares_os", "weighted_ave_basic_shares_os")
_SHARE_SCALE_FACTORS = (1_000, 1_000_000)
# tolerancia del ratio ref/normalizado: buybacks y emisiones de 15 años
# pueden mover las shares 10x en cualquiera de las direcciones
_SHARE_RATIO_TOLERANCE = (0.1, 10.0)


def _plausible_shares_values(items: list[dict[str, Any]]) -> list[float]:
    values: list[float] = []
    for item in items:
        for field in _SHARE_FIELDS:
            value = item.get(field)
            if value is None or isinstance(value, bool):
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if number >= MIN_PLAUSIBLE_SHARES:
                values.append(number)
    return values


def _normalize_shares_scaling(items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Fase N: deduce la escala de los periodos históricos por contexto.

    Referencia = mediana de shares plausibles del PROPIO ticker en el fetch.
    Un ofensor se normaliza in-place (x1000 o x1e6) si el ratio
    referencia/normalizado cae en la tolerancia; si ningún factor deduce, el
    periodo se amputa (skip). Devuelve (items persistibles, skipped).

    El RAISE (doctrina B: proveedor sistemáticamente corrupto) queda en el
    caller — solo procede si no existe NINGUNA referencia válida.
    """
    reference_values = _plausible_shares_values(items)
    if not reference_values:
        # sin referencia no hay desambiguación: amputa los ofensores y deja
        # pasar el resto (el raise de doctrina B lo decide el caller)
        keep = [it for it in items if _implausible_shares(it) is None]
        return keep, len(items) - len(keep)
    reference = statistics.median(reference_values)
    keep: list[dict[str, Any]] = []
    skipped = 0
    for item in items:
        corrupt = _implausible_shares(item)
        if corrupt is None:
            keep.append(item)
            continue
        fixed: dict[str, Any] | None = None
        for factor in _SHARE_SCALE_FACTORS:
            candidate = dict(item)
            plausible = True
            for field in _SHARE_FIELDS:
                value = item.get(field)
                if value is None or isinstance(value, bool):
                    continue
                try:
                    scaled = float(value) * factor
                except (TypeError, ValueError):
                    continue
                if scaled < MIN_PLAUSIBLE_SHARES:
                    plausible = False
                    break
                ratio = reference / scaled
                if not _SHARE_RATIO_TOLERANCE[0] <= ratio <= _SHARE_RATIO_TOLERANCE[1]:
                    plausible = False
                    break
            if plausible:
                for field in _SHARE_FIELDS:
                    value = item.get(field)
                    if value is None or isinstance(value, bool):
                        continue
                    with contextlib.suppress(TypeError, ValueError):
                        candidate[field] = float(value) * factor
                fixed = candidate
                break
        if fixed is not None:
            keep.append(fixed)
        else:
            skipped += 1
            logger.warning(
                "statements: periodo %s amputado — shares %r sin escala deducible "
                "(referencia %.0f)",
                item.get("period_ending"),
                corrupt,
                reference,
            )
    return keep, skipped


# Fase B (B-2): variables críticas cuya re-expresión por la SEC es un
# restatement material. La doctrina es CONGELACIÓN: la historia contable no se
# reescribe (el sistema operó con la verdad pública disponible en la ingesta
# original y el fair_value histórico conserva su justificación empírica), pero
# la diferencia se audita en SystemEvent(kind="restatement") con dedup por
# huella del diff.
CRITICAL_DIFF_FIELDS: frozenset[str] = frozenset(
    {
        "total_revenue",
        "net_income",
        "total_assets",
        "total_liabilities",
        "net_cash_from_operating_activities",
        "purchase_of_plant_property_and_equipment",
        "diluted_eps",
        "basic_eps",
        "weighted_ave_diluted_shares_os",
        "weighted_ave_basic_shares_os",
        "cash_and_equivalents",
        "total_debt",
    }
)


def _critical_diffs(old: dict[str, Any], new: dict[str, Any]) -> dict[str, list[Any]]:
    """Campos críticos presentes en ambos payloads cuyos valores difieren."""
    diffs: dict[str, list[Any]] = {}
    for field in sorted(CRITICAL_DIFF_FIELDS):
        a, b = old.get(field), new.get(field)
        if a is None or b is None:
            continue
        try:
            differs = float(a) != float(b)
        except (TypeError, ValueError):
            differs = a != b
        if differs:
            diffs[field] = [a, b]
    return diffs


def _record_restatement(
    ticker: str,
    company: Company,
    statement_type: str,
    period_end: date,
    diffs: dict[str, list[Any]],
) -> None:
    """Audita el restatement (dedup por huella del diff; jamás reescribe datos)."""
    import hashlib
    import json as _json

    from apps.core.models import SystemEvent

    canonical = _json.dumps(diffs, sort_keys=True, default=str)
    fingerprint = hashlib.sha1(canonical.encode()).hexdigest()[:12]
    SystemEvent.objects.get_or_create(
        kind=SystemEvent.Kind.RESTATEMENT,
        company=company,
        dedup_key=f"RESTATEMENT:{ticker}:{period_end}:{statement_type}:{fingerprint}",
        defaults={
            "message": (
                f"{ticker}: restatement detectado en {statement_type} {period_end} — "
                + ", ".join(f"{f}: {a} → {b}" for f, (a, b) in diffs.items())
            ),
            "payload": {
                "statement_type": statement_type,
                "period_end": str(period_end),
                "diffs": diffs,
            },
        },
    )


_CRITICAL_FIELDS: dict[str, tuple[str, ...]] = {
    "income": ("total_revenue", "net_income"),
    "balance": ("total_assets", "total_liabilities"),
    "cash": ("net_cash_from_operating_activities",),
}

_FMP_TO_SEC_MAP: dict[str, str] = {
    "revenue": "total_revenue",
    "cost_of_revenue": "total_cost_of_revenue",
    "gross_profit": "total_gross_profit",
    "weighted_average_diluted_shares_outstanding": "weighted_ave_diluted_shares_os",
    "weighted_average_basic_shares_outstanding": "weighted_ave_basic_shares_os",
    "purchase_of_property_plant_and_equipment": "purchase_of_plant_property_and_equipment",
}


def _fetch_from_provider(
    symbol: str,
    statement_type: str,
    provider: str,
    *,
    period: str = "annual",
) -> list[dict[str, Any]]:
    funcs = {
        "income": obb.equity.fundamental.income,  # ty: ignore
        "balance": obb.equity.fundamental.balance,  # ty: ignore
        "cash": obb.equity.fundamental.cash,  # ty: ignore
    }
    if provider == "fmp":
        time.sleep(RATE_LIMIT_DELAYS["fmp"])
    kwargs: dict[str, Any] = {"symbol": symbol, "provider": provider}
    if period == "quarter":
        kwargs["period"] = "quarterly"
    result = funcs[statement_type](**kwargs)
    if result is None:
        return []
    return [to_json_safe(dict(item)) for item in result.results]


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    return isinstance(value, float) and not math.isfinite(value)


def _is_incomplete(items: list[dict[str, Any]], statement_type: str) -> bool:
    if not items:
        return True
    return any(_is_missing(items[0].get(field)) for field in _CRITICAL_FIELDS[statement_type])


def _map_fmp(item: dict[str, Any]) -> dict[str, Any]:
    mapped = dict(item)
    if "bottom_line_net_income" in mapped:
        mapped["net_income"] = mapped.pop("bottom_line_net_income")
    elif "consolidated_net_income" in mapped:
        mapped["net_income"] = mapped.pop("consolidated_net_income")
    for fmp_key, sec_key in _FMP_TO_SEC_MAP.items():
        if fmp_key in mapped:
            mapped[sec_key] = mapped.pop(fmp_key)
    return mapped


def _obb_fetch(symbol: str, statement_type: str, *, period: str = "annual") -> list[dict[str, Any]]:
    items = _fetch_from_provider(symbol, statement_type, "sec", period=period)
    if period == "annual" and _is_incomplete(items, statement_type):
        logger.warning("SEC data incomplete for %s (%s), trying FMP", symbol, statement_type)
        # ponytail: solo SEC y FMP exponen income/balance/cash en openbb 4.7
        # (tiingo/alpha_vantage tienen únicamente precios). Si se necesita un
        # tercer eslabón de fundamentals, intrinio es el único proveedor real.
        providers: list[tuple[str, Callable[[], list[dict[str, Any]]]]] = [
            (
                "fmp",
                lambda: [_map_fmp(i) for i in _fetch_from_provider(symbol, statement_type, "fmp")],
            )
        ]
        try:
            alt_items = cascade(providers, log_label=f"statements {symbol} {statement_type}")
        except UpstreamError:
            logger.error("FMP unavailable for %s (%s), keeping SEC data", symbol, statement_type)
            alt_items = []
        if not _is_incomplete(alt_items, statement_type):
            return alt_items
        if alt_items:
            logger.error(
                "FMP data also incomplete for %s (%s), keeping SEC data",
                symbol,
                statement_type,
            )
    return items


def fetch_statements(
    ticker: str,
    statement_type: str,
    *,
    ttl: int = 3600,
    fetcher: Callable[[], Any] | None = None,
    period: str = "annual",
) -> list[dict[str, Any]]:
    symbol = ticker.upper()
    cache_key = f"openbb:sec:{statement_type}:{period}:{symbol}"
    raw = fetch_cached(
        cache_key, fetcher or (lambda: _obb_fetch(symbol, statement_type, period=period)), ttl=ttl
    )
    return [to_json_safe(dict(item)) for item in raw] if raw else []


def parse_period_end(item: dict[str, Any]) -> date | None:
    value = item.get("period_ending")
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def ingest_statements(
    ticker: str,
    statement_type: str,
    *,
    fetcher: Callable[[], Any] | None = None,
    period: str = "annual",
) -> tuple[int, int]:
    """Upsert de statements por unique constraint. Devuelve (created, existing)."""
    symbol = ticker.upper().strip()
    company, _ = Company.objects.get_or_create(ticker=symbol)
    items = fetch_statements(symbol, statement_type, fetcher=fetcher, period=period)
    # Fase N: normaliza filamentos históricos en miles/millones; amputa el
    # periodo si nada deduce. Raise solo si el proveedor es basura completa
    # (cero plausibles en todo el fetch — doctrina B intacta).
    offenders = [it for it in items if _implausible_shares(it) is not None]
    # doctrina B: raise solo si TODOS los items del fetch son ofensores
    # (proveedor sistemáticamente corrupto, sin desambiguación posible).
    if offenders and len(offenders) == len(items):
        raise CorruptStatementError(
            f"{symbol} {statement_type}: proveedor corrupto sistemático — "
            "todas las filas con shares implausibles; ingesta abortada"
        )
    items, skipped = _normalize_shares_scaling(items)
    if skipped:
        logger.warning(
            "%s %s: %d periodo(s) amputado(s) por shares sin escala deducible",
            symbol,
            statement_type,
            skipped,
        )
    created = 0
    existing = 0
    for item in items:
        period_end = parse_period_end(item)
        if period_end is None:
            continue
        statement, was_created = Statement.objects.get_or_create(
            company=company,
            period_end=period_end,
            statement_type=statement_type,
            defaults={
                "fiscal_year": item.get("fiscal_year"),
                "fiscal_period": str(item.get("fiscal_period") or ""),
                "currency": str(item.get("reported_currency") or ""),
                "data": item,
            },
        )
        if was_created:
            created += 1
        elif (
            _implausible_shares(statement.data or {}) is not None
            and _implausible_shares(item) is None
        ):
            # Excepción a la congelación B-2: la fila heredada es basura de
            # escalado (pre-guard) y el item nuevo está sano → se repara.
            # La congelación protege historia legítima, no basura de proveedor.
            logger.warning(
                "%s %s %s: fila heredada corrupta reparada con ingesta plausible",
                symbol,
                statement_type,
                period_end,
            )
            statement.data = item
            statement.save(update_fields=["data", "updated_at"])
            created += 1
        else:
            # Doctrina B-2 (congelación): el payload nuevo jamás reescribe la
            # fila; si difiere en variables críticas, se audita como restatement.
            diffs = _critical_diffs(statement.data or {}, item)
            if diffs:
                _record_restatement(symbol, company, statement_type, period_end, diffs)
            existing += 1
    return created, existing


def common_periods(statements: Any) -> list[Any]:
    """Periodos con income+balance+cash completos, orden ascendente."""
    periods = set(statements.values_list("period_end", flat=True))
    return sorted(
        p
        for p in periods
        if statements.filter(period_end=p, statement_type="income").exists()
        and statements.filter(period_end=p, statement_type="balance").exists()
        and statements.filter(period_end=p, statement_type="cash").exists()
    )


def latest_statement_data(company_id: Any, statement_type: str) -> dict[str, Any] | None:
    """Data del último statement FY de un tipo, sin exigir periodo común.

    Versión per-type (values_list ligero) usada por valuation y fair_value;
    distinta de latest_annual_statements, que exige periodo común.
    """
    row = (
        Statement.objects.filter(
            company_id=company_id, statement_type=statement_type, fiscal_period="FY"
        )
        .order_by("-period_end")
        .values_list("data", flat=True)
        .first()
    )
    return row


def latest_annual_statements(
    company_id: Any,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    """Data dicts del último periodo anual común (income, balance, cash).

    (None, None, None) si no hay ningún periodo con los 3 statements.
    """
    statements = Statement.objects.filter(company_id=company_id, fiscal_period="FY")
    common = common_periods(statements)
    if not common:
        return None, None, None
    period_end = common[-1]
    income = statements.get(period_end=period_end, statement_type="income")
    balance = statements.get(period_end=period_end, statement_type="balance")
    cash = statements.get(period_end=period_end, statement_type="cash")
    return income.data, balance.data, cash.data
