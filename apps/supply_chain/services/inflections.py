"""Prudencia operativa (Fase 57, Bloque B): inflexiones fundamentales en XBRL.

Evaluar reversiones a los tres días es ruido; hacerlo sobre statements es
estrategia. Este módulo vigila dos giros teleológicos y SOLO PROPONE — la
soberanía de la decisión es del operador, jamás muta prompts ni umbrales:

    CONSIDER_TRIM_OR_SELL  — techo operativo de un BUY (privatio boni incipiens):
                             margen contrayéndose 2 periodos o inventario
                             acumulándose con demanda desacelerando.
    RE_EVALUATE_TRIBUNAL   — recuperación fundamental de un SELL antiguo: balance
                             saneado, margen expandiéndose e ingresos acelerando.

Idempotencia por huella causal (SystemEvent.dedup_key): condiciones idénticas
jamás re-proponen, sea cual sea la cadencia del monitor.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import timedelta
from typing import Any

from django.db import IntegrityError
from django.utils import timezone

from apps.supply_chain.services.tribunal import BUY_LEVELS, SELL_LEVELS

logger = logging.getLogger(__name__)

# Umbrales firmados (Fase 57-B): corrupción incipiente y recuperación material.
MARGIN_CONTRACTION_PP = 1.5  # caída acumulada del margen bruto en 2 periodos
INVENTORY_JUMP = 0.20  # acumulación de inventario YoY
MARGIN_RECOVERY_PP = 2.0  # expansión del margen bruto en el último periodo
DEBT_STABLE_MAX = 1.0  # D/E saneado para considerar la reversión
SELL_AGE_DAYS = 90  # un SELL reciente no se re-examina

ACTIONS = {
    "TRIM": "CONSIDER_TRIM_OR_SELL",
    "REEVAL": "RE_EVALUATE_TRIBUNAL",
}


def _div(numerator: Any, denominator: Any) -> float | None:
    if not isinstance(numerator, (int, float)) or not isinstance(denominator, (int, float)):
        return None
    if float(denominator) == 0:
        return None
    return float(numerator) / float(denominator)


def _coarsen(value: Any) -> Any:
    """Tolera ruido de medición en la huella: floats a 1 decimal, recursivo.

    Un ratio de inventario que pasa de 1.12 a 1.11 (re-ingesta de SEC) es la
    MISMA condición causal, no una nueva. La medición exacta queda en el
    payload del evento; la huella solo distingue cambios materiales.
    """
    if isinstance(value, float):
        return round(value, 1)
    if isinstance(value, dict):
        return {k: _coarsen(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_coarsen(v) for v in value]
    return value


def _fingerprint(signals: dict[str, Any]) -> str:
    """Hash estable de las condiciones (coarsenadas): mismo mundo, misma huella."""
    canonical = json.dumps(_coarsen(signals), sort_keys=True, default=str)
    return hashlib.sha1(canonical.encode()).hexdigest()[:12]


def emit_proposal(
    company: Any,
    action: str,
    reason: str,
    signals: dict[str, Any],
    *,
    group: str = "INFLECTION",
    entity: str | None = None,
) -> bool:
    """Emite SystemEvent(PROPOSAL) si la huella causal es nueva. False si ya existía.

    company puede ser None (propuestas sistémicas como el scorecard): el
    identificador sale de entity y la FK queda nula (SET_NULL es su hogar).
    """
    from apps.core.models import SystemEvent

    ticker = company.ticker if company is not None else (entity or "sistema")
    fingerprint = _fingerprint(signals)
    dedup_key = f"{group}:{entity or ticker}:{action}:{fingerprint}"
    if SystemEvent.objects.filter(kind=SystemEvent.Kind.PROPOSAL, dedup_key=dedup_key).exists():
        return False
    try:
        SystemEvent.objects.create(
            company=company,
            kind=SystemEvent.Kind.PROPOSAL,
            message=f"{ticker}: {action} — {reason}",
            payload={"type": group, "action": action, "signals": signals},
            dedup_key=dedup_key,
        )
    except IntegrityError:
        # Carrera check-then-create: otro proceso la emitió entre el exists()
        # y el create. La constraint UNIQUE es la última palabra — el dup no existe.
        logger.info("prudencia: propuesta duplicada por carrera (%s)", dedup_key)
        return False
    return True


def _margin_series(company: Any) -> tuple[list[float], str]:
    """Serie de márgenes brutos: trimestres si hay ≥2, si no FY.

    Granularidad declarada en el segundo elemento: las reglas consumen la
    serie sin saber de dónde viene (10-Q real vs fallback anual).
    M2 (aceptado): con exactamente 2 trimestres la caída es de 1 paso aunque
    la razón diga '2 periodos' — señal 1-paso defendible y honesta; el corpus
    rara vez tiene solo 2 trimestres (o tiene ≥3, o ninguno).
    L2 (aceptado): márgenes y crecimiento pueden caer en granularidades
    distintas para la misma empresa (Q vs FY); cada serie es internamente
    consistente y el OR/AND de las reglas lo tolera.
    """
    from apps.fundamentals.models import Statement

    def _margins(rows: list[Any]) -> list[float]:
        out = []
        for row in rows:
            data = row.data or {}
            margin = _div(data.get("total_gross_profit"), data.get("total_revenue"))
            if margin is not None:
                out.append(margin)
        return out

    quarters = Statement.objects.filter(
        company=company,
        statement_type="income",
        fiscal_period__in=("Q1", "Q2", "Q3", "Q4"),
    ).order_by("period_end")
    margins = _margins(list(quarters))
    if len(margins) >= 2:
        return margins, "quarter"
    annuals = Statement.objects.filter(
        company=company, statement_type="income", fiscal_period="FY"
    ).order_by("period_end")
    return _margins(list(annuals)[-2:]), "FY"


def _growth_series(company: Any) -> tuple[list[float], str]:
    """Serie de crecimiento por periodo: secuencial en trimestres, YoY en FY.

    La comparación de aceleración/desaceleración es consistente en ambas
    granularidades (último periodo vs anterior). FY sí es YoY real.
    ponytail: YoY trimestral estricto exigiría 6 quarters para 2 puntos —
    con el corpus actual es inalcanzable; la secuencial es el momentum
    disponible y honesto.
    """
    from apps.fundamentals.models import Statement

    quarters = list(
        Statement.objects.filter(
            company=company,
            statement_type="income",
            fiscal_period__in=("Q1", "Q2", "Q3", "Q4"),
        ).order_by("period_end")
    )
    if len(quarters) >= 5:
        rows = quarters
        gran = "quarter"
    else:
        rows = list(
            Statement.objects.filter(
                company=company, statement_type="income", fiscal_period="FY"
            ).order_by("period_end")
        )
        gran = "FY"
    revenues = [(row.data or {}).get("total_revenue") for row in rows]
    growths: list[float] = []
    for rev_t, rev_prev in zip(revenues[1:], revenues, strict=False):
        # Guarda por-par: la resta ocurre antes de _div, que no alcanza a
        # proteger; un None en CUALQUIER lado anula el par (semántica de
        # periodos consecutivos, jamás se paresan periodos saltados).
        g = (
            _div(rev_t - rev_prev, rev_prev)
            if isinstance(rev_t, (int, float)) and isinstance(rev_prev, (int, float))
            else None
        )
        if g is not None:
            growths.append(g)
    return growths, gran


def _yoy_inventory(company: Any) -> float | None:
    """Inventario más reciente vs el statement de hace ~1 año (o el FY previo)."""
    from apps.fundamentals.models import Statement

    balances = list(
        Statement.objects.filter(company=company, statement_type="balance").order_by("-period_end")
    )
    if len(balances) < 2:
        return None
    latest = balances[0]
    inv_now = (latest.data or {}).get("net_inventory")
    prior = next(
        (b for b in balances[1:] if b.period_end <= latest.period_end - timedelta(days=350)),
        None,
    )
    if prior is None:
        return None
    inv_prior = (prior.data or {}).get("net_inventory")
    ratio = _div(inv_now, inv_prior)
    if ratio is None:
        return None
    return round(ratio - 1, 3)


def _debt_to_equity(company: Any) -> float | None:
    from apps.fundamentals.models import Statement

    balance = (
        Statement.objects.filter(company=company, statement_type="balance", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    ) or Statement.objects.filter(company=company, statement_type="balance").order_by(
        "-period_end"
    ).first()
    if balance is None:
        return None
    data = balance.data or {}
    return _div(data.get("total_liabilities"), data.get("total_equity"))


def _buy_watch_companies() -> list[Any]:
    """Empresas con último veredicto BUY o posición ACTIVE en cartera.

    L1 (aceptado): 1 query por empresa para el último veredicto — patrón N+1
    consagrado en margin_watch; a la escala del corpus (decenas) es despreciable.
    ponytail: si el universo pasa de ~500 vigilados, una subconsulta de
    latest-verdict por ventana la elimina.
    """
    from apps.filings.models import Company
    from apps.portfolio.models import Position
    from apps.supply_chain.models import TribunalVerdict

    watched: dict[int, Any] = {}
    for company in Company.objects.filter(tribunal_verdicts__isnull=False).distinct():
        latest = (
            TribunalVerdict.objects.filter(company=company)
            .exclude(source__startswith="experiment:")
            .first()
        )
        if latest is not None and latest.verdict in BUY_LEVELS:
            watched[company.id] = company
    for position in Position.objects.filter(status=Position.Status.ACTIVE).select_related(
        "company"
    ):
        watched[position.company.id] = position.company
    return [watched[cid] for cid in sorted(watched)]


def _sell_watch_companies() -> list[Any]:
    """Empresas con último veredicto SELL/WEAK_SELL/TOXIC de más de 90 días."""
    from apps.filings.models import Company
    from apps.supply_chain.models import TribunalVerdict

    cutoff = timezone.now() - timedelta(days=SELL_AGE_DAYS)
    watched: list[Any] = []
    for company in Company.objects.filter(tribunal_verdicts__isnull=False).distinct():
        latest = (
            TribunalVerdict.objects.filter(company=company)
            .exclude(source__startswith="experiment:")
            .first()
        )
        if latest is not None and latest.verdict in SELL_LEVELS and latest.created_at < cutoff:
            watched.append(company)
    return watched


def _ensure_quarterly_statements(tickers: list[str]) -> None:
    """Ingesta trimestral acotada (income + balance) para el set vigilado.

    Nunca lanza. El fallback FY es automático: si la red falla o no hay
    trimestres, las reglas corren sobre datos anuales con los mismos
    umbrales (señal más gruesa, jamás falsa). El balance trimestral alimenta
    `_yoy_inventory` y `_debt_to_equity` cuando llegue a existir en el corpus.
    ponytail: sin cola ni reintentos — el monitor quincenal lo re-intenta de sobra.
    """
    from apps.fundamentals.services.statements import ingest_statements

    for ticker in tickers:
        for statement_type in ("income", "balance"):
            try:
                ingest_statements(ticker, statement_type, period="quarter")
                time.sleep(0.2)  # cortesía SEC
            except Exception:
                logger.warning(
                    "prudencia: trimestres %s de %s no disponibles", statement_type, ticker
                )


def _ceiling_signal(company: Any) -> dict[str, Any] | None:
    """Techo operativo de un BUY: margen en contracción O inventario inflado."""
    margins, gran = _margin_series(company)
    margin_drop_pp: float | None = None
    if gran == "quarter" and len(margins) >= 3:
        margin_drop_pp = round((margins[-1] - margins[-3]) * 100, 2)
    elif len(margins) >= 2:
        margin_drop_pp = round((margins[-1] - margins[-2]) * 100, 2)
    margin_collapsing = margin_drop_pp is not None and margin_drop_pp <= -MARGIN_CONTRACTION_PP

    inv_yoy = _yoy_inventory(company)
    growths, _ = _growth_series(company)
    decelerating = len(growths) >= 2 and growths[-1] < growths[-2]
    inventory_bloating = inv_yoy is not None and inv_yoy >= INVENTORY_JUMP and decelerating

    if not (margin_collapsing or inventory_bloating):
        return None
    signals = {
        "granularity": gran,
        "margin_drop_pp": margin_drop_pp,
        "inventory_yoy": inv_yoy,
        "growth_series": [round(g, 3) for g in growths[-3:]],
    }
    if margin_collapsing:
        reason = f"margen bruto {margin_drop_pp:+.1f}pp en 2 periodos ({gran}): techo operativo"
    else:
        reason = f"inventario {inv_yoy:+.0%} YoY con ingresos desacelerando: acumulación sin venta"
    return {"signals": signals, "reason": reason}


def _reversal_signal(company: Any) -> dict[str, Any] | None:
    """Giro alcista de un SELL antiguo: D/E < 1 Y margen +2pp Y ingresos acelerando."""
    de = _debt_to_equity(company)
    margins, gran = _margin_series(company)
    margin_expand_pp: float | None = None
    if len(margins) >= 2:
        margin_expand_pp = round((margins[-1] - margins[-2]) * 100, 2)
    growths, _ = _growth_series(company)
    accelerating = len(growths) >= 2 and growths[-1] > growths[-2]

    debt_ok = de is not None and de < DEBT_STABLE_MAX
    margin_ok = margin_expand_pp is not None and margin_expand_pp >= MARGIN_RECOVERY_PP

    if debt_ok and margin_ok and accelerating:
        signals = {
            "granularity": gran,
            "debt_to_equity": round(de, 2) if de is not None else None,
            "margin_expansion_pp": margin_expand_pp,
            "growth_series": [round(g, 3) for g in growths[-3:]],
        }
        return {
            "signals": signals,
            "reason": (
                f"recuperación fundamental ({gran}): D/E {de:.2f}, margen "
                f"{margin_expand_pp:+.1f}pp, ingresos acelerando — re-evaluar"
            ),
        }
    return None


def scan_fundamental_inflections(*, ingest_quarters: bool = True) -> list[dict[str, Any]]:
    """Audita los dos giros sobre el set vigilado. Devuelve SOLO propuestas nuevas."""
    buy_companies = _buy_watch_companies()
    sell_companies = _sell_watch_companies()
    if ingest_quarters and buy_companies:
        _ensure_quarterly_statements([c.ticker for c in buy_companies])

    proposals: list[dict[str, Any]] = []
    for company in buy_companies:
        signal = _ceiling_signal(company)
        if signal is None:
            continue
        created = emit_proposal(company, ACTIONS["TRIM"], signal["reason"], signal["signals"])
        if created:
            proposals.append({"ticker": company.ticker, "action": ACTIONS["TRIM"], **signal})
    for company in sell_companies:
        signal = _reversal_signal(company)
        if signal is None:
            continue
        created = emit_proposal(company, ACTIONS["REEVAL"], signal["reason"], signal["signals"])
        if created:
            proposals.append({"ticker": company.ticker, "action": ACTIONS["REEVAL"], **signal})
    return proposals


def run_prudence_monitor() -> dict[str, Any]:
    """Vía única CLI/n8n: inflexiones + salud del scorecard → Telegram.

    Silencio absoluto si nada cruza. Las propuestas son registradas y
    propuestas — la soberanía de la decisión es del operador.
    """
    from apps.core.services.alerts import send_telegram_alert
    from apps.supply_chain.services.scorecard_guard import audit_scorecard_health

    inflections = scan_fundamental_inflections()
    accuracy = audit_scorecard_health()

    lines = [f"💡 {p['ticker']}: {p['action']} — {p['reason']}" for p in inflections]
    lines.extend(p["text"] for p in accuracy)
    message = ""
    if lines:
        message = f"🧭 PRUDENCIA — {len(lines)} propuesta(s)\n" + "\n".join(lines)
    alerted = bool(message) and send_telegram_alert(message)
    return {
        "inflections": inflections,
        "scorecard": accuracy,
        "message": message,
        "alerted": alerted,
    }
