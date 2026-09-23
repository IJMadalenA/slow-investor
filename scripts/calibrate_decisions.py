"""Calibración D3: compuertas Jev contra los veredictos generativos del Golden Set.

Corre como proceso host (no depende del container web):
    rtk uv run python scripts/calibrate_decisions.py

Por cada ticker del golden set:
  1. VERDICT: analyze_company(refresh=True) genera el veredicto generativo; el
     estado idéntico se reconstruye desde la Extraction persistida y Jev
     clasifica. Verdad = GOLDEN.
  2. CIO: deliberación completa (quant+supply+geo+devil+CIO generativo) y
     classify_cio_verdict sobre el MISMO prompt. Referencia = veredicto CIO
     generativo de esta corrida (el golden set no tiene labels de Tribunal).
  3. STANCE: classify_stance sobre los mismos informes vs stance autodeclarado.

Barrera: 100% de acuerdo en los tres sitios. Una sola divergencia detiene el
script y se reporta para auditoría manual.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import django

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
django.setup()

from django.conf import settings

from apps.filings.models import Company
from apps.supply_chain.models import Extraction
from apps.supply_chain.services import decision_gates, extract as extract_svc, tribunal

# Reutiliza el golden set del T11: 6 tickers, verdad humana.
GOLDEN: dict[str, str] = {
    "AAPL": "FRAGILE ALERT",
    "NVDA": "FRAGILE ALERT",
    "ASML": "FRAGILE ALERT",
    "MSFT": "HOLD",
    "AMZN": "HOLD",
    "FN": "HIDDEN BUY",
}

OUT = Path("/tmp/opencode/calibration.json")


def _log(msg: str) -> None:
    print(msg, flush=True)


def _strategic_state(ticker: str) -> str:
    """Reconstruye el prompt de veredicto exacto desde la Extraction persistida."""
    company = Company.objects.filter(ticker=ticker).first()
    extraction = Extraction.objects.filter(company=company).order_by("-created_at").first()
    if extraction is None:
        raise RuntimeError(f"{ticker}: sin Extraction persistida")
    raw = extraction.raw_response or {}
    business = extract_svc.BusinessAnalysis.model_validate(raw["business"])
    risks = extract_svc.RiskAnalysis.model_validate(raw["risks"])
    tier, mission = extract_svc._tier_for(company)
    return extract_svc.VERDICT_USER_TEMPLATE.format(
        ticker=ticker,
        tier=tier,
        mission=mission,
        fundamentals=extract_svc._fundamentals_context(company),
        business_summary=extract_svc._summarize_business(business),
        risk_summary=extract_svc._summarize_risks(risks),
    )


def calibrate_strategic(ticker: str) -> dict:
    result = extract_svc.analyze_company(ticker, refresh=True)
    state = _strategic_state(ticker)
    chosen, decision = decision_gates.classify_strategic_verdict(state, ticker=ticker)
    expected = GOLDEN[ticker]
    generative = result.strategic_verdict
    answer = decision.answers["decision"]
    return {
        "site": "strategic",
        "ticker": ticker,
        "expected": expected,
        "generative": generative,
        "jev": chosen,
        "agreement": chosen == expected,
        "confidence": answer.confidence,
        "probabilities": answer.probabilities,
        "cost": decision.cost,
        "generative_agrees": generative == expected,
    }


def calibrate_tribunal(ticker: str) -> tuple[dict, dict]:
    """Deliberación generativa completa + compuertas deterministas sobre lo mismo."""
    quant = tribunal.run_quant(ticker)
    supply = tribunal.run_supply(ticker)
    geo = tribunal.run_geopolitical(ticker)
    devil, devil_stance = tribunal.run_devil(ticker, quant, supply, geo)

    prompts = tribunal.load_prompts()
    cio_state = tribunal._cio_user(
        ticker, quant, supply, geo, devil, prompts=prompts, memory="", transcript=""
    )
    cio_verdict, cio_rationale = tribunal.run_cio(
        ticker, quant, supply, geo, devil, prompts=prompts
    )
    cio_jev, cio_decision = decision_gates.classify_cio_verdict(cio_state, ticker=ticker)
    cio_answer = cio_decision.answers["decision"]

    stance_jev, stance_decision = decision_gates.classify_stance(quant, devil, ticker=ticker)
    stance_answer = stance_decision.answers["decision"]

    cio = {
        "site": "cio",
        "ticker": ticker,
        "generative": cio_verdict,
        "jev": cio_jev,
        "agreement": cio_jev == cio_verdict,
        "confidence": cio_answer.confidence,
        "probabilities": cio_answer.probabilities,
        "cost": cio_decision.cost,
        "rationale_chars": len(cio_rationale),
    }
    stance = {
        "site": "stance",
        "ticker": ticker,
        "generative": devil_stance,
        "jev": stance_jev,
        "agreement": stance_jev == devil_stance,
        "confidence": stance_answer.confidence,
        "probabilities": stance_answer.probabilities,
        "cost": stance_decision.cost,
    }
    return cio, stance


def main() -> int:
    _log(f"Golden set: {len(GOLDEN)} tickers | umbral={settings.DECISION_CONFIDENCE_MIN}")
    rows: list[dict] = []
    divergences: list[dict] = []
    t_start = time.monotonic()
    total_cost = 0.0

    for ticker in GOLDEN:
        t0 = time.monotonic()
        strategic = calibrate_strategic(ticker)
        cio, stance = calibrate_tribunal(ticker)
        elapsed = round(time.monotonic() - t0, 1)
        for row in (strategic, cio, stance):
            total_cost += row.get("cost") or 0.0
            if not row["agreement"]:
                divergences.append(row)
        rows.extend([strategic, cio, stance])
        _log(
            f"[{ticker}] strategic={strategic['jev']} (conf {strategic['confidence']}) "
            f"expected={strategic['expected']} | "
            f"cio={cio['jev']} (conf {cio['confidence']}) gen={cio['generative']} | "
            f"stance={stance['jev']} (conf {stance['confidence']}) gen={stance['generative']} "
            f"| {elapsed}s"
        )
        if divergences:
            _log(f"DIVERGENCIA en {ticker} — script detenido para auditoría manual.")
            break

    report = {
        "floor": settings.DECISION_CONFIDENCE_MIN,
        "elapsed_s": round(time.monotonic() - t_start, 1),
        "jev_cost_usd": round(total_cost, 8),
        "rows": rows,
        "divergences": divergences,
        "unanimity": not divergences,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2, default=str))
    _log(f"\nJSON crudo: {OUT}")
    _log(f"UNANIMIDAD: {report['unanimity']} | divergencias: {len(divergences)}")
    return 0 if report["unanimity"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
