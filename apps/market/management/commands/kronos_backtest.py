"""Backtest walk-forward de Kronos (auditoría 2026-10-19).

El operador pidió ver desde el inicio si Kronos "se ve bien": por cada ticker
del universo se eligen anclas pasadas, se predice con el servicio real y se
mide el acierto direccional a 5/10/20 días (signo del retorno). Sin lookahead:
el modelo solo ve velas anteriores al ancla.

Criterio de pase del shadow (spec): >55% a 10d y >50% a 20d.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.core.models import SystemEvent
from apps.core.services.universe import active_universe
from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.market.services.kronos import KronosEngineError, kronos_predict

HORIZONS = (5, 10, 20)


class Command(BaseCommand):
    help = "Backtest walk-forward de Kronos sobre el universo vigilado."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--windows", type=int, default=8)
        parser.add_argument("--cap", type=int, default=40)
        parser.add_argument("--pred-len", type=int, default=20)

    def handle(self, *args: Any, **options: Any) -> None:
        windows = max(1, int(options["windows"]))
        cap = max(1, int(options["cap"]))
        pred_len = max(20, int(options["pred_len"]))
        tickers = sorted(active_universe().get("tickers", []))[:cap]
        companies = {c.ticker: c for c in Company.objects.filter(ticker__in=tickers)}
        hits = dict.fromkeys(HORIZONS, 0)
        total = dict.fromkeys(HORIZONS, 0)
        evaluated = skipped = failed = 0
        for ticker in tickers:
            company = companies.get(ticker)
            if company is None:
                skipped += 1
                continue
            rows = list(
                DailyPrice.objects.filter(company=company, close__isnull=False)
                .exclude(close=0)
                .order_by("trade_date")
            )
            need = settings.KRONOS_LOOKBACK + pred_len + 1
            if len(rows) < need:
                skipped += 1
                continue
            # anclas espaciadas: deja sitio para lookback antes y pred_len después
            span = len(rows) - need
            anchors = (
                [
                    len(rows) - pred_len - 1 - int(span * i / max(1, windows - 1))
                    for i in range(windows)
                ]
                if windows > 1
                else [len(rows) - pred_len - 1]
            )
            for idx in anchors:
                bars_rows = rows[max(0, idx - settings.KRONOS_LOOKBACK) : idx + 1]
                future = rows[idx + 1 : idx + 1 + pred_len]
                if not future:
                    continue
                last_close = float(bars_rows[-1].close)
                bars = [
                    {
                        "timestamps": str(r.trade_date),
                        "open": r.open,
                        "high": r.high,
                        "low": r.low,
                        "close": r.close,
                        "volume": r.volume or 0,
                    }
                    for r in bars_rows
                ]
                try:
                    paths = kronos_predict(
                        ticker,
                        bars,
                        lookback=settings.KRONOS_LOOKBACK,
                        pred_len=pred_len,
                        temperature=0.1,
                        top_p=0.9,
                        sample_count=1,
                    )
                except KronosEngineError:
                    failed += 1
                    continue
                preds = paths[0]
                evaluated += 1
                for h in HORIZONS:
                    if len(future) < h:
                        continue
                    actual = float(future[h - 1].close) > last_close
                    predicted = preds[min(h, pred_len) - 1] > last_close
                    total[h] += 1
                    if actual == predicted:
                        hits[h] += 1
        report = {
            str(h): {
                "n": total[h],
                "hits": hits[h],
                "accuracy_pct": round(hits[h] / total[h] * 100, 1) if total[h] else None,
            }
            for h in HORIZONS
        }
        passed = (report["10"]["accuracy_pct"] or 0) > 55 and (
            report["20"]["accuracy_pct"] or 0
        ) > 50
        summary = (
            f"kronos backtest walk-forward: {evaluated} forecasts · "
            + " · ".join(f"{h}d {report[str(h)]['accuracy_pct']}%" for h in HORIZONS)
            + f" · {'PASA' if passed else 'NO PASA'} (criterio 55%/50%)"
        )
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.SCORE,
            message=summary,
            payload={
                "by_horizon": report,
                "evaluated": evaluated,
                "skipped": skipped,
                "failed": failed,
                "passed": passed,
                "windows": windows,
                "cap": cap,
                "at": timezone.now().isoformat(),
            },
        )
        self.stdout.write(summary)
        if skipped:
            self.stdout.write(f"skipped (historia corta): {skipped}")
        if failed:
            self.stdout.write(f"fallos del engine: {failed}")
        # sanity: una corrida sin forecasts es un fallo del experimento
        if evaluated == 0:
            raise SystemExit(2)
