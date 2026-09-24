"""Calibración D3.1: compuertas Jev contra los veredictos generativos del Golden Set.

Corre como proceso host (no depende del container web):
    rtk uv run python scripts/calibrate_decisions.py

Doctrina D3.1 (por construcción, no por disciplina):
  - Jev y el CIO generativo ven EXACTAMENTE el mismo material, armando la
    deliberación con tribunal._assemble_deliberation y pasándole memoria
    (past_lessons) y transcript (compuerta C).
  - El estado de Jev va PURIFICADO: sin directivas de formato (json_directive=False,
    sin bloque "Devuelve JSON exacto"). Jev lleva el esquema forzado.
  - Sin freno de emergencia: los 6 tickers se evalúan de principio a fin.

Barrera histórica (ley del 100%): se reporta, no se impone — este script
audita; el corte depende del operador.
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

OUT = Path("/tmp/opencode/calibration_v2.json")
FAST_FAIL = "--fast-fail" in sys.argv
# --only AAPL,NVDA acota la corrida (una llamada LLM colgada no tumba la auditoría).
ONLY = [
    t.strip().upper()
    for t in next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--only=")), "").split(",")
    if t.strip()
]


def _log(msg: str) -> None:
    print(msg, flush=True)


def _answer(decision):
    return decision.answers["decision"]


def _row(site, ticker, generative, raw_choice, emitted, answer, agreement_ref, cost, extra=None):
    conf = answer.confidence or 0.0
    row = {
        "site": site,
        "ticker": ticker,
        "generative": generative,
        "raw_choice": raw_choice,
        "emitted": emitted,
        "confidence": conf,
        "probabilities": answer.probabilities,
        "cost": cost,
        "band_applied": raw_choice != emitted,
        "below_floor": conf < settings.DECISION_CONFIDENCE_MIN,
        "agrees_generative": (emitted == generative) if generative is not None else None,
        "raw_agrees_generative": raw_choice == generative,
        "confident_agreement": emitted == generative and conf >= settings.DECISION_CONFIDENCE_MIN,
    }
    if agreement_ref is not None:
        row["expected"] = agreement_ref
        row["agrees_truth"] = emitted == agreement_ref
        row["raw_agrees_truth"] = raw_choice == agreement_ref
    if extra:
        row.update(extra)
    return row


def calibrate_strategic(ticker: str) -> dict:
    result = extract_svc.analyze_company(ticker, refresh=True)
    company = Company.objects.filter(ticker=ticker).first()
    extraction = Extraction.objects.filter(company=company).order_by("-created_at").first()
    raw = (extraction.raw_response or {}) if extraction is not None else {}
    business = extract_svc.BusinessAnalysis.model_validate(raw["business"])
    risks = extract_svc.RiskAnalysis.model_validate(raw["risks"])
    tier, mission = extract_svc._tier_for(company)
    state = extract_svc.verdict_decision_state(
        ticker,
        tier=tier,
        mission=mission,
        fundamentals=extract_svc._fundamentals_context(company),
        business_summary=extract_svc._summarize_business(business),
        risk_summary=extract_svc._summarize_risks(risks),
    )
    emitted, decision = decision_gates.classify_strategic_verdict(state, ticker=ticker)
    return _row(
        "strategic",
        ticker,
        result.strategic_verdict,
        _answer(decision).choice,
        emitted or "",
        _answer(decision),
        GOLDEN[ticker],
        decision.cost,
    )


def calibrate_tribunal(ticker: str) -> tuple[dict, dict]:
    prompts = tribunal.load_prompts()
    memory = tribunal.past_lessons(ticker)
    quant, supply, geo = tribunal._assemble_deliberation(ticker, prompts)
    devil_raw, devil_stance = tribunal.run_devil(
        ticker, quant, supply, geo, prompts=prompts, memory=memory
    )
    devil = tribunal._sanitize_report(devil_raw, role="devil")

    transcript = ""
    if devil_stance == "CONTRADICT":
        try:
            transcript = tribunal.run_replica(ticker, quant, devil, prompts=prompts)
        except (tribunal.TribunalError, Exception):
            transcript = ""

    cio_verdict, cio_rationale = tribunal.run_cio(
        ticker, quant, supply, geo, devil, prompts=prompts, memory=memory, transcript=transcript
    )
    cio_state = tribunal._cio_user(
        ticker,
        quant,
        supply,
        geo,
        devil,
        prompts=prompts,
        memory=memory,
        transcript=transcript,
        json_directive=False,
    )
    cio_emitted, cio_decision = decision_gates.classify_cio_verdict(cio_state, ticker=ticker)

    stance_emitted, stance_decision = decision_gates.classify_stance(
        quant, supply, geo, devil, ticker=ticker
    )

    cio = _row(
        "cio",
        ticker,
        cio_verdict,
        _answer(cio_decision).choice,
        cio_emitted,
        _answer(cio_decision),
        None,
        cio_decision.cost,
        {
            "memory_chars": len(memory),
            "transcript_used": bool(transcript),
            "rationale_chars": len(cio_rationale),
        },
    )
    stance = _row(
        "stance",
        ticker,
        None,
        _answer(stance_decision).choice,
        stance_emitted,
        _answer(stance_decision),
        None,
        stance_decision.cost,
        {"transcript_used": bool(transcript), "corte_s3": True},
    )
    return cio, stance


def _skipped(site: str, ticker: str, reason: str) -> dict:
    return {
        "site": site,
        "ticker": ticker,
        "skipped": True,
        "reason": reason[:200],
        "generative": "<FALLO GENERATIVO>",
        "raw_choice": None,
        "emitted": None,
        "confidence": 0.0,
        "agrees_generative": False,
        "confident_agreement": False,
        "band_applied": False,
        "below_floor": True,
        "cost": 0.0,
    }


def _with_retry(fn):
    """Un reintento: el LLM generativo es estocástico y su fallo no invalida
    la auditoría determinista (el propio baseline colapsó en NVDA v2)."""
    for attempt in range(2):
        try:
            return fn()
        except Exception as exc:
            if attempt == 1:
                return exc
    raise RuntimeError("unreachable")


def main() -> int:
    tickers = [t for t in GOLDEN if not ONLY or t in ONLY]
    _log(
        f"Golden set: {len(tickers)} tickers | umbral={settings.DECISION_CONFIDENCE_MIN}"
        f" | freno={FAST_FAIL}"
    )
    rows: list[dict] = []
    t_start = time.monotonic()
    jev_cost = 0.0
    divergences: list[dict] = []
    out_path = OUT if not ONLY else OUT.with_name(f"calibration_v2_{'_'.join(ONLY)}.json")

    def persist(elapsed):
        def rate(key):
            return round(sum(1 for r in rows if r.get(key)) / len(rows), 3) if rows else None

        report = {
            "floor": settings.DECISION_CONFIDENCE_MIN,
            "elapsed_s": elapsed,
            "jev_cost_usd": round(jev_cost, 8),
            "rows": rows,
            "divergences": divergences,
            "rates": {
                "raw_vs_reference_strategic": rate("raw_agrees_truth"),
                "confident_agreement": rate("confident_agreement"),
                "band_applied": rate("band_applied"),
                "below_floor": rate("below_floor"),
            },
            "unanimity_100": not divergences,
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2, default=str))

    for ticker in tickers:
        t0 = time.monotonic()
        result = _with_retry(lambda t=ticker: calibrate_strategic(t))
        if isinstance(result, Exception):
            strategic = _skipped("strategic", ticker, f"{type(result).__name__}: {result}")
        else:
            strategic = result
        result = _with_retry(lambda t=ticker: calibrate_tribunal(t))
        if isinstance(result, Exception):
            cio = _skipped("cio", ticker, f"{type(result).__name__}: {result}")
            stance = _skipped("stance", ticker, "tribunal generativo no disponible")
        else:
            cio, stance = result
        elapsed = round(time.monotonic() - t0, 1)
        for row in (strategic, cio, stance):
            jev_cost += row.get("cost") or 0.0
            ref = row.get("agrees_truth", row.get("agrees_generative"))
            if ref is False:
                divergences.append(row)
        rows.extend([strategic, cio, stance])
        persist(round(time.monotonic() - t_start, 1))
        _log(
            f"[{ticker}] {elapsed}s | strategic raw={strategic.get('raw_choice')}"
            f" emit={strategic.get('emitted')} conf={strategic.get('confidence')}"
            f" truth={strategic.get('expected')} |"
            f" cio raw={cio.get('raw_choice')} emit={cio.get('emitted')}"
            f" conf={cio.get('confidence')} gen={cio.get('generative')}"
            f" | stance raw={stance.get('raw_choice')} emit={stance.get('emitted')}"
            f" conf={stance.get('confidence')} gen={stance.get('generative')}"
        )
        if FAST_FAIL and divergences:
            _log(f"FRENO ACTIVADO en {ticker}")
            break

    persist(round(time.monotonic() - t_start, 1))
    _log(f"\nJSON crudo: {out_path}")
    _log(f"costes Jev: ${jev_cost:.8f} | elapsed: {round(time.monotonic() - t_start, 1)}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
