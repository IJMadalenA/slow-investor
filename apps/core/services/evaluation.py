"""Evaluación táctica reutilizable (F53.A): ingesta + métricas + Tribunal.

Extraída del comando `evaluate` (lección F1 del repo): la CLI, la tool MCP y
la vista MAGI del admin comparten UNA implementación del flujo completo.
Errores de dominio como excepciones propias con mensaje seguro para mostrar.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from apps.core.services import pipeline
from apps.core.utils.logs import restore_log_levels, silence_transport_logs
from apps.supply_chain.models import TribunalVerdict
from apps.supply_chain.services import verdict_store
from apps.supply_chain.services.tribunal import run_tribunal

logger = logging.getLogger(__name__)

MAGI_MODULES: list[tuple[str, str]] = [
    ("MELCHIOR-1", "QUANT ANALYST"),
    ("BALTHASAR-2", "ENTORNO · SUPPLY + GEOPOLÍTICO"),
    ("CASPER-3", "RESUMEN DE DECISIÓN"),
]

CONCLUSION_FALLBACK_LABELS = (
    "DECISION:",
    "WHY:",
    "KEY RISK:",
    "INVALIDATION:",
)


class EvaluationError(Exception):
    """Fallo controlado de la evaluación; mensaje seguro para UI."""


class StructuralBlockError(EvaluationError):
    """Defecto estructural conocido (F37.2): ni un byte de red ni de LLM."""


def format_money(value: float | None) -> str:
    return "—" if value is None else f"${value / 1e9:.1f}B"


def format_pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%"


def metrics_pairs(company: Any) -> list[tuple[str, str]]:
    """Métricas clave como pares (label, valor) — formato que espera
    `expand_rationale` del Tribunal. Fuente única para CLI y panel MAGI."""
    from apps.fundamentals.models import Statement
    from apps.fundamentals.services.derivatives import derivatives_snapshot
    from apps.fundamentals.services.ratios import _div

    snap = derivatives_snapshot(company)
    debt_to_equity: float | None = None
    balance = (
        Statement.objects.filter(company=company, statement_type="balance", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    )
    if balance:
        debt_to_equity = _div(
            (balance.data or {}).get("total_liabilities"),
            (balance.data or {}).get("total_equity"),
        )
    return [
        ("FCF (último FY)", format_money(snap["fcf"])),
        ("Revenue CAGR 3Y", format_pct(snap["revenue_cagr_3y"])),
        ("Revenue CAGR 5Y", format_pct(snap["revenue_cagr_5y"])),
        ("Margen operativo", format_pct(snap["operating_margin"])),
        ("FCF / Net Income", format_pct(snap["fcf_to_net_income"])),
        ("Deuda / Equity", format_pct(debt_to_equity)),
    ]


def metrics_lines(company: Any) -> list[str]:
    """Versión 'label: value' para el módulo QUANT de MAGI."""
    return [f"{label}: {value}" for label, value in metrics_pairs(company)]


def collect_sentiment(company: Any) -> tuple[float | None, str]:
    """(score, línea de sentimiento) desde el radar FinBERT si existe."""
    from apps.nlp.models import CompanySentiment

    sentiment = CompanySentiment.objects.filter(company=company).first()
    if sentiment is None:
        return None, "SENTIMIENTO (FinBERT): sin datos de radar"
    return (
        sentiment.sentiment_score,
        f"SENTIMIENTO (FinBERT): {sentiment.sentiment_score:+.2f} [{sentiment.polarity}]",
    )


def flags_lines(company: Any, sentiment_score: float | None) -> list[str]:
    from apps.fundamentals.services.derivatives import sentiment_flags, system_flags

    raw = system_flags(company) + sentiment_flags(company, sentiment_score)
    return [line.strip() for line in raw.splitlines() if "[SYSTEM FLAG" in line]


_MD_PATTERNS = (
    ("###", ""),
    ("##", ""),
    ("#", ""),
    ("**", ""),
    ("__", ""),
    ("`", ""),
    ("|", " "),
)


def _strip_markdown(line: str) -> str:
    """Limpieza de markdown para el render de estética terminal (F53.A-bis).

    La plataforma no renderiza markdown: `**negrita**`, cabeceras y tablas se
    veían como ruido. Los guiones de lista sí son lenguaje terminal legítimo.
    """
    out = line
    for token, replacement in _MD_PATTERNS:
        out = out.replace(token, replacement)
    return out.strip()


def _split_report(text: str | None) -> list[str]:
    lines = [
        clean
        for clean in (_strip_markdown(line.strip()) for line in (text or "").splitlines())
        if clean
    ]
    return lines or ["(sin informe generado por este módulo)"]


def evaluate_now(ticker: str, model: str | None = None) -> dict[str, Any]:
    """Flujo completo síncrono: ingesta → Tribunal → veredicto persistido.

    Devuelve el dict listo para el panel MAGI del admin. Lanza
    StructuralBlockError antes de tocar red si el ticker está bloqueado y
    EvaluationError ante fallos de dominio controlados.
    """
    symbol = ticker.strip().upper()
    if not re.fullmatch(r"[A-Z0-9.\-]{1,16}", symbol):
        raise EvaluationError(f"ticker inválido: {ticker!r}")

    from apps.filings.services.block_ledger import blocked_reason

    structural = blocked_reason(symbol)
    if structural:
        raise StructuralBlockError(f"bloqueo estructural: {structural}")

    errors, warnings = pipeline.ensure_data_detail(symbol)
    if errors:
        raise EvaluationError(f"ingesta incompleta para {symbol}: {errors[0]}")

    from apps.filings.models import Company

    company = Company.objects.filter(ticker=symbol).first()
    if company is None:
        raise EvaluationError(f"ticker no ingerido: {symbol}")

    sentiment_score, sentiment_line = collect_sentiment(company)

    previous = silence_transport_logs()
    start_ns = time.perf_counter_ns()
    try:
        result = run_tribunal(symbol, model=model)
    finally:
        restore_log_levels(previous)
    duration_ms = (time.perf_counter_ns() - start_ns) // 1_000_000

    row = verdict_store.record_verdict(result, source="evaluate", duration_ms=duration_ms)
    quant_lines = [
        f"OBJETIVO: {company.name or symbol} · {symbol}",
        *metrics_lines(company),
        sentiment_line,
    ]
    # Hallazgo RDDT: avisos de ingesta soft (dividendos/insiders/10-K caídos)
    # no abortan la deliberación — se declaran en el módulo QUANT.
    quant_lines.extend(f"WARN INGESTA: {w}" for w in warnings)
    flags = flags_lines(company, sentiment_score)
    quant_lines.extend(flags if flags else ["sin banderas del sistema"])

    # F53.A-bis: entorno fusionado (supply+geo) y devil delimitado a cabecera.
    entorno_lines = [
        *_split_report(result.supply)[:5],
        "--- GEO ---",
        *_split_report(result.geopolitical)[:5],
    ]

    # Nodo de conclusión: una llamada LLM más (~$0.001-0.004) que comprime los
    # informes técnicos en DECISIÓN/POR QUÉ/RIESGO/INVALIDACIÓN. Degenera al
    # rationale del CIO si falla (el veredicto ya está persistido, jamás se pierde).
    conclusion_text = ""
    try:
        from apps.supply_chain.services.tribunal import synthesize_conclusion

        previous_syn = silence_transport_logs()
        try:
            conclusion_text = synthesize_conclusion(
                symbol,
                result.verdict,
                result.rationale,
                result.quant,
                result.supply,
                result.geopolitical,
                result.devil,
            )
        finally:
            restore_log_levels(previous_syn)
    except Exception:
        logger.warning(
            "%s - nodo conclusión falló; degrada al rationale del CIO", symbol, exc_info=True
        )

    if row is not None and conclusion_text and getattr(row, "pk", None):
        TribunalVerdict.objects.filter(pk=row.pk).update(conclusion=conclusion_text)

    if conclusion_text:
        decision_lines = [
            _strip_markdown(line.strip()) for line in conclusion_text.splitlines() if line.strip()
        ]
    else:
        decision_lines = ["FALLBACK — sin nodo de conclusión disponible", result.rationale]

    module_reports = {
        "QUANT ANALYST": quant_lines,
        "ENTORNO · SUPPLY + GEOPOLÍTICO": entorno_lines,
        "RESUMEN DE DECISIÓN": decision_lines,
    }
    return {
        "ticker": symbol,
        "company_name": company.name or symbol,
        "sector": company.sector or "",
        "sic": company.sic or "",
        "exchange": company.exchange or "",
        "verdict": result.verdict,
        "rationale": result.rationale,
        "duration_ms": row.duration_ms if row is not None else duration_ms,
        "verdict_pk": str(row.pk) if row is not None else None,
        "model": (row.model if row else None) or result.model or "",
        "estimated_cost": (
            float(row.estimated_cost)
            if row is not None and row.estimated_cost is not None
            else None
        ),
        "modules": [
            {"codename": codename, "role": role, "lines": module_reports[role]}
            for codename, role in MAGI_MODULES
        ],
    }
