"""Comando walk-forward v2: calibra umbral en train y reporta valid/test."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Count

from apps.market.models import DailyPrice
from apps.tactics.services.backtest_v2 import build_panel, monthly_dates, run_period


class Command(BaseCommand):
    help = "Backtest walk-forward de la estrategia v2 (paper, sin órdenes)."

    def add_arguments(self, parser):
        parser.add_argument("--start", default="2023-10-01")
        parser.add_argument("--end", default="2026-10-31")
        parser.add_argument("--limit", type=int, default=300)
        parser.add_argument("--thresholds", default="40,50,60,70,80")
        parser.add_argument("--output", default="docs/alpha-first/backtest_v2.json")

    def handle(self, *args, **options):
        start = date.fromisoformat(options["start"])
        end = date.fromisoformat(options["end"])
        limit = options["limit"]
        thresholds = [float(x) for x in options["thresholds"].split(",") if x.strip()]
        dates = monthly_dates(start, end)
        self.stdout.write(f"panel: {len(dates)} fechas, universo {limit}")
        panel = build_panel(dates, limit=limit)
        train_end = date(2024, 12, 31)
        val_end = date(2025, 12, 31)
        train_dates = [d for d in dates if d <= train_end]
        val_dates = [d for d in dates if train_end < d <= val_end]
        test_dates = [d for d in dates if d > val_end]

        train_results: dict[str, dict] = {}
        eligible: list[tuple[float, dict]] = []
        for threshold in thresholds:
            result = run_period({d: panel[d] for d in train_dates}, start, train_end, threshold)
            train_results[str(threshold)] = result["metrics"]
            m = result["metrics"]
            if m["n_trades"] >= 30 and m["alpha_vs_spy_pct"] is not None:
                eligible.append((threshold, m))
        # Menor umbral dentro de 1 pp del mejor alpha: prioriza muestra shadow
        # sin comprar una degradación material de alpha.
        if eligible:
            best_alpha = max(m["alpha_vs_spy_pct"] for _, m in eligible)
            chosen = min(t for t, m in eligible if m["alpha_vs_spy_pct"] >= best_alpha - 1.0)
        else:
            chosen = thresholds[0]
        validation = run_period(
            {d: panel[d] for d in val_dates},
            date(2025, 1, 1),
            val_end,
            chosen,
        )
        test = run_period(
            {d: panel[d] for d in test_dates},
            date(2026, 1, 1),
            end,
            chosen,
        )
        coverage = DailyPrice.objects.filter(trade_date__range=(start, end)).aggregate(
            total=Count("id"), adj=Count("adj_close")
        )
        payload = {
            "strategy_version": "v2",
            "adj_close_coverage_pct": (
                round(coverage["adj"] / coverage["total"] * 100, 1) if coverage["total"] else None
            ),
            "data_window": {"start": str(start), "end": str(end)},
            "panel_dates": len(dates),
            "chosen_threshold": chosen,
            "train": {"metrics": train_results.get(str(chosen)), "grid": train_results},
            "validation": validation,
            "test": test,
            "limitations": [
                "2023 solo tiene precios amplios desde octubre",
                "adj_close calculado desde dividendos: total-return aproximado",
                "cap sectorial 25% solo aplica a sectores conocidos; resto sin cap",
                "earnings: yfinance donde hay evento; fallback Filing ±7d",
                "sesgo de supervivencia: universo = empresas con precios en DB",
                "cierre forzado al final de cada periodo (exit_kind=TIME)",
                "el backtest usa factores cuantitativos, no señales LLM",
                "entrada simulada al open; el generador vivo usa LIMIT 0.5xATR",
            ],
        }
        output = Path(options["output"])
        if not output.is_absolute():
            output = Path(settings.BASE_DIR) / output
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        self.stdout.write(
            json.dumps(
                {
                    "threshold": chosen,
                    "train": payload["train"]["metrics"],
                    "validation": validation["metrics"],
                    "test": test["metrics"],
                },
                ensure_ascii=False,
            )
        )
