"""Calibración del Tribunal contra Golden Set.

Ejemplos:
  python manage.py calibrate_tribunal --ticker MSFT
  python manage.py calibrate_tribunal --batch
  python manage.py calibrate_tribunal --batch --model qwen/qwen3-30b-a3b
"""

from __future__ import annotations

import logging
from pathlib import Path

from django.core.management.base import BaseCommand

from apps.core.services import pipeline
from apps.supply_chain.services import verdict_store
from apps.supply_chain.services.tribunal import (
    SIX_LEVELS,
    compare_verdict,
    confusion_matrix,
    load_golden_set,
    run_tribunal,
)

logger = logging.getLogger(__name__)

GOLDEN_SET_PATH = Path(__file__).resolve().parents[4] / "tests" / "fixtures" / "golden_set.json"


class Command(BaseCommand):
    help = "Calibra el Tribunal (5 roles LLM) contra el golden set y emite la matriz de confusión."

    def add_arguments(self, parser):
        parser.add_argument("--batch", action="store_true", help="ejecuta el golden set completo")
        parser.add_argument("--ticker", type=str, default=None, help="ejecuta un solo ticker")
        parser.add_argument("--model", type=str, default=None, help="override del modelo LLM")
        parser.add_argument(
            "--verbose",
            action="store_true",
            help="imprime el RATIONALE completo del CIO y, en ALERT/TOXIC, el informe del Quant",
        )

    def handle(self, *args, **options):
        tickers = load_golden_set(GOLDEN_SET_PATH)
        if options["ticker"]:
            symbol = options["ticker"].upper()
            entries = [e for e in tickers if e["ticker"] == symbol]
            if not entries:
                self.stderr.write(f"ticker {symbol} no está en el golden set")
                raise SystemExit(1)
            tickers = entries
        elif not options["batch"]:
            self.stderr.write("usa --ticker X o --batch")
            raise SystemExit(1)

        rows = []
        skipped = []
        for entry in tickers:
            symbol = entry["ticker"]
            errors = pipeline.ensure_data(symbol)
            if errors:
                skipped.append({"ticker": symbol, "reason": "; ".join(errors)})
                self.stdout.write(f"SKIP {symbol}: {errors[0]}")
                continue
            try:
                # Fase 74: la calibración ignora la memoria del comité — el
                # golden set exige reproducibilidad, no aprendizaje inmediato.
                result = run_tribunal(symbol, model=options["model"], use_memory=False)
            except Exception as exc:
                skipped.append({"ticker": symbol, "reason": str(exc)})
                self.stdout.write(f"SKIP {symbol}: {exc}")
                continue
            verdict_store.record_verdict(result, source="calibrate")
            cmp = compare_verdict(result.verdict, entry["expected"])
            rows.append(
                {
                    "ticker": symbol,
                    "expected": entry["expected"],
                    "actual": result.verdict,
                    "rationale": result.rationale,
                    "category": entry["category"],
                    **cmp,
                }
            )
            self.stdout.write(
                f"{symbol:8} | {','.join(entry['expected']):28} | {result.verdict:16} | "
                f"{'PASS' if cmp['pass'] else 'FAIL'}"
            )
            if options["verbose"]:
                self.stdout.write(f"  --- RATIONALE ({symbol}) ---\n{result.rationale}")
                if result.verdict.upper() in ("ALERT", "TOXIC"):
                    self.stdout.write(f"  --- INFORME QUANT ({symbol}) ---\n{result.quant}")

        self.stdout.write("")
        self.stdout.write("=" * 72)
        self.stdout.write("MATRIZ DE CONFUSIÓN")
        self.stdout.write("=" * 72)
        matrix = confusion_matrix(rows)
        self.stdout.write(f"Total evaluados: {matrix['total']} | Skipped: {len(skipped)}")
        self.stdout.write(
            f"Accuracy: {matrix['accuracy']:.1%}  ({matrix['passed']}/{matrix['total']})"
        )
        self.stdout.write(
            f"Tasa FP (BUY contra SELL/TOXIC): {matrix['fp_rate']:.1%}  "
            f"({matrix['fp_grave']} casos)"
        )
        self.stdout.write(
            f"Tasa FN (SELL contra BUY): {matrix['fn_rate']:.1%}  ({matrix['fn']} casos)"
        )

        for ticker in matrix["fp_tickers"]:
            self.stdout.write(self.style.ERROR(f"ERROR CRÍTICO: FP grave en {ticker}"))
        for ticker in matrix["fn_tickers"]:
            self.stdout.write(self.style.WARNING(f"Falso negativo: {ticker}"))

        if skipped:
            self.stdout.write("")
            self.stdout.write(f"Skipped ({len(skipped)}):")
            for item in skipped:
                self.stdout.write(f"  {item['ticker']}: {item['reason'][:120]}")

        self.stdout.write("")
        self.stdout.write(
            f"Escala: {' | '.join(SIX_LEVELS)}. Adyacencia 1 nivel aplicada. "
            "Verdictos no parseables cuentan como FAIL."
        )
