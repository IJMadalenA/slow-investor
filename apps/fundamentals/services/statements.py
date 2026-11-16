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
from apps.filings.models import Company, Filing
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


# --- Fase N-Deep: normalización histórica total ------------------------------

# factores enteros limpios de split (y sus inversos, splits inversos)
_NDEEP_SPLIT_FACTORS = (2, 3, 4, 5, 7, 10, 20)
_NDEEP_SPLIT_TOL = 0.05
# defectos de unidades del proveedor (miles/millones)
_NDEEP_SCALE_FACTORS = (1_000.0, 1_000_000.0)
_NDEEP_SCALE_TOL = 0.10
_NDEEP_SHARE_FIELDS = ("weighted_ave_diluted_shares_os", "weighted_ave_basic_shares_os")
_NDEEP_EPS_FIELDS = ("diluted_eps", "basic_eps")
_NDEEP_DOLLAR_FIELDS = {
    "income": ("total_revenue", "net_income"),
    "balance": ("total_assets", "total_equity", "cash_and_equivalents"),
    "cash": (
        "net_cash_from_operating_activities",
        "purchase_of_plant_property_and_equipment",
    ),
}


def _ndeep_clean_factor(value: float, bases: tuple[float, ...], tol: float) -> float | None:
    """El factor limpio (base o inverso) al que `value` se apega, o None.

    Devuelve el ratio EXACTO (no la base redondeada): el ajuste conserva la
    señal del proveedor en vez de imponer un entero.
    """
    for base in bases:
        for candidate in (base, 1 / base):
            if abs(value - candidate) / candidate <= tol:
                return value
    return None


def _ndeep_dollar_ratio(data: dict[str, Any], medians: dict[str, float]) -> float | None:
    """Ratio $ del periodo vs la mediana de su propia serie, si delata el
    defecto de unidades (x1000/x1e6 en cualquier dirección). None si los $
    están sanos o no hay serie suficiente."""
    for field, median in medians.items():
        value = data.get(field)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or float(value) == 0:
            continue
        ratio = abs(float(value)) / median
        factor = _ndeep_clean_factor(ratio, _NDEEP_SCALE_FACTORS, _NDEEP_SCALE_TOL)
        if factor is not None:
            return factor
    return None


def normalize_statement_history(ticker: str) -> dict[str, int]:
    """Fase N-Deep: retro-ajuste de TODA la serie histórica de statements.

    Por periodo FY, la escala de shares del filing se contrasta contra la
    referencia de hoy (Oráculo Externo):
    - Split (factor entero limpio 2..20 o inverso): shares x f, EPS / f.
      Los $ absolutos quedan intactos: un split no destruye valor.
    - Escala (miles/millones): si la serie de $ del periodo delata el MISMO
      defecto (ratio limpio), $ y shares se re-expresan juntos y el EPS
      queda (ratio de dos cantidades igual de rotas); si los $ están sanos,
      solo shares/EPS se reparan (defecto mixto, como en Fase N).
    - $ corruptos sin señal de shares: $ se re-expresan solos.

    Auditoría F59 dentro del propio data: _ndeep_factor, _ndeep_reason y
    _pre_ndeep (snapshot de los campos tocados). Idempotente: un periodo
    marcado jamás se vuelve a tocar. Nunca lanza.
    """
    stats = {"periods": 0, "split_adjusted": 0, "scale_adjusted": 0, "skipped": 0}
    try:
        symbol = ticker.upper().strip()
        company = Company.objects.filter(ticker=symbol).first()
        if company is None:
            return stats
        rows = list(
            Statement.objects.filter(company=company, fiscal_period="FY").order_by("period_end")
        )
        if not rows:
            return stats
        by_period: dict[Any, dict[str, Statement]] = {}
        for row in rows:
            by_period.setdefault(row.period_end, {})[row.statement_type] = row
        # medianas de $ por campo sobre la serie propia (>= 3 periodos)
        medians: dict[str, float] = {}
        for stype, fields in _NDEEP_DOLLAR_FIELDS.items():
            for field in fields:
                values = [
                    abs(float((types[stype].data or {})[field]))
                    for period, types in by_period.items()
                    if stype in types
                    and isinstance((types[stype].data or {}).get(field), (int, float))
                    and not isinstance((types[stype].data or {}).get(field), bool)
                    and float((types[stype].data or {})[field]) != 0
                ]
                if len(values) >= 3:
                    medians[field] = statistics.median(values)
        try:
            from apps.market.services.reference_shares import reference_shares

            reference = reference_shares(symbol)
        except Exception:
            reference = None

        adjusted_any = 0
        for _period, types in sorted(by_period.items()):
            stats["periods"] += 1
            income = types.get("income")
            if income is not None and "_ndeep_factor" in (income.data or {}):
                stats["skipped"] += 1
                continue
            factor: float | None = None
            reason = ""
            income_data = dict(income.data or {}) if income is not None else {}
            reported = next(
                (
                    float(income_data[field])
                    for field in _NDEEP_SHARE_FIELDS
                    if isinstance(income_data.get(field), (int, float))
                    and not isinstance(income_data.get(field), bool)
                    and float(income_data[field]) > 0
                ),
                None,
            )
            if reference and reported:
                candidate = reference / reported
                split = _ndeep_clean_factor(candidate, _NDEEP_SPLIT_FACTORS, _NDEEP_SPLIT_TOL)
                if split is not None:
                    factor, reason = split, "split"
                else:
                    scale = _ndeep_clean_factor(candidate, _NDEEP_SCALE_FACTORS, _NDEEP_SCALE_TOL)
                    if scale is not None:
                        factor, reason = scale, "scale"
            if factor is None:
                # sin señal de shares: solo el detector de $ (defecto puro de $)
                merged = dict(income_data)
                if "cash" in types:
                    merged.update(types["cash"].data or {})
                dollar_ratio = _ndeep_dollar_ratio(merged, medians)
                if dollar_ratio is None:
                    continue
                factor, reason = dollar_ratio, "scale"
            stats[("split_adjusted" if reason == "split" else "scale_adjusted")] += 1
            adjusted_any += 1
            # ontología del ajuste para los $ de este periodo:
            # - split: intactos (invariancia al split)
            # - scale vía shares + $ con el MISMO defecto: x factor (statement
            #   entero en unidades rotas; el EPS, ratio de dos cantidades
            #   igual de rotas, queda como está)
            # - scale vía shares + $ sanos (mixto): intactos, solo shares/EPS
            # - $ corruptos detectados sin señal de shares: / factor
            dollar_mode = ""
            if reason == "scale":
                income_ratio = _ndeep_dollar_ratio(income_data, medians)
                if income_ratio is not None or (
                    "cash" in types and _ndeep_dollar_ratio(types["cash"].data or {}, medians)
                ):
                    dollar_mode = "multiply"
                else:
                    dollar_mode = "eps_only"
            for stype, row in types.items():
                data = dict(row.data or {})
                touched: dict[str, Any] = {}
                fields = _NDEEP_DOLLAR_FIELDS.get(stype, ())
                for field in fields:
                    value = data.get(field)
                    if not isinstance(value, (int, float)) or isinstance(value, bool):
                        continue
                    touched[field] = value
                    if dollar_mode == "multiply":
                        data[field] = float(value) * factor
                    elif reason == "split" or dollar_mode == "eps_only":
                        continue  # invariancia al split / $ sanos en el mixto
                    else:
                        data[field] = float(value) / factor
                if stype == "income":
                    for field in _NDEEP_SHARE_FIELDS:
                        value = data.get(field)
                        if not isinstance(value, (int, float)) or isinstance(value, bool):
                            continue
                        touched[field] = value
                        data[field] = float(value) * factor
                    for field in _NDEEP_EPS_FIELDS:
                        value = data.get(field)
                        if not isinstance(value, (int, float)) or isinstance(value, bool):
                            continue
                        touched[field] = value
                        if reason == "split" or dollar_mode == "eps_only":
                            data[field] = float(value) / factor
                        # escala whole-statement: EPS invariante (ratio de
                        # dos cantidades igual de rotas)
                data["_ndeep_factor"] = factor
                data["_ndeep_reason"] = reason
                data["_pre_ndeep"] = touched
                row.data = data
                row.save(update_fields=["data", "updated_at"])
        if adjusted_any:
            from apps.core.models import SystemEvent

            SystemEvent.objects.create(
                company=company,
                kind=SystemEvent.Kind.RESTATEMENT,
                message=(
                    f"{symbol}: N-Deep normalizó historia — "
                    f"{stats['split_adjusted']} split, {stats['scale_adjusted']} escala "
                    f"de {stats['periods']} periodos FY"
                ),
                payload={"stats": stats},
            )
    except Exception:
        logger.exception("ndeep: normalización de historia falló para %s", ticker)
    return stats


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


def _filed_date(company_id: int, period_end: date) -> date | None:
    """Primer 10-K/10-Q posterior al cierre: fecha de disponibilidad point-in-time."""
    return (
        Filing.objects.filter(
            company_id=company_id,
            period_of_report=period_end,
            form_type__in=("10-K", "10-Q"),
            filing_date__gte=period_end,
        )
        .order_by("filing_date")
        .values_list("filing_date", flat=True)
        .first()
    )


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
                "filed_date": _filed_date(company.pk, period_end),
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
