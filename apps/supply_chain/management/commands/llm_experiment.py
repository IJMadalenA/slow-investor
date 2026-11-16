"""A/B de prompts y ablación de roles del Tribunal (Fase 3).

No emite órdenes. Cada corrida se persiste con source=experiment:<versión> para
que la telemetría quede separada del ciclo operativo. La ablación solo mide:
quita un informe y vuelve a pedir el veredicto al CIO.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.core.services.llm import collect_usage
from apps.core.services.pricing import usage_cost
from apps.supply_chain.services.tribunal import (
    load_prompts,
    run_cio,
    run_tribunal,
)
from apps.supply_chain.services.verdict_store import record_verdict

ROLES = ("quant", "supply", "geo", "devil")
VALID_VERSIONS = {"v2", "v3"}


class Command(BaseCommand):
    help = "Ejecuta el Tribunal v2/v3 y una ablación de roles; no opera."

    def add_arguments(self, parser):
        parser.add_argument("--tickers", default="MSFT,UTHR,TWLO,EXEL,DUOL,DOCU,RCUS,TTC")
        parser.add_argument("--versions", default="v2,v3")
        parser.add_argument("--routing", action="store_true")
        parser.add_argument("--ablate", action="store_true")
        parser.add_argument("--output", default="docs/alpha-first/fase3-experiment.json")

    def handle(self, *args, **options):
        tickers = [t.strip().upper() for t in options["tickers"].split(",") if t.strip()]
        versions = [v.strip() for v in options["versions"].split(",") if v.strip()]
        invalid = set(versions) - VALID_VERSIONS
        if invalid:
            self.stderr.write(f"versiones no válidas: {sorted(invalid)}")
            return
        rows: list[dict] = []
        ablations: list[dict] = []

        for ticker in tickers:
            for version in versions:
                started = time.monotonic()
                try:
                    # Sin memoria: v2 y v3 deben ver el mismo material. Con memoria,
                    # v3 leería el veredicto v2 recién persistido y el A/B se confunde.
                    result = run_tribunal(
                        ticker,
                        prompt_version=version,
                        routing=options["routing"],
                        use_memory=False,
                    )
                except Exception as exc:  # una corrida fallida no aborta el A/B
                    rows.append({"ticker": ticker, "version": version, "error": str(exc)})
                    self.stderr.write(f"{ticker} {version}: ERROR {exc}")
                    continue
                duration_ms = int((time.monotonic() - started) * 1000)
                record_verdict(result, source=f"experiment:{version}", duration_ms=duration_ms)
                rows.append(
                    {
                        "ticker": ticker,
                        "version": version,
                        "verdict": result.verdict,
                        "confidence": result.confidence,
                        "cost": float(result.estimated_cost or 0),
                        "grounding": result.grounding_score,
                        "citations": list(getattr(result, "citations", ())),
                        "rationale": result.rationale,
                        "duration_ms": duration_ms,
                        "model": result.model,
                    }
                )
                self.stdout.write(
                    f"{ticker} {version}: {result.verdict} "
                    f"conf={result.confidence} cost=${float(result.estimated_cost or 0):.4f}"
                )
                if options["ablate"] and version == "v3":
                    ablations.extend(self._ablate(ticker, result))

        payload = {
            "tickers": tickers,
            "versions": versions,
            "routing": bool(options["routing"]),
            "use_memory": False,
            "rows": rows,
            "ablations": ablations,
        }
        output = Path(options["output"])
        if not output.is_absolute():
            output = Path(settings.BASE_DIR) / output
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        self.stdout.write(self.style.SUCCESS(f"escrito {output}"))

    def _ablate(self, ticker: str, result) -> list[dict]:
        prompts = load_prompts("v3")
        base = {
            "quant": result.quant,
            "supply": result.supply,
            "geo": result.geopolitical,
            "devil": result.devil,
        }
        baseline = {
            "verdict": result.verdict,
            "confidence": result.confidence,
            "model": result.model,
            "escalated": result.model != settings.OPENROUTER_MODEL_OPERATIVE,
        }
        rows: list[dict] = []
        for removed in ROLES:
            reports = {**base, removed: ""}
            metadata: dict = {}
            started = time.monotonic()
            try:
                with collect_usage() as usage:
                    verdict, rationale = run_cio(
                        ticker,
                        reports["quant"],
                        reports["supply"],
                        reports["geo"],
                        reports["devil"],
                        model=settings.OPENROUTER_MODEL_OPERATIVE,
                        prompts=prompts,
                        metadata=metadata,
                    )
                confidence = metadata.get("confidence")
                if confidence is None:
                    confidence = 0.0
                cost = usage_cost(usage) if usage else 0.0
                rows.append(
                    {
                        "ticker": ticker,
                        "removed": removed,
                        "baseline": baseline,
                        "verdict": verdict,
                        "confidence": confidence,
                        "delta_verdict": verdict != result.verdict,
                        "delta_confidence": round(confidence - (result.confidence or 0.0), 3),
                        "cost": round(cost, 6),
                        "model": settings.OPENROUTER_MODEL_OPERATIVE,
                        "duration_ms": int((time.monotonic() - started) * 1000),
                        "rationale": rationale,
                    }
                )
            except Exception as exc:  # la ablación es telemetría
                rows.append({"ticker": ticker, "removed": removed, "error": str(exc)})
        return rows
