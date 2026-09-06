"""Evaluación offline T11 v2: modelos LLM contra golden set de supply-chain.

Corre como proceso host (no depende del container web):
    DATABASE_URL=postgres://slow_investor:slow_investor@localhost:5433/slow_investor \
    rtk uv run python scripts/eval_llm.py

Flujo: asegura datos (filings+financials+prices) → por modelo x ticker:
analyze_company(refresh=True) → métricas + coste exacto (tokens x pricing).
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

import django
import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
django.setup()

from django.conf import settings

from apps.filings.services.ingestion import ingest_company
from apps.fundamentals.services.statements import STATEMENT_TYPES, ingest_statements
from apps.market.services.prices import ingest_prices
from apps.supply_chain.services import extract as svc
from apps.supply_chain.services.llm import LLMError

MODELS = [
    # Flota de 3 modelos (Fase LLM): percepción / intelecto / juez.
    "deepseek/deepseek-v4-flash-0731",
    "deepseek/deepseek-v4-pro-0813",
    "moonshotai/kimi-k3",
]

GOLDEN: dict[str, str] = {
    "AAPL": "FRAGILE ALERT",
    "NVDA": "FRAGILE ALERT",
    "ASML": "FRAGILE ALERT",
    "MSFT": "HOLD",
    "AMZN": "HOLD",
    "FN": "HIDDEN BUY",
}

TICKERS = list(GOLDEN)


def log(msg: str) -> None:
    print(msg, flush=True)


def ensure_data(ticker: str) -> None:
    from apps.filings.models import Filing
    from apps.fundamentals.models import Statement
    from apps.market.models import DailyPrice

    t = ticker.upper()
    if not Filing.objects.filter(company__ticker=t).exists():
        log(f"[data] {ticker}: filings...")
        try:
            ingest_company(ticker)
        except Exception as exc:
            log(f"[data] {ticker}: filings ERROR {exc}")
    for stmt in STATEMENT_TYPES:
        if not Statement.objects.filter(company__ticker=t, statement_type=stmt).exists():
            log(f"[data] {ticker}: financials/{stmt}...")
            try:
                ingest_statements(ticker, stmt)
            except Exception as exc:
                log(f"[data] {ticker}: financials/{stmt} ERROR {exc}")
    if not DailyPrice.objects.filter(company__ticker=t).exists():
        log(f"[data] {ticker}: prices...")
        try:
            ingest_prices(ticker)
        except Exception as exc:
            log(f"[data] {ticker}: prices ERROR {exc}")


def fetch_pricing() -> dict[str, dict[str, float]]:
    with httpx.Client(timeout=30) as client:
        resp = client.get(
            f"{settings.OPENROUTER_BASE_URL}/models",
            headers={"Authorization": f"Bearer {settings.OPENROUTER_API_KEY}"},
        )
        resp.raise_for_status()
    pricing: dict[str, dict[str, float]] = {}
    for item in resp.json().get("data", []):
        mid = item.get("id")
        p = item.get("pricing", {})
        if mid and p:
            pricing[mid] = {
                "prompt": float(p.get("prompt", 0)),
                "completion": float(p.get("completion", 0)),
                "cache_read": float(p.get("input_cache_read", 0)),
            }
    return pricing


class UsageTracker:
    def __init__(self, pricing: dict[str, dict[str, float]]) -> None:
        self.pricing = pricing
        self.records: list[dict] = []

    def complete_json(
        self,
        system: str,
        user: str,
        *,
        model: str | None = None,
        retries: int = 3,
        base_delay: float = 1.0,
        timeout: int = 300,
    ) -> dict:
        api_key = settings.OPENROUTER_API_KEY
        if not api_key:
            raise LLMError("OPENROUTER_API_KEY no configurada")
        base_url = settings.OPENROUTER_BASE_URL
        model_name = model or settings.OPENROUTER_MODEL
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        system_message: dict = {"role": "system", "content": system}
        if "openrouter.ai" in base_url:
            system_message["cache_control"] = {"type": "ephemeral"}
        payload = {
            "model": model_name,
            "messages": [system_message, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
            "temperature": 0.1,
        }
        last_exc: Exception | None = None
        with httpx.Client(timeout=timeout) as client:
            for attempt in range(retries):
                try:
                    resp = client.post(url, json=payload, headers=headers)
                    resp.raise_for_status()
                    body = resp.json()
                    content = body["choices"][0]["message"]["content"]
                    usage = body.get("usage", {})
                    self.records.append({"model": model_name, "usage": usage})
                    data = json.loads(content)
                    if not isinstance(data, dict):
                        raise ValueError("respuesta no es objeto JSON")
                    return data
                except (
                    httpx.HTTPError,
                    KeyError,
                    IndexError,
                    json.JSONDecodeError,
                    ValueError,
                ) as exc:
                    last_exc = exc
                    time.sleep(base_delay * (2**attempt))
        raise LLMError(f"LLM falló tras {retries} intentos: {last_exc}")

    def cost_for(self, model: str) -> float:
        price = self.pricing.get(model, {"prompt": 0, "completion": 0, "cache_read": 0})
        total = 0.0
        for rec in self.records:
            if rec["model"] != model:
                continue
            usage = rec["usage"]
            total += (usage.get("prompt_tokens", 0) or 0) * price["prompt"]
            total += (usage.get("completion_tokens", 0) or 0) * price["completion"]
            cached = usage.get("prompt_tokens_details", {}).get("cached_tokens", 0) or 0
            total += cached * price["cache_read"]
        return total


def main() -> int:
    for ticker in TICKERS:
        ensure_data(ticker)

    pricing = fetch_pricing()
    tracker = UsageTracker(pricing)
    svc.complete_json = tracker.complete_json  # ty: ignore

    results: dict[str, dict[str, dict]] = {}
    errors: dict[str, str] = {}
    for model in MODELS:
        log(f"[eval] modelo {model}")
        for ticker in TICKERS:
            log(f"[eval] {model} :: {ticker}")
            try:
                result = svc.analyze_company(ticker, refresh=True, model=model)
                results.setdefault(ticker, {})[model] = result.model_dump()
            except Exception as exc:  # el eval debe sobrevivir a errores puntuales
                errors[f"{model}::{ticker}"] = f"{type(exc).__name__}: {exc}"
                results.setdefault(ticker, {})[model] = {"error": str(exc)}

    report = build_report(results, errors, tracker)
    out_path = Path("/tmp/opencode/eval_t11.json")
    out_path.write_text(json.dumps(report, indent=2, default=str))
    log(f"[eval] raw guardado en {out_path}")
    print_markdown(report)
    return 0


def build_report(
    results: dict[str, dict[str, dict]],
    errors: dict[str, str],
    tracker: UsageTracker,
) -> dict:
    per_model: dict[str, dict] = {}
    for model in MODELS:
        hits = 0
        total = 0
        per_ticker: dict[str, str] = {}
        for ticker in TICKERS:
            got = results.get(ticker, {}).get(model, {})
            verdict = got.get("strategic_verdict")
            per_ticker[ticker] = verdict or "ERROR"
            if verdict:
                total += 1
                if verdict == GOLDEN[ticker]:
                    hits += 1
        per_model[model] = {
            "accuracy": round(hits / total, 4) if total else None,
            "hits": hits,
            "total": total,
            "per_ticker": per_ticker,
            "cost_usd": round(tracker.cost_for(model), 6),
            "calls": len([r for r in tracker.records if r["model"] == model]),
        }
    agreement: dict[str, float | None] = {}
    for ticker in TICKERS:
        names = []
        for model in MODELS:
            got = results.get(ticker, {}).get(model, {})
            names.append({s["name"] for s in got.get("suppliers", [])})
        common = set.intersection(*names) if names else set()
        union = set.union(*names) if names else set()
        agreement[ticker] = round(len(common) / len(union), 4) if union else None
    tier_hits = Counter()
    tier_total = Counter()
    for ticker, expected in GOLDEN.items():
        tier = "T2" if ticker == "FN" else "T1"
        for model in MODELS:
            verdict = results.get(ticker, {}).get(model, {}).get("strategic_verdict")
            if verdict:
                tier_total[tier] += 1
                if verdict == expected:
                    tier_hits[tier] += 1
    return {
        "per_model": per_model,
        "supplier_agreement": agreement,
        "tier_accuracy": {
            tier: round(tier_hits[tier] / tier_total[tier], 4) if tier_total[tier] else None
            for tier in ("T1", "T2")
        },
        "errors": errors,
        "total_cost_usd": round(sum(tracker.cost_for(m) for m in MODELS), 6),
        "golden": GOLDEN,
    }


def print_markdown(report: dict) -> None:
    print("\n## RESULTADOS EVAL T11\n")
    header = "| Modelo | Accuracy verdict | Coste USD | Llamadas |"
    sep = "|---|---|---|---|"
    print(header)
    print(sep)
    for model, data in report["per_model"].items():
        acc = data["accuracy"]
        acc_s = f"{acc * 100:.1f}%" if acc is not None else "—"
        print(
            f"| {model} | {acc_s} ({data['hits']}/{data['total']}) | "
            f"{data['cost_usd']:.4f} | {data['calls']} |"
        )
    print()
    tickers_header = "| Ticker | " + " | ".join(report["per_model"]) + " |"
    tickers_sep = "|---" * (len(report["per_model"]) + 1) + "|"
    print(tickers_header)
    print(tickers_sep)
    for ticker, expected in report["golden"].items():
        row = f"| {ticker} (esperado: {expected}) | "
        row += " | ".join(
            str(report["per_model"][m]["per_ticker"].get(ticker, "ERROR"))
            for m in report["per_model"]
        )
        row += " |"
        print(row)
    print()
    print("## ACUERDO INTER-MODELO (suppliers)")
    for ticker, ag in report["supplier_agreement"].items():
        print(f"- {ticker}: {ag if ag is not None else '—'}")
    print()
    print("## ACCURACY POR TIER")
    for tier, acc in report["tier_accuracy"].items():
        acc_s = f"{acc * 100:.1f}%" if acc is not None else "—"
        print(f"- {tier}: {acc_s}")
    if report["errors"]:
        print("\n## ERRORES")
        for key, msg in report["errors"].items():
            print(f"- {key}: {msg}")
    print(f"\n## COSTE TOTAL: {report['total_cost_usd']:.4f} USD")


if __name__ == "__main__":
    raise SystemExit(main())
