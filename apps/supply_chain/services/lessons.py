"""Memoria del comité (Fase 74): lecciones deterministas para los prompts.

Patrón TradingAgents (inyección de decisiones pasadas al decisor), versión
determinista sin Reflector LLM: thesis_state + alpha + reason de
ThesisTransition ya son la lección. Calibraciones (source=calibrate) y
veredictos UNPARSEABLE quedan fuera: no son juicios reales del comité.
"""

from __future__ import annotations

from django.utils import timezone

from apps.filings.models import Company
from apps.supply_chain.models import ThesisTransition, TribunalVerdict, VerdictOutcome

PAST_SAME = 3
PAST_CROSS = 2
EXCLUDED_SOURCES = {"calibrate"}
RECENT_TRANSITIONS = 20
_TERMINAL_STATES = ("INVALIDADA", "CUMPLIDA", "VENCIDA")
_PRIORITY = {state: i for i, state in enumerate(_TERMINAL_STATES)}
_RATIONALE_CHARS = 200
_REASON_CHARS = 150
_REGULA = (
    "REGLA: ante una tesis INVALIDADA previa en este ticker, el RATIONALE "
    "debe justificar explícitamente qué ha cambiado para sostener un BUY hoy."
)


def past_lessons(ticker: str) -> str:
    """Bloque MEMORIA DEL COMITÉ para los prompts de Devil y CIO.

    "" cuando no hay historial: cero tokens extra en tickers vírgenes.
    Se computa antes de registrar el veredicto nuevo → sin auto-contaminación.
    """
    company = Company.objects.filter(ticker=ticker.upper()).first()
    if company is None:
        return ""
    same = _same_ticker_lines(company)
    cross = _cross_ticker_lines(company)
    if not same and not cross:
        return ""
    lines = ["MEMORIA DEL COMITÉ (verificados):"]
    if same:
        lines.append(f"Tesis previas sobre {ticker.upper()}:")
        lines.extend(same)
    if cross:
        lines.append("Lecciones de otros tickers:")
        lines.extend(cross)
    if any("INVALIDADA" in line for line in same + cross):
        lines.append(_REGULA)
    return "\n".join(lines)


def _alpha_text(alpha_pct: float | None) -> str:
    return f"alpha {alpha_pct:+.1f}%" if alpha_pct is not None else "alpha s/dato"


def _same_ticker_lines(company: Company) -> list[str]:
    rows = (
        TribunalVerdict.objects.select_related("outcome")
        .filter(company=company)
        .exclude(verdict="UNPARSEABLE")
        .exclude(source__in=EXCLUDED_SOURCES)[:PAST_SAME]
    )
    lines: list[str] = []
    for row in rows:
        try:
            outcome = row.outcome  # ty: ignore[unresolved-attribute]
        except VerdictOutcome.DoesNotExist:
            outcome = None
        state = outcome.thesis_state if outcome else VerdictOutcome.ThesisState.VIGENTE
        alpha = outcome.alpha_pct if outcome else None
        day = timezone.localtime(row.created_at).date().isoformat()
        lines.append(
            f"- [{day}] {row.verdict} | {state} | {_alpha_text(alpha)} | "
            f"Rationale: {row.rationale[:_RATIONALE_CHARS]}"
        )
    return lines


def _cross_ticker_lines(company: Company) -> list[str]:
    rows = list(
        ThesisTransition.objects.select_related("outcome__verdict__company")
        .filter(to_state__in=_TERMINAL_STATES)
        .exclude(outcome__verdict__company=company)
        .order_by("-created_at")[:RECENT_TRANSITIONS]
    )
    picked: dict[str, ThesisTransition] = {}
    for row in rows:
        ticker = row.outcome.verdict.company.ticker
        picked.setdefault(ticker, row)
    ordered = sorted(picked.values(), key=lambda t: _PRIORITY[t.to_state])
    lines: list[str] = []
    for row in ordered[:PAST_CROSS]:
        verdict = row.outcome.verdict
        lines.append(
            f"- {verdict.company.ticker} {verdict.verdict} {row.to_state} "
            f"({_alpha_text(row.outcome.alpha_pct)}): {row.reason[:_REASON_CHARS]}"
        )
    return lines
