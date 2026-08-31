"""Backtest causal de tesis (Fase 57, Bloque A): epistemología del veredicto.

El hit-rate binario es una reducción mecanicista. Una tesis tiene un ciclo de
vida teleológico y este módulo lo juzga comparando el snapshot fundamental
existente al emitir el veredicto contra la realidad presente (statements XBRL):

    INVALIDADA — corrupción empírica de las premisas (privatio boni).
    CUMPLIDA   — el precio cruza el fair_value: convergencia con el valor.
    VENCIDA    — horizonte superado con premisas intactas: irracionalidad
                 temporal del mercado (privación de la racionalidad, no fallo
                 del modelo).

Umbrales firmados por el operador como constantes inmutables. Sin datos para
una regla, la regla se salta: jamás se penaliza por ausencia de información.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from apps.core.models import SystemEvent
from apps.fundamentals.models import Statement
from apps.supply_chain.models import ThesisTransition, TribunalVerdict, VerdictOutcome
from apps.supply_chain.services.tribunal import BUY_LEVELS, SELL_LEVELS

# Umbrales firmados por el operador (Fase 57): corrupción material de premisas.
MARGIN_DROP_PP = 3.0  # margen bruto cae >= 3 puntos porcentuales
DEBT_INCREASE = 0.5  # D/E sube >= +0.5 absolutos
DEBT_RED_LINE = 1.5  # o el apalancamiento cruza la línea roja
REVENUE_CONTRACTION = 0.05  # ingresos caen >= 5% YoY
INVENTORY_JUMP = 0.30  # inventario acumulado >= +30%
DOUBLING_UPSIDE_MIN = 25.0  # prudencia: solo se propone doblar con asimetría salvaje


def _div(numerator: Any, denominator: Any) -> float | None:
    if not isinstance(numerator, (int, float)) or not isinstance(denominator, (int, float)):
        return None
    if float(denominator) == 0:
        return None
    return float(numerator) / float(denominator)


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def premise_snapshot(company_id: Any, as_of: date) -> dict[str, Any] | None:
    """Métricas fundamentales del último FY con period_end <= as_of.

    Reconstrucción retroactiva determinística: los statements son inmutables y
    datados, así que el snapshot del día del veredicto se recalcula sin
    backfill. None si no hay statement de ingresos previo a la fecha.
    """
    statements = Statement.objects.filter(
        company_id=company_id, fiscal_period="FY", period_end__lte=as_of
    )
    incomes = list(statements.filter(statement_type="income").order_by("-period_end")[:2])
    if not incomes:
        return None
    data = incomes[0].data or {}
    prev_data = (incomes[1].data or {}) if len(incomes) > 1 else {}
    balance = (
        statements.filter(statement_type="balance")
        .order_by("-period_end")
        .values_list("data", flat=True)
        .first()
    ) or {}
    revenue, prev_revenue = data.get("total_revenue"), prev_data.get("total_revenue")
    return {
        "as_of": as_of.isoformat(),
        "gross_margin": _div(data.get("total_gross_profit"), revenue),
        "debt_to_equity": _div(balance.get("total_liabilities"), balance.get("total_equity")),
        # Solo con ingresos presentes en AMBOS periodos: un campo ausente no es
        # una contracción del 100% (ausencia ≠ corrupción).
        "revenue_growth": _div(revenue - prev_revenue, prev_revenue)
        if revenue is not None and prev_revenue is not None
        else None,
        "net_inventory": _num(balance.get("net_inventory")),
    }


def deterioration(before: dict[str, Any], after: dict[str, Any], company: Any = None) -> list[str]:
    """Reglas de INVALIDADA firmadas. Devuelve la lista de corrupciones (vacía = intactas).

    Las reglas de apalancamiento no aplican a SIC financiero: en banca los
    depósitos son pasivos y el D/E es estructuralmente ajeno al sector
    (misma categoría que fair_value: Altman Z y D/E no aplican).
    """
    from apps.fundamentals.services.scoring import is_financial_sic

    financial = company is not None and is_financial_sic(company.sic or "")
    violations: list[str] = []

    margin_before, margin_after = before.get("gross_margin"), after.get("gross_margin")
    if margin_before is not None and margin_after is not None:
        drop_pp = (margin_before - margin_after) * 100
        if drop_pp >= MARGIN_DROP_PP:
            violations.append(f"margen bruto {drop_pp:+.1f}pp")

    debt_before, debt_after = before.get("debt_to_equity"), after.get("debt_to_equity")
    if not financial and debt_before is not None and debt_after is not None:
        if debt_after - debt_before >= DEBT_INCREASE:
            violations.append(
                f"D/E {debt_before:.2f}→{debt_after:.2f} (Δ{debt_after - debt_before:+.2f})"
            )
        if debt_after > DEBT_RED_LINE:
            violations.append(f"D/E cruza línea roja ({debt_after:.2f} > {DEBT_RED_LINE})")

    growth_after = after.get("revenue_growth")
    if growth_after is not None and growth_after <= -REVENUE_CONTRACTION:
        violations.append(f"ingresos {growth_after * 100:+.1f}% YoY")

    inv_before, inv_after = before.get("net_inventory"), after.get("net_inventory")
    if (
        inv_before is not None
        and inv_after is not None
        and inv_before > 0
        and inv_after / inv_before >= 1 + INVENTORY_JUMP
    ):
        violations.append(
            f"inventario {inv_before:.0f}→{inv_after:.0f} "
            f"(+{(inv_after / inv_before - 1) * 100:.0f}%)"
        )
    return violations


def fair_upside(ticker: str) -> dict[str, Any] | None:
    """Ancla vigente del ticker. None si no hay ancla computable."""
    from apps.market.services.fair_value import fair_value

    try:
        anchor = fair_value(ticker)
    except ValueError:
        return None
    if anchor.get("upside_pct") is None:
        return None
    return anchor


def _classify(
    outcome: VerdictOutcome, verdict: TribunalVerdict, before: dict[str, Any], after: dict[str, Any]
) -> tuple[str, str, dict[str, Any]]:
    """Estado teleológico de la tesis. Devuelve (estado, razón, evidencia)."""
    ticker = verdict.company.ticker
    violations = deterioration(before, after, verdict.company)
    if verdict.verdict in BUY_LEVELS and violations:
        return (
            "INVALIDADA",
            "corrupción de premisas: " + "; ".join(violations),
            {
                "violations": violations,
                "before": before,
                "after": after,
            },
        )

    if verdict.verdict in SELL_LEVELS:
        # La tesis de venta no se invalida por deterioro del negocio (lo
        # confirma): se cumple si el mercado purgó la sobrevaloración.
        # L1 (aceptado): outcomes UNMEASURABLE sin alpha quedan VIGENTE para
        # siempre y se re-escanean a diario — skip barato, sin acción.
        if outcome.status == VerdictOutcome.Status.MATURED and outcome.alpha_pct is not None:
            if float(outcome.alpha_pct) <= 0:
                return (
                    "CUMPLIDA",
                    "la sobrevaloración se purgó (alpha<=0)",
                    {"alpha_pct": float(outcome.alpha_pct)},
                )
            return (
                "VENCIDA",
                "premisas intactas y el mercado siguió pagando (irracionalidad)",
                {"alpha_pct": float(outcome.alpha_pct)},
            )
        return VerdictOutcome.ThesisState.VIGENTE, "dentro del horizonte", {}

    anchor = fair_upside(ticker)
    # Doctrina U-1: la convergencia (CUMPLIDA) se juzga SOLO al vencimiento
    # del horizonte. Una tesis que nace con el precio sobre el ancla no ha
    # cruzado nada — permanece VIGENTE y el rechazo por precio es de la capa
    # táctica (falta de margen de seguridad), jamás de la causal.
    if outcome.status == VerdictOutcome.Status.MATURED:
        if anchor is not None and float(anchor["upside_pct"]) <= 0:
            return (
                "CUMPLIDA",
                "el precio cruza el fair_value (ancla vigente)",
                {
                    "upside_pct": float(anchor["upside_pct"]),
                    "price": anchor.get("price"),
                    "fair_price": anchor.get("fair_price"),
                },
            )
        return (
            "VENCIDA",
            "horizonte superado con premisas intactas",
            {"upside_pct": float(anchor["upside_pct"]) if anchor else None},
        )
    return VerdictOutcome.ThesisState.VIGENTE, "dentro del horizonte", {}


TERMINAL_STATES = {"CUMPLIDA", "INVALIDADA"}


def _transition(outcome: VerdictOutcome, state: str, reason: str, evidence: dict[str, Any]) -> bool:
    """Persiste el salto (append-only + SystemEvent). False si no hay cambio o es terminal.

    Fase A (A-3): el estado se re-lee bajo SELECT FOR UPDATE dentro de la
    transacción. Sin el lock, dos monitores concurrentes leen el mismo estado
    no-terminal y persisten transiciones contradictorias (historia rota en una
    máquina append-only).
    """
    with transaction.atomic():
        locked = VerdictOutcome.objects.select_for_update().get(pk=outcome.pk)
        if state == locked.thesis_state or locked.thesis_state in TERMINAL_STATES:
            return False
        ThesisTransition.objects.create(
            outcome=locked,
            from_state=locked.thesis_state,
            to_state=state,
            reason=reason,
            evidence=evidence,
        )
        locked.thesis_state = state
        locked.save(update_fields=["thesis_state", "updated_at"])
        SystemEvent.objects.create(
            company=locked.verdict.company,
            kind=SystemEvent.Kind.THESIS,
            message=(
                f"{locked.verdict.company.ticker} {locked.verdict.verdict}: {state} — {reason}"
            ),
            payload={"to_state": state, **evidence},
        )
    outcome.thesis_state = locked.thesis_state
    return True


def causal_outcomes() -> QuerySet[VerdictOutcome]:
    """Outcomes a juzgar: terminal solo si ya cerró su ciclo causal."""
    return (
        VerdictOutcome.objects.exclude(thesis_state__in=TERMINAL_STATES)
        .select_related("verdict", "verdict__company")
        .order_by("created_at")
    )


def run_causal_backtest() -> dict[str, Any]:
    """Juzga las tesis vigentes y registra las transiciones del día.

    Nunca lanza por datos sucios: un ticker sin statements o sin ancla se
    salta (queda como está). Devuelve transiciones y propuestas para el
    reporte diario de Telegram. L5 (aceptado): una excepción dura (DB caída)
    propagaría y tumbaría el scoring diario completo — la suciedad de datos
    está blindada; el fallo de infraestructura tumba el WF entero igualmente.
    """
    today = timezone.localtime().date()
    transitions: list[dict[str, Any]] = []
    proposals: list[dict[str, Any]] = []
    skipped_no_data = 0
    for outcome in causal_outcomes():
        verdict = outcome.verdict
        ticker = verdict.company.ticker
        # L2 (aceptado): created_at es UTC-aware y .date() puede desfasar un día
        # frente a localtime cerca de medianoche — irrelevante a granularidad FY.
        before = outcome.premise_snapshot
        if before is None:
            before = premise_snapshot(verdict.company_id, verdict.created_at.date())
            if before is None:
                skipped_no_data += 1
                continue
            outcome.premise_snapshot = before
            outcome.save(update_fields=["premise_snapshot", "updated_at"])
        after = premise_snapshot(verdict.company_id, today)
        if after is None:
            skipped_no_data += 1
            continue
        state, reason, evidence = _classify(outcome, verdict, before, after)
        if state == VerdictOutcome.ThesisState.VIGENTE:
            continue
        if not _transition(outcome, state, reason, evidence):
            continue
        transitions.append(
            {"ticker": ticker, "verdict": verdict.verdict, "to_state": state, "reason": reason}
        )
        # Propuesta one-shot: solo al transicionar a VENCIDA (anti-spam). Si el
        # operador la pierde, persiste en SystemEvent y en el admin. El upside
        # se reutiliza del evidence del _classify: una sola lectura del ancla.
        if state == "VENCIDA" and verdict.verdict in BUY_LEVELS:
            upside = evidence.get("upside_pct")
            if upside is not None and upside >= DOUBLING_UPSIDE_MIN:
                proposal = (
                    f"💡 PROPUESTA · doblar posición en {ticker}: tesis VENCIDA con premisas "
                    f"intactas y asimetría persistente (upside {upside:+.1f}% vs ancla). "
                    "Decisión del operador."
                )
                proposals.append({"ticker": ticker, "upside_pct": upside, "text": proposal})
                SystemEvent.objects.create(
                    company=verdict.company,
                    kind=SystemEvent.Kind.PROPOSAL,
                    message=f"Doblar posición en {ticker}: VENCIDA + upside {upside:+.1f}%",
                    payload={"upside_pct": upside, "thesis_state": state},
                )
    return {"transitions": transitions, "proposals": proposals, "skipped_no_data": skipped_no_data}


def causal_text(result: dict[str, Any]) -> str:
    """Bloque Telegram del backtest causal. Vacío si nada cambió."""
    transitions = result.get("transitions") or []
    proposals = result.get("proposals") or []
    if not transitions and not proposals:
        return ""
    icon = {"CUMPLIDA": "📗", "INVALIDADA": "📕", "VENCIDA": "🕰"}
    lines = [f"🧠 BACKTEST CAUSAL — {len(transitions)} transición(es)"]
    for t in transitions[:10]:
        lines.append(
            f"{icon.get(t['to_state'], '•')} {t['ticker']} {t['verdict']}"
            f" → {t['to_state']}: {t['reason']}"
        )
    lines.extend(p["text"] for p in proposals[:5])
    return "\n".join(lines)
