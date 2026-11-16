"""Outcome tracking del Tribunal (Fase 40): veredictos sometidos al mercado.

Benchmark alpha: equal-weight del universo local (mediana de retornos de los
tickers con precio en ambas fechas). Cero dependencias externas y coste de
oportunidad real de nuestros propios escaneos.

Ciclo de vida por veredicto parseable (UNPARSEABLE no genera fila):
    sin fila → PENDING → MATURED | UNMEASURABLE
Idempotente por unique(verdict): re-corridas nunca duplican ni re-miden.
"""

from __future__ import annotations

import logging
import statistics
from datetime import date, timedelta
from typing import Any

from django.db.models import QuerySet
from django.utils import timezone

from apps.market.models import DailyPrice
from apps.market.services.sessions import signal_session
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.supply_chain.services.alpha import sessions_after
from apps.supply_chain.services.tribunal import BUY_LEVELS, SELL_LEVELS

logger = logging.getLogger(__name__)

DEFAULT_HORIZON_MONTHS = 6
WINDOW_DAYS = 45
# La base debe ser contemporánea a la señal: un precio de hace 80 días no es
# el precio que el comité conocía. 7 días cubren fines de semana/festivos.
BASE_TOLERANCE_DAYS = 7
# ponytail: piso bajo para permitir entornos pequeños; en producción el universo
# aporta cientos de tickers por ventana y la mediana es estable de sobra.
MIN_BENCHMARK_TICKERS = 2
# Tolerancia de frescura de precio para el benchmark (días naturales).
BENCHMARK_FRESH_DAYS = 7


def add_months(d: Any, months: int) -> Any:
    """Fecha + N meses, acotando al fin de mes si el día no existe (31/2 → 28/29)."""
    total = d.month - 1 + months
    year, month = d.year + total // 12, total % 12 + 1
    next_first = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    day = min(d.day, (next_first - timedelta(days=1)).day)
    return d.replace(year=year, month=month, day=day)


def _nearest_close(
    company_id: int, target: Any, *, back: int, forward: int
) -> tuple[Any, float] | None:
    """Precio total-return más cercano dentro de [target-back, target+forward]."""
    lo, hi = target - timedelta(days=back), target + timedelta(days=forward)
    best: tuple[Any, float] | None = None
    rows = (
        DailyPrice.objects.filter(company_id=company_id, trade_date__range=(lo, hi))
        .order_by("trade_date")
        .values("trade_date", "adj_close", "close")
    )
    for row in rows:
        price = row["adj_close"] if row["adj_close"] is not None else row["close"]
        if price is None or price <= 0:
            continue
        if best is None or abs((row["trade_date"] - target).days) < abs((best[0] - target).days):
            best = (row["trade_date"], float(price))
    return best


def benchmark_return(start: Any, end: Any) -> float | None:
    """Retorno equal-weight (mediana) del universo local entre dos fechas.

    Por ticker: precio más cercano a cada fecha dentro de ±WINDOW_DAYS.
    Mediana sobre tickers con precio utilizable en ambos extremos.
    """
    returns: list[float] = []
    starts: dict[int, tuple[Any, float]] = {}
    lo = start - timedelta(days=WINDOW_DAYS)
    hi = start + timedelta(days=WINDOW_DAYS)
    qs = (
        DailyPrice.objects.filter(trade_date__range=(lo, hi))
        .values("company_id", "trade_date", "adj_close", "close")
        .order_by("company_id", "trade_date")
    )
    for row in qs:
        # El MÁS CERCANO a start (bug hallado por auditoría: la sobrescritura
        # dejaba el ÚLTIMO precio de la ventana — en horizontes cortos el
        # benchmark quedaba invertido y el alpha, corrupto).
        price = row["adj_close"] if row["adj_close"] is not None else row["close"]
        if price is None or price <= 0:
            continue
        cur = starts.get(row["company_id"])
        if cur is None or abs((row["trade_date"] - start).days) < abs((cur[0] - start).days):
            starts[row["company_id"]] = (row["trade_date"], float(price))
    lo2, hi2 = end - timedelta(days=WINDOW_DAYS), end + timedelta(days=WINDOW_DAYS)
    ends_by_company: dict[int, list[tuple[Any, float]]] = {}
    qs2 = (
        DailyPrice.objects.filter(trade_date__range=(lo2, hi2))
        .values("company_id", "trade_date", "adj_close", "close")
        .order_by("company_id", "trade_date")
    )
    for row in qs2:
        price = row["adj_close"] if row["adj_close"] is not None else row["close"]
        if price is None or price <= 0:
            continue
        ends_by_company.setdefault(row["company_id"], []).append((row["trade_date"], float(price)))
    for company_id, (base_date, base_price) in starts.items():
        candidates = ends_by_company.get(company_id)
        if not candidates:
            continue
        end_date, end_price = min(candidates, key=lambda p: abs((p[0] - end).days))
        # Frescura (auditoría 2026-10-19): una empresa con precios caducos (solo
        # se ingieren cuando se evalúa) aportaba 0% al benchmark si su último
        # precio servía de base Y final — 1.726/2.750 empresas en prod. Solo
        # cuenta quien tiene precio a ≤ BENCHMARK_FRESH_DAYS de cada extremo.
        if abs((base_date - start).days) > BENCHMARK_FRESH_DAYS:
            continue
        if abs((end_date - end).days) > BENCHMARK_FRESH_DAYS:
            continue
        if end_date <= base_date:
            continue
        ret = (end_price - base_price) / base_price
        if -0.95 < ret < 10:  # sanity anti-basura (delistings, splits mal escalados)
            returns.append(ret)
    if len(returns) < MIN_BENCHMARK_TICKERS:
        return None
    return statistics.median(returns)


def _parseable_verdicts() -> QuerySet[TribunalVerdict]:
    # UNCERTAIN (Fase LLM) comparte el destino del sentinela UNPARSEABLE:
    # indecisión auditable, jamás medida como HIT/MISS — no mancha el hit-rate.
    return (
        TribunalVerdict.objects.exclude(verdict__in=("UNPARSEABLE", "UNCERTAIN"))
        .exclude(source__startswith="experiment:")
        .select_related("company")
    )


def is_hit(verdict_level: str, alpha_pct: float) -> bool:
    """HIT: BUY acertó (alpha>0) o SELL evitó caída relativa (alpha<0)."""
    if verdict_level in BUY_LEVELS:
        return alpha_pct > 0
    if verdict_level in SELL_LEVELS:
        return alpha_pct < 0
    return False


def _measure_pending(outcome: VerdictOutcome, horizon_months: int, today: Any) -> str:
    """Intenta medir un outcome PENDING. Devuelve su nuevo estado."""
    verdict = outcome.verdict
    vdate = signal_session(verdict.created_at)
    base = _nearest_close(verdict.company_id, vdate, back=BASE_TOLERANCE_DAYS, forward=0)
    if base is None:
        # Sin precio base aún: gracia breve por si la ingesta de precios llega tarde;
        # pasado el margen, el veredicto es estructuralmente inmedible.
        if today > vdate + timedelta(days=WINDOW_DAYS):
            outcome.status = VerdictOutcome.Status.UNMEASURABLE
            outcome.save(update_fields=["status", "updated_at"])
            return "unmeasurable"
        return "pending"
    end_target = add_months(vdate, horizon_months)
    if today < end_target:
        # Anti-lookahead: sin esta guarda, _nearest_close usaba el precio de hoy
        # como "final" de un horizonte que aún no había vencido.
        return "pending"
    final = _nearest_close(verdict.company_id, end_target, back=WINDOW_DAYS, forward=WINDOW_DAYS)
    if final is None:
        if today > end_target + timedelta(days=WINDOW_DAYS):
            outcome.status = VerdictOutcome.Status.UNMEASURABLE
            outcome.save(update_fields=["status", "updated_at"])
            return "unmeasurable"
        return "pending"
    base_date, base_price = base
    final_date, final_price = final
    market = benchmark_return(base_date, final_date)
    ticker_ret = (final_price - base_price) / base_price
    outcome.base_date, outcome.base_price = base_date, base_price
    outcome.final_date, outcome.final_price = final_date, final_price
    outcome.ticker_return_pct = ticker_ret * 100
    outcome.market_return_pct = market * 100 if market is not None else None
    outcome.alpha_pct = (ticker_ret - market) * 100 if market is not None else None
    outcome.status = VerdictOutcome.Status.MATURED
    outcome.save()
    return "matured"


FAST_HORIZONS = (15, 30, 60, 63, 90)


def fast_result_valid(entry: Any, vdate: date) -> bool:
    """True si una medición fast fue construida con una base point-in-time.

    Los resultados viejos podían usar un precio futuro o de 80 días atrás como
    base. Se re-miden en vez de confiar en ellos.
    """
    if not isinstance(entry, dict):
        return False
    if entry.get("unmeasurable"):
        return True
    try:
        base_date = date.fromisoformat(str(entry["base_date"]))
        final_date = date.fromisoformat(str(entry["final_date"]))
    except (KeyError, TypeError, ValueError):
        return False
    if base_date > vdate or base_date < vdate - timedelta(days=BASE_TOLERANCE_DAYS):
        return False
    return final_date > base_date


def _benchmark_cached(
    cache: dict[tuple[Any, Any], float | None], start: Any, end: Any
) -> float | None:
    """benchmark_return con memo por (start, end) dentro de una corrida.

    El equal-weight local cuesta dos barridos de DailyPrice por llamada: el
    backfill de 1.2k outcomes x 4 horizontes exige compartir el resultado de
    la misma pareja de fechas (los veredictos del mismo día la comparten).
    """
    key = (start, end)
    if key not in cache:
        cache[key] = benchmark_return(start, end)
    return cache[key]


def _fast_window(
    outcome: VerdictOutcome,
    horizon: int,
    today: Any,
    benchmark_cache: dict[Any, Any],
    base: tuple[Any, float] | None,
) -> dict[str, Any] | None:
    """Medición de UN horizonte fast: dict medible, {"unmeasurable": True} si la
    ventana pasó sin precio utilizable, o None si aún no vence.

    base se resuelve UNA vez por outcome fuera del loop de horizontes (el
    backfill ahorra 3 queries repetidas por outcome). La tolerancia del final
    es proporcional al horizonte: ±45d en uno de 15d medía basura."""
    verdict = outcome.verdict
    vdate = signal_session(verdict.created_at)
    if horizon == 63:
        end_target = sessions_after(vdate, 63)
        if end_target is None:
            return None
    else:
        end_target = vdate + timedelta(days=horizon)
    if today < end_target:
        # Anti-lookahead: la ventana de gracia de _nearest_close dejaba medir
        # horizontes NO vencidos usando el precio de HOY como "final".
        return None
    if base is None:
        if today > vdate + timedelta(days=WINDOW_DAYS):
            return {"unmeasurable": True}
        return None
    tol_days = max(5, horizon // 3)
    final = _nearest_close(verdict.company_id, end_target, back=tol_days, forward=tol_days)
    if final is None:
        if today > end_target + timedelta(days=tol_days):
            return {"unmeasurable": True}
        return None
    base_date, base_price = base
    final_date, final_price = final
    if final_date <= base_date:
        # Un único precio sirviendo de base y final → retorno 0 ficticio.
        return {"unmeasurable": True}
    market = _benchmark_cached(benchmark_cache, base_date, final_date)
    ticker_ret = (final_price - base_price) / base_price
    return {
        "base_date": str(base_date),
        "base_price": base_price,
        "final_date": str(final_date),
        "final_price": final_price,
        "ticker_return_pct": ticker_ret * 100,
        "market_return_pct": (market * 100) if market is not None else None,
        "alpha_pct": ((ticker_ret - market) * 100) if market is not None else None,
    }


def measure_fast_track(
    outcome: VerdictOutcome,
    today: Any,
    *,
    benchmark_cache: dict[Any, Any] | None = None,
) -> str:
    """Rellena fast_results con los horizontes vencidos y aún sin medir.

    Idempotente: las claves ya presentes no se re-miden (el backfill y el
    scoring diario pueden solaparse sin reescribir historia). fast_status:
    MATURED si algún horizonte dio alpha; UNMEASURABLE si todos los horizontes
    intentados resultaron inmedibles; PENDING mientras queden por vencer.
    """
    if benchmark_cache is None:
        benchmark_cache = {}
    results = dict(outcome.fast_results or {})
    changed = False
    verdict = outcome.verdict
    vdate = signal_session(verdict.created_at)
    base = _nearest_close(verdict.company_id, vdate, back=BASE_TOLERANCE_DAYS, forward=0)
    for horizon in FAST_HORIZONS:
        key = str(horizon)
        if key in results:
            if fast_result_valid(results[key], vdate):
                continue
            results.pop(key, None)
            changed = True
        measured = _fast_window(outcome, horizon, today, benchmark_cache, base)
        if measured is None:
            continue
        results[key] = measured
        changed = True
    if not changed:
        return outcome.fast_status or VerdictOutcome.FastStatus.PENDING
    outcome.fast_results = results
    # MATURED con precio final medido — alpha puede ser None si el benchmark
    # no tiene tickers suficientes (universo pequeño): el retorno del TICKER
    # existe aunque el market no sea computable. Guard contra JSON basura
    # (un valor no-dict no debe tumbar la corrida entera).
    if any(isinstance(v, dict) and "final_price" in v for v in results.values()):
        outcome.fast_status = VerdictOutcome.FastStatus.MATURED
    elif all(isinstance(v, dict) and v.get("unmeasurable") for v in results.values()):
        outcome.fast_status = VerdictOutcome.FastStatus.UNMEASURABLE
    else:
        outcome.fast_status = VerdictOutcome.FastStatus.PENDING
    outcome.save(update_fields=["fast_results", "fast_status", "updated_at"])
    return outcome.fast_status


def ensure_outcomes(horizon_months: int = DEFAULT_HORIZON_MONTHS) -> dict[str, Any]:
    """Crea outcomes faltantes y mide los vencidos. Nunca lanza por datos sucios.

    "events" lista SOLO los outcomes madurados en esta corrida (los ya maduros
    de días anteriores no se re-alertan): ticker, verdict, source, alpha, hit.
    """
    existing = set(VerdictOutcome.objects.values_list("verdict_id", flat=True))
    created = 0
    for verdict in _parseable_verdicts().only("id", "company_id", "verdict", "created_at"):
        if verdict.id in existing:
            continue
        VerdictOutcome.objects.create(verdict=verdict)
        created += 1
    measured = unmeasurable = still_pending = 0
    events: list[dict[str, Any]] = []
    today = timezone.now().date()
    fresh = VerdictOutcome.objects.filter(status=VerdictOutcome.Status.PENDING).select_related(
        "verdict", "verdict__company"
    )
    for outcome in fresh:
        result = _measure_pending(outcome, horizon_months, today)
        if result == "matured":
            measured += 1
            events.append(_event_of(outcome))
        elif result == "unmeasurable":
            unmeasurable += 1
        else:
            still_pending += 1
    # Fast-track (auditoría 2026-10-19): horizontes 15/30/60/90d medibles con
    # el precio ya en DB. Retroactivo e idempotente; el cache de benchmark se
    # comparte dentro de la corrida (los veredictos del mismo día comparten
    # pareja de fechas).
    fast_cache: dict[Any, Any] = {}
    fast_matured = fast_unmeasurable = fast_pending = 0
    for outcome in VerdictOutcome.objects.select_related("verdict", "verdict__company"):
        st = measure_fast_track(outcome, today, benchmark_cache=fast_cache)
        if st == VerdictOutcome.FastStatus.MATURED:
            fast_matured += 1
        elif st == VerdictOutcome.FastStatus.UNMEASURABLE:
            fast_unmeasurable += 1
        else:
            fast_pending += 1
    return {
        "created": created,
        "measured": measured,
        "unmeasurable": unmeasurable,
        "pending": still_pending,
        "events": events,
        "fast": {
            "matured": fast_matured,
            "unmeasurable": fast_unmeasurable,
            "pending": fast_pending,
        },
    }


def ensure_outcome_for_verdict(verdict: TribunalVerdict) -> VerdictOutcome:
    """Crea (idempotente) el outcome de un veredicto: nace VIGENTE.

    U-3: cierra el gap de cadencia — EVALUAR → Blueprint el mismo día sin
    esperar al scoring de las 10:00. La medición posterior (WF03) es el ciclo
    normal del outcome.
    """
    if (verdict.source or "").startswith("experiment:"):
        raise ValueError("un veredicto de experimento no genera outcome operativo")
    outcome, _created = VerdictOutcome.objects.get_or_create(verdict=verdict)
    return outcome


def _event_of(outcome: VerdictOutcome) -> dict[str, Any]:
    """Evento de maduración para alertas: solo datos ya persistidos."""
    alpha = float(outcome.alpha_pct) if outcome.alpha_pct is not None else None
    verdict_row = outcome.verdict
    return {
        "ticker": verdict_row.company.ticker,
        "verdict": verdict_row.verdict,
        "source": verdict_row.source,
        "alpha_pct": alpha,
        "hit": is_hit(verdict_row.verdict, alpha) if alpha is not None else None,
    }


def miss_alert_text(events: list[dict[str, Any]]) -> str:
    """Mensaje batch diario (F43): hits en el encabezado, misses detallados."""
    hits = [e for e in events if e["hit"]]
    misses = [e for e in events if e["hit"] is False]
    unknown = len(events) - len(hits) - len(misses)
    header = (
        f"⚖️ TRIBUNAL — outcome tracking diario\n"
        f"Vencidos hoy: {len(events)} ({len(hits)} hits · {len(misses)} misses)"
    )
    lines = [header]
    for e in misses[:10]:
        alpha = f"{e['alpha_pct']:+.1f}%" if e["alpha_pct"] is not None else "s/alpha"
        lines.append(f"❌ {e['ticker']} {e['verdict']} alpha {alpha} ({e['source']})")
    for e in hits[: 10 - min(len(misses), 10)]:
        alpha = f"{e['alpha_pct']:+.1f}%" if e["alpha_pct"] is not None else "s/alpha"
        lines.append(f"✅ {e['ticker']} {e['verdict']} alpha {alpha} ({e['source']})")
    hidden = len(misses) + len(hits) - sum(1 for line in lines[1:] if line.startswith(("❌", "✅")))
    if hidden > 0:
        lines.append(f"...y {hidden} más")
    if unknown:
        lines.append(f"⚠️ {unknown} sin alpha computable (mercado indisponible)")
    return "\n".join(lines)


def run_daily_scoring(horizon_months: int = DEFAULT_HORIZON_MONTHS) -> dict[str, Any]:
    """Aprendizaje autónomo (F43 + F57): medir vencidos y juzgar las tesis.

    Dos capas en la misma cadencia diaria: la medición de precios (alpha vs
    mercado) y el backtest causal de premisas (Fase 57). Ambas alertan por
    Telegram en un mensaje combinado; sin novedades no hay mensaje.
    """
    from apps.core.services import alerts

    stats = ensure_outcomes(horizon_months)
    events: list[dict[str, Any]] = stats.get("events") or []
    from apps.supply_chain.services.causal import causal_text, run_causal_backtest

    causal = run_causal_backtest()
    # Autopsia diaria (auditoría 2026-10-19): re-clasifica cierres cuyas
    # ventanas contrafactuales maduraron (SIN_DATOS → clase real). Best-effort.
    autopsy: dict[str, Any] = {}
    try:
        from apps.tactics.services.autopsy import run_autopsies

        autopsy = run_autopsies()
    except Exception:
        logger.exception("autopsia diaria falló (corrida preservada)")
    message = miss_alert_text(events) if events else ""
    causal_block = causal_text(causal)
    if causal_block:
        message = f"{message}\n{causal_block}" if message else causal_block
    alerted = bool(message) and alerts.send_telegram_alert(message)
    return {
        "stats": stats,
        "events": events,
        "causal": causal,
        "autopsy": autopsy,
        "message": message,
        "alerted": alerted,
    }


def build_scorecard() -> dict[str, Any]:
    """Hit-rate y alpha mediano por source, nivel y modelo (solo MATURED con alpha)."""
    rows = list(
        VerdictOutcome.objects.filter(status=VerdictOutcome.Status.MATURED, alpha_pct__isnull=False)
        .exclude(verdict__source__startswith="experiment:")
        .select_related("verdict")
    )

    def bucket(subset: list[VerdictOutcome]) -> dict[str, Any]:
        if not subset:
            return {"n": 0, "hits": 0, "hit_rate_pct": None, "median_alpha_pct": None}
        hits = sum(1 for o in subset if is_hit(o.verdict.verdict, float(o.alpha_pct)))
        alphas = [float(o.alpha_pct) for o in subset]
        return {
            "n": len(subset),
            "hits": hits,
            "hit_rate_pct": round(hits / len(subset) * 100, 1),
            "median_alpha_pct": round(statistics.median(alphas), 2),
        }

    def group(field: str) -> dict[str, dict[str, Any]]:
        values: dict[str, list[VerdictOutcome]] = {}
        for o in rows:
            key = str(getattr(o.verdict, field)) or "(sin modelo)"
            values.setdefault(key, []).append(o)
        return {key: bucket(subset) for key, subset in sorted(values.items())}

    scorecard = bucket(rows)
    scorecard.update(
        {
            "by_source": group("source"),
            "by_verdict_level": group("verdict"),
            "by_model": group("model"),
        }
    )
    scorecard["fast"] = _fast_scorecard()
    return scorecard


def _fast_scorecard() -> dict[str, Any]:
    """Bucket fast-track (auditoría 2026-10-19): hit-rate sobre los horizontes
    cortos ya medidos en fast_results. El 6m canónico sigue mandando en el
    bucket principal; esto da feedback en semanas, no en meses."""
    rows = [
        (o, _fast_alpha(o))
        for o in VerdictOutcome.objects.filter(fast_status=VerdictOutcome.FastStatus.MATURED)
        .exclude(verdict__source__startswith="experiment:")
        .select_related("verdict")
    ]
    rows = [(o, a) for o, a in rows if a is not None]

    def bucket(subset: list[tuple[VerdictOutcome, float]]) -> dict[str, Any]:
        if not subset:
            return {"n": 0, "hits": 0, "hit_rate_pct": None, "median_alpha_pct": None}
        hits = sum(1 for o, a in subset if is_hit(o.verdict.verdict, a))
        alphas = [a for _, a in subset]
        return {
            "n": len(subset),
            "hits": hits,
            "hit_rate_pct": round(hits / len(subset) * 100, 1),
            "median_alpha_pct": round(statistics.median(alphas), 2),
        }

    def group(field: str) -> dict[str, dict[str, Any]]:
        values: dict[str, list[tuple[VerdictOutcome, float]]] = {}
        for o, a in rows:
            key = str(getattr(o.verdict, field)) or "(sin modelo)"
            values.setdefault(key, []).append((o, a))
        return {key: bucket(subset) for key, subset in sorted(values.items())}

    out = bucket(rows)
    out.update({"by_verdict_level": group("verdict"), "by_source": group("source")})
    return out


def _fast_alpha(outcome: VerdictOutcome) -> float | None:
    """Alpha del horizonte fast más corto medido (15 antes que 30, etc.).

    Tolerante a JSON basura: una clave no-dict se salta, no tumba."""
    results = outcome.fast_results or {}
    for horizon in sorted((k for k in results if str(k).isdigit()), key=lambda k: int(k)):
        entry = results[horizon]
        if not isinstance(entry, dict):
            continue
        alpha = entry.get("alpha_pct")
        if alpha is not None:
            return float(alpha)
    return None
