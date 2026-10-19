"""Cliente + orquestación del shadow mode de Kronos (auditoría 2026-10-19).

El web lee market_dailyprice y empuja el payload al servicio kronos_engine
(stateless, sin credenciales de DB). El batch es idempotente por día: si el
portátil se apaga por la noche, la corrida del día siguiente completa.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

import httpx
from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.market.models import DailyPrice, KronosForecast

logger = logging.getLogger(__name__)


class KronosEngineError(RuntimeError):
    """El motor de inferencia no respondió o respondió mal."""


def kronos_predict(
    ticker: str,
    bars: list[dict[str, Any]],
    *,
    lookback: int,
    pred_len: int,
    temperature: float,
    top_p: float,
    sample_count: int,
) -> list[list[float]]:
    """POST /predict al engine. Devuelve las trayectorias de close (paths)."""
    url = f"{settings.KRONOS_ENGINE_URL}/predict"
    try:
        resp = httpx.post(
            url,
            json={
                "ticker": ticker,
                "bars": bars,
                "lookback": lookback,
                "pred_len": pred_len,
                "temperature": temperature,
                "top_p": top_p,
                "sample_count": sample_count,
            },
            timeout=180,
        )
        resp.raise_for_status()
        body = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise KronosEngineError(f"kronos_engine falló para {ticker}: {exc}") from exc
    paths = body.get("paths")
    if not isinstance(paths, list) or not paths:
        raise KronosEngineError(f"kronos_engine sin paths para {ticker}")
    clean = [[float(c) for c in path] for path in paths]
    if any(len(path) < pred_len for path in clean):
        raise KronosEngineError(f"kronos_engine devolvió path corto para {ticker}")
    return clean


MIN_KRONOS_BARS = 60  # 3 meses de velas diarias: mínimo para contexto útil


def _bars_for(company_id: int, lookback: int) -> list[dict[str, Any]] | None:
    """Velas OHLC completas para el payload. Filtra NULLs de OHLC (el contrato
    del engine exige floats) y exige mínimo de historia."""
    rows = list(
        DailyPrice.objects.filter(
            company_id=company_id,
            close__isnull=False,
            open__isnull=False,
            high__isnull=False,
            low__isnull=False,
        )
        .exclude(close=0)
        .order_by("trade_date")
    )
    if len(rows) < MIN_KRONOS_BARS:
        return None  # historia insuficiente: el modelo pide contexto
    rows = rows[-lookback:] if len(rows) > lookback else rows
    return [
        {
            "timestamps": str(r.trade_date),
            "open": r.open,
            "high": r.high,
            "low": r.low,
            "close": r.close,
            "volume": r.volume or 0,
        }
        for r in rows
    ]


def _p_up(paths: list[list[float]], last_close: float, horizon: int) -> float | None:
    complete = [path for path in paths if len(path) >= horizon]
    if not complete:
        return None
    ups = sum(1 for path in complete if path[horizon - 1] > last_close)
    return ups / len(complete)


def build_shadow_universe() -> list[str]:
    """Watchlist U posiciones ACTIVE U blueprints RESTING, dedup, con cap."""
    from apps.core.services.universe import active_universe
    from apps.portfolio.models import Position
    from apps.tactics.models import TradeBlueprint

    tickers: set[str] = set(active_universe().get("tickers", []))
    tickers |= set(
        Position.objects.filter(status=Position.Status.ACTIVE).values_list(
            "company__ticker", flat=True
        )
    )
    tickers |= set(
        TradeBlueprint.objects.filter(status=TradeBlueprint.Status.RESTING).values_list(
            "outcome__verdict__company__ticker", flat=True
        )
    )
    tickers.discard("")
    return sorted(tickers)[: settings.KRONOS_SHADOW_CAP]


def run_shadow_batch(*, today: Any = None) -> dict[str, Any]:
    """Batch nocturno: forecast por ticker del universo shadow. Idempotente
    por (company, fecha local, model): una segunda corrida el mismo día NO
    duplica filas ni re-paga GPU."""
    from apps.filings.models import Company

    today = today or timezone.localtime().date()
    if settings.KRONOS_PRED_LEN < 20:
        raise KronosEngineError("KRONOS_PRED_LEN debe ser >= 20 (horizontes 5/10/20)")
    universe = build_shadow_universe()
    companies = {c.ticker: c for c in Company.objects.filter(ticker__in=universe)}
    done = failed = skipped = 0
    errors: list[str] = []
    for ticker in universe:
        company = companies.get(ticker)
        if company is None:
            skipped += 1
            continue
        already = KronosForecast.objects.filter(
            company=company,
            forecast_date=today,
            model=settings.KRONOS_MODEL,
        ).exists()
        if already:
            skipped += 1
            continue
        bars = _bars_for(company.id, settings.KRONOS_LOOKBACK)
        if bars is None:
            skipped += 1
            continue
        base_date = bars[-1]["timestamps"]
        last_close = float(bars[-1]["close"])
        # Frescura (auditoría): un forecast anclado en un close de hace días
        # corrompe p_up/accuracy — mejor saltar y que el operador lo vea.
        age_days = (today - date.fromisoformat(base_date)).days
        if age_days > settings.KRONOS_MAX_PRICE_AGE_DAYS:
            skipped += 1
            continue
        try:
            paths = kronos_predict(
                ticker,
                bars,
                lookback=settings.KRONOS_LOOKBACK,
                pred_len=settings.KRONOS_PRED_LEN,
                temperature=settings.KRONOS_TEMPERATURE,
                top_p=settings.KRONOS_TOP_P,
                sample_count=settings.KRONOS_SAMPLE_COUNT,
            )
        except KronosEngineError as exc:
            failed += 1
            errors.append(str(exc)[:160])
            continue
        expected_20 = (
            sum(p[min(settings.KRONOS_PRED_LEN, 20) - 1] for p in paths) / len(paths)
            if paths
            else None
        )
        KronosForecast.objects.get_or_create(
            company=company,
            forecast_date=today,
            model=settings.KRONOS_MODEL,
            defaults={
                "pred_len": settings.KRONOS_PRED_LEN,
                "lookback": settings.KRONOS_LOOKBACK,
                "generated_for": "shadow",
                "paths": paths,
                "base_date": date.fromisoformat(base_date),
                "base_close": last_close,
                "p_up_5d": _p_up(paths, last_close, 5),
                "p_up_10d": _p_up(paths, last_close, 10),
                "p_up_20d": _p_up(paths, last_close, 20),
                "expected_close_20d": expected_20,
            },
        )
        done += 1
    return {"done": done, "failed": failed, "skipped": skipped, "errors": errors[:5]}


def evaluate_forecasts() -> dict[str, Any]:
    """Auto-evaluación en SESIONES (auditoría): el h-ésimo close posterior a
    la fecha base, no h días naturales. Usa la base REAL persistida con el
    forecast (created_at-1 fallaba en lunes/festivos). Idempotente."""
    evaluated = 0
    pending = (
        KronosForecast.objects.filter(
            base_close__isnull=False,
            base_date__isnull=False,
        )
        .filter(
            models.Q(realized_5d__isnull=True)
            | models.Q(realized_10d__isnull=True)
            | models.Q(realized_20d__isnull=True)
        )
        .select_related("company")
    )
    for fc in pending.iterator(chunk_size=100):
        base_close = float(fc.base_close)
        future = list(
            DailyPrice.objects.filter(
                company=fc.company,
                trade_date__gt=fc.base_date,
                close__isnull=False,
            )
            .exclude(close=0)
            .order_by("trade_date")
            .values_list("close", flat=True)[:20]
        )
        changed = False
        for h, field in ((5, "realized_5d"), (10, "realized_10d"), (20, "realized_20d")):
            if getattr(fc, field) is not None or len(future) < h:
                continue
            setattr(fc, field, (float(future[h - 1]) - base_close) / base_close * 100)
            changed = True
        if changed:
            fc.evaluated_at = timezone.now()
            fc.save(
                update_fields=[
                    "realized_5d",
                    "realized_10d",
                    "realized_20d",
                    "evaluated_at",
                    "updated_at",
                ]
            )
            evaluated += 1
    return {"evaluated": evaluated}


def kronos_accuracy_report() -> dict[str, Any]:
    """Precisión direccional del shadow: p_up>0.5 acertó el signo del retorno?"""
    qs = KronosForecast.objects.filter(evaluated_at__isnull=False)
    by_h: dict[str, dict[str, float | int | None]] = {}
    for h, p_field, r_field in (
        ("5", "p_up_5d", "realized_5d"),
        ("10", "p_up_10d", "realized_10d"),
        ("20", "p_up_20d", "realized_20d"),
    ):
        total = hits = 0
        for fc in qs:
            p = getattr(fc, p_field)
            r = getattr(fc, r_field)
            if p is None or r is None:
                continue
            # Empates (p=0.5 o retorno 0) no son aciertos ni fallos: fuera.
            if p == 0.5 or r == 0:
                continue
            total += 1
            if (p > 0.5) == (r > 0):
                hits += 1
        by_h[h] = {
            "n": total,
            "hits": hits,
            "accuracy_pct": round(hits / total * 100, 1) if total else None,
        }
    return {"by_horizon": by_h, "n_forecasts": qs.count()}
