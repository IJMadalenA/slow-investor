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
    same, same_invalidated = _same_ticker_lines(company)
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
    # REGLA solo con INVALIDADA PROPIO (flag estructurado, no substring): su
    # texto scopea "este ticker" — una lección cross-ticker no lo dispara.
    if same_invalidated:
        lines.append(_REGULA)
    return "\n".join(lines)


def _alpha_text(alpha_pct: float | None) -> str:
    return f"alpha {alpha_pct:+.1f}%" if alpha_pct is not None else "alpha s/dato"


def _clean(text: str) -> str:
    """Colapsa saltos/tabs: el bloque es estructurado por líneas y el texto
    re-inyectado (rationale previo del CIO) no puede romperlo ni contrabandear
    líneas falsas (superficie de inyección de prompt almacenada)."""
    return " ".join(text.split())


def _same_ticker_lines(company: Company) -> tuple[list[str], bool]:
    rows = (
        TribunalVerdict.objects.select_related("outcome")
        .filter(company=company)
        .exclude(verdict="UNPARSEABLE")
        .exclude(source__in=EXCLUDED_SOURCES)
        .exclude(source__startswith="experiment:")
        .order_by("-created_at")[:PAST_SAME]
    )
    lines: list[str] = []
    invalidated = False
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
            f"Rationale: {_clean(row.rationale)[:_RATIONALE_CHARS]}"
        )
        invalidated = invalidated or state == VerdictOutcome.ThesisState.INVALIDADA
    return lines, invalidated


def _cross_ticker_lines(company: Company) -> list[str]:
    # Ventana de 20: una terminal más vieja que las 20 más recientes se
    # vuelve invisible — la memoria es pista, no registro completo.
    rows = list(
        ThesisTransition.objects.select_related("outcome__verdict__company")
        .filter(to_state__in=_TERMINAL_STATES)
        .exclude(outcome__verdict__company=company)
        .exclude(outcome__verdict__source__startswith="experiment:")
        .order_by("-created_at")[:RECENT_TRANSITIONS]
    )
    picked: dict[str, ThesisTransition] = {}
    for row in rows:
        ticker = row.outcome.verdict.company.ticker
        # ponytail: una lección por ticker (la terminal más reciente); dedupe
        # por (ticker, to_state) si una INVALIDADA vieja debe sobrevivir a una
        # CUMPLIDA nueva del mismo emisor.
        picked.setdefault(ticker, row)
    ordered = sorted(picked.values(), key=lambda t: _PRIORITY[t.to_state])
    lines: list[str] = []
    for row in ordered[:PAST_CROSS]:
        verdict = row.outcome.verdict
        lines.append(
            f"- {verdict.company.ticker} {verdict.verdict} {row.to_state} "
            f"({_alpha_text(row.outcome.alpha_pct)}): {_clean(row.reason)[:_REASON_CHARS]}"
        )
    return lines
