"""Motor de ejecución táctica (Fase 58): del veredicto a la póliza Risk-First.

Orquestador delgado: compone medición (ATR), matemática pura (sizing) y
anclas existentes (fair_value, cap por nivel) para materializar veredictos
BUY vigentes en especificaciones de orden LIMIT + OCO. Jamás altera la tesis:
si la epistemología (Fase 57) invalida la premisa, el blueprint muere (STALE).
"""

from __future__ import annotations

import hashlib
import json
import logging
from decimal import ROUND_DOWN, Decimal
from typing import Any

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.utils import timezone as dj_timezone

from apps.broker import events
from apps.broker.alpaca_service import AlpacaService, status_str
from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.market.services.fair_value import fair_value as fair_value_fn
from apps.market.services.prices import latest_price
from apps.portfolio.models import Position
from apps.portfolio.services.proposal import ADD_AGGREGATE_MULT, level_cap_pct
from apps.supply_chain.models import VerdictOutcome
from apps.supply_chain.services.tribunal import BUY_LEVELS
from apps.tactics.models import TradeBlueprint
from apps.tactics.services import atr as atr_svc
from apps.tactics.services import sizing as sizing_svc
from apps.tactics.services.sizing import (
    ATR_MULTIPLE,
    ATR_PERIOD,
    ENTRY_DIP_ATR,
)

_DEAD_BLUEPRINT_ORDER_STATUS = (
    TradeBlueprint.OrderStatus.CANCELLED,
    TradeBlueprint.OrderStatus.REJECTED,
)

logger = logging.getLogger(__name__)


def equity_base() -> tuple[Decimal, str]:
    """Equity operable: capital real (nominal) primero, cartera como fallback.

    Fase 73: con cuenta real (Alpaca paper $100K), el nominal MANDA — la
    cartera registrada solo refleja posiciones, jamás el cash de la cuenta.
    La cartera valorada a último cierre queda como fallback para entornos
    sin nominal configurado. Devuelve (equity, fuente).
    """
    nominal = Decimal(str(getattr(settings, "TACTICAL_NOMINAL_EQUITY", 0)))
    if nominal > 0:
        return nominal, "nominal"
    total = 0.0
    for position in Position.objects.filter(status=Position.Status.ACTIVE).select_related(
        "company"
    ):
        row = latest_price(position.company.ticker)
        close = (
            float(row.close)
            if row is not None and row.close is not None and row.close > 0
            else float(position.average_buy_price)
        )
        total += float(position.shares) * close
    if total > 0:
        return Decimal(str(round(total, 2))), "cartera"
    return Decimal("0"), "ninguna"


def _momentum_20d(company: Company) -> float | None:
    """Momentum 20 días (%): close_hoy / close_20d_atras - 1, desde el
    precio diario ya ingestado. None si faltan 21 cierres o precio
    degenerado — el bucket 'sin datos' es neutro, jamás inventado."""
    rows = list(
        DailyPrice.objects.filter(company=company, close__isnull=False)
        .order_by("-trade_date")
        .values_list("close", flat=True)[:21]
    )
    if len(rows) < 21 or not rows[20] or rows[20] <= 0:
        return None
    return (float(rows[0]) / float(rows[20]) - 1) * 100


class _HeatAbortError(Exception):
    """Señal interna (Fase A, A-2): el recálculo de heat bajo lock abortó."""


_HEAT_ADVISORY_LOCK = 58000001  # clave estable del lock de presupuesto de cartera


def _lock_portfolio_budget() -> None:
    """Advisory lock transaccional (Fase A, A-2): serializa toda generación.

    El presupuesto de heat es GLOBAL a la cartera: con cero pólizas vivas no
    existe fila que SELECT FOR UPDATE pueda blindar y dos generadores leen el
    mismo heat=0. El advisory lock de Postgres se libera al commit/rollback y
    pone la última palabra del techo en un único punto de serialización.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_HEAT_ADVISORY_LOCK])


def _live_blueprints(for_update: bool = False) -> Any:
    """Pólizas vivas: GENERATED sin order_status muerto (cancelado/rechazado).

    Con for_update=True las filas se blinda con SELECT FOR UPDATE: el lector
    del heat de cartera serialization contra otros generadores (A-2).
    """
    qs = TradeBlueprint.objects.filter(
        # Ronda 5 (B4-3): el heat cuenta el riesgo REAL sin importar la
        # táctica — una RESTING que el broker llena antes del chequeo diario
        # deja de ser ciega al cap desde el primer sync.
        Q(status=TradeBlueprint.Status.GENERATED)
        | Q(order_status=TradeBlueprint.OrderStatus.FILLED, oco_resolved_at__isnull=True)
    ).exclude(order_status__in=_DEAD_BLUEPRINT_ORDER_STATUS)
    return qs.select_for_update() if for_update else qs


def heat_used() -> Decimal:
    """Riesgo abierto total: capital en riesgo de blueprints vivos.

    Vivos = GENERATED con orden viva (intención) + FILLED sin salida
    resuelta (riesgo real, sin importar la táctica — ronda 5). B.2:
    oco_resolved_at no nulo = lote cerrado = riesgo liberado — el decreto
    DRY lo computa desde la forma del blueprint, jamás duplicando
    stop_distance en Position."""
    return sum(
        (
            Decimal(v)
            for v in _live_blueprints()
            .filter(oco_resolved_at__isnull=True)
            .values_list("capital_at_risk", flat=True)
        ),
        Decimal("0"),
    )


class BlueprintError(Exception):
    """Fallo controlado del dossier táctico; mensaje seguro para UI."""


def ensure_blueprint(ticker: str) -> TradeBlueprint | None:
    """Póliza por-ticker del dossier: genera (o devuelve) la del veredicto BUY
    vigente. Misma generate_blueprint (lock, heat, ATR congelado); los
    abortos de la protección del capital devuelven None y quedan auditados.
    """
    symbol = ticker.strip().upper()
    company = Company.objects.filter(ticker=symbol).first()
    if company is None:
        raise BlueprintError(f"ticker no ingerido: {symbol}")
    outcome = (
        VerdictOutcome.objects.filter(
            verdict__company=company,
            verdict__verdict__in=BUY_LEVELS,
            thesis_state=VerdictOutcome.ThesisState.VIGENTE,
        )
        .exclude(verdict__source__startswith="experiment:")
        .select_related("verdict__company")
        .order_by("-created_at")
        .first()
    )
    if outcome is None:
        # U-3: el veredicto más reciente puede carecer de outcome (gap de
        # cadencia: EVALUAR → Blueprint el mismo día, antes del scoring de
        # las 10:00). Creación idempotente; nace VIGENTE. Un outcome ya
        # terminal (CUMPLIDA/INVALIDADA) NO se reabre: se respeta.
        from apps.supply_chain.services.outcomes import ensure_outcome_for_verdict
        from apps.supply_chain.services.verdict_store import latest_verdict

        latest = latest_verdict(symbol)
        if latest is not None and latest.verdict in BUY_LEVELS:
            candidate = ensure_outcome_for_verdict(latest)
            if candidate.thesis_state == VerdictOutcome.ThesisState.VIGENTE:
                outcome = candidate
    if outcome is None:
        raise BlueprintError(f"{symbol}: sin veredicto de compra vigente")
    existing = TradeBlueprint.objects.filter(outcome=outcome).first()
    if existing is not None:
        return existing
    return generate_blueprint(outcome)


def last_abort_reason(ticker: str) -> str | None:
    """Por qué NO hay póliza: el último aborto táctico auditado del ticker."""
    return (
        SystemEvent.objects.filter(
            kind=SystemEvent.Kind.TACTICS,
            company__ticker=ticker.strip().upper(),
            dedup_key__contains=":ABORT:",
        )
        .order_by("-created_at")
        .values_list("message", flat=True)
        .first()
    )


def _fingerprint(parts: dict[str, Any]) -> str:
    """Huella causal coarsenada (±0.1): mismo mundo, mismo dedup_key."""
    canonical = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha1(canonical.encode()).hexdigest()[:12]


def _record_event(suffix: str, company: Company, message: str, parts: dict[str, Any]) -> None:
    """Evento auditable con dedup: el mismo mundo jamás re-alerta."""
    key = f"TACTICS:{company.ticker}:{suffix}:{_fingerprint(parts)}"
    try:
        with transaction.atomic():
            SystemEvent.objects.create(
                kind=SystemEvent.Kind.TACTICS, company=company, dedup_key=key, message=message
            )
    except IntegrityError:
        pass


def _abort(reason: str, company: Company, parts: dict[str, Any]) -> None:
    _record_event("ABORT", company, reason, parts)


_BP_GATE_PCT = Decimal("0.15")  # decreto del operador: 15% del buying power libre

# Piso de precio (auditoría 2026-09-09): bajo $1 es territorio de penny
# stock — ticks de centavo, spreads anchos, no-margenable y el dip de
# 0.5xATR es ruido sub-tick. La doctrina de valor profundo no opera ahí.
TACTICAL_PRICE_FLOOR = Decimal("1.00")


def _company_committed_value(company: Company) -> Decimal:
    """Dinero ya comprometido con la misma empresa (cap agregado Fase auditoría).

    Suma position_value del ticker en tres formas de dinero vivo: reposo
    pendiente de llenar (RESTING/GREATED con orden viva), llenado real
    (FILLED sin salida resuelta) — los lotes cerrados (oco_resolved_at) y
    las ordenes muertas liberaron su dinero y no cuentan. La base son los
    TRADE BLUEPRINTS del motor — jamás el espejo Position del broker:
    evita doble conteo y no depende del ciclo de sync.
    """
    qs = (
        TradeBlueprint.objects.filter(outcome__verdict__company=company)
        .exclude(order_status__in=_DEAD_BLUEPRINT_ORDER_STATUS)
        .filter(
            Q(status=TradeBlueprint.Status.RESTING)
            | Q(status=TradeBlueprint.Status.GENERATED)
            | Q(
                order_status=TradeBlueprint.OrderStatus.FILLED,
                oco_resolved_at__isnull=True,
            )
        )
        .exclude(position_value__isnull=True)
        .values_list("position_value", flat=True)
    )
    return sum((Decimal(v) for v in qs), Decimal("0"))


def _capital_gate(outcome: VerdictOutcome, sizing: Any, ticker: str) -> str | None:
    """Compuerta B (Fase LLM): riesgo de capital crítico → el Juez audita.

    Si la posición exigida supera el 15% del buying power libre de Alpaca,
    el veredicto fundacional se re-dictamina con Kimi K3 (OPENROUTER_MODEL_
    FRONTIER) sobre los informes persistidos del Verdict. El Juez ratifica un
    nivel BUY → se procede. Cualquier otra cosa (SELL/UNCERTAIN/UNPARSEABLE),
    Juez inaccesible o sin informes que auditar → veto con nombre propio:
    no se opera sin segunda instancia. Sin buying power legible → aborto
    fail-safe (la compuerta no puede auditar). Devuelve None para proceder
    o el motivo de aborto.
    """
    from apps.core.services.alerts import send_telegram_alert
    from apps.supply_chain.services import tribunal as tribunal_svc
    from apps.supply_chain.services.lessons import past_lessons
    from apps.supply_chain.services.llm import LLMError

    # Cura M2: el invariante del SizingResult (abort_reason None ⇒ position_value
    # seteado) se impone aquí — una salida silenciosa jamás salta la compuerta.
    assert sizing.position_value is not None
    position_value = Decimal(str(sizing.position_value))
    try:
        account = AlpacaService().get_account()
        bp = Decimal(str(account["buying_power"])) if account.get("buying_power") else None
    except Exception:
        logger.warning("compuerta B: buying power ilegible", exc_info=True)
        bp = None
    if bp is None:
        return (
            "sin buying power de Alpaca: la compuerta del Juez no puede "
            "auditar el riesgo de capital (fail-safe)"
        )
    threshold = bp * _BP_GATE_PCT
    if position_value <= threshold:
        return None
    verdict_row = outcome.verdict
    verdict_level = verdict_row.verdict
    reports = (
        verdict_row.quant_report,
        verdict_row.supply_report,
        verdict_row.geopolitical_report,
        verdict_row.devil_report,
    )
    frontier = getattr(settings, "OPENROUTER_MODEL_FRONTIER", "")
    if not all(reports):
        return (
            f"veto del Juez: la posición ({position_value}) supera el 15% del "
            f"buying power ({threshold}) y no hay informes completos para "
            "auditar el veredicto fundacional — no se opera sin segunda instancia"
        )
    # Fase 74-bis: el Juez de compuerta B dictamina con la memoria del
    # comité — mismos inputs que la compuerta A (doctrina "mismos informes").
    # Fuera del try: el try guarda solo al Juez; un fallo de memoria no se
    # enmascara como "Juez inaccesible".
    memory = past_lessons(ticker)
    try:
        frontier_verdict, _ = tribunal_svc.frontier_ruling(ticker, *reports, memory=memory)
    except (tribunal_svc.TribunalError, LLMError) as exc:
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.ERROR,
            company=verdict_row.company,
            message=(
                f"{ticker}: Juez inaccesible en compuerta B — no se opera sin "
                f"segunda instancia ({exc})"
            ),
            payload={"ticker": ticker, "gate": "B", "position_value": str(position_value)},
        )
        return (
            f"Juez inaccesible ({exc}): la posición ({position_value}) supera el "
            "15% del buying power y no se opera sin segunda instancia"
        )
    payload = {
        "ticker": ticker,
        "gate": "B",
        "frontier": frontier,
        "frontier_verdict": frontier_verdict,
        "founding_verdict": verdict_level,
        "position_value": str(position_value),
        "buying_power": str(bp),
    }
    if frontier_verdict not in BUY_LEVELS:
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.TACTICS,
            company=verdict_row.company,
            message=(
                f"{ticker}: VETO del Juez — {frontier_verdict} sobre el veredicto "
                f"fundacional {verdict_level} con posición {position_value} "
                f"(15% BP = {threshold})"
            ),
            payload=payload,
        )
        try:
            send_telegram_alert(
                f"🚫 VETO DEL JUEZ · {ticker}: posición {position_value} > 15% BP "
                f"({threshold}) → Kimi K3 dicta {frontier_verdict} sobre "
                f"{verdict_level}. Blueprint abortado."
            )
        except Exception:  # pragma: no cover - best-effort, jamás tumba
            logger.exception("veto del Juez: Telegram falló")
        return (
            f"veto del Juez: {frontier_verdict} sobre el veredicto fundacional "
            f"{verdict_level} con posición {position_value} (15% BP = {threshold})"
        )
    SystemEvent.objects.create(
        kind=SystemEvent.Kind.LLM,
        company=verdict_row.company,
        message=(
            f"{ticker}: el Juez ratifica {frontier_verdict} — posición "
            f"{position_value} supera el 15% del buying power ({threshold})"
        ),
        payload=payload,
    )
    return None


def generate_blueprint(outcome: VerdictOutcome) -> TradeBlueprint | None:
    """Materializa un veredicto BUY vigente en un blueprint (o aborta).

    Devuelve el TradeBlueprint creado (o el existente si otro proceso lo
    ganó), o None con su SystemEvent de aborto.
    """
    if settings.TACTICAL_BUY_PAUSED:
        return None
    company: Company = outcome.verdict.company
    ticker = company.ticker
    parts: dict[str, Any] = {"ticker": ticker}

    def abort(reason: str) -> None:
        _abort(reason, company, parts)

    if settings.TACTICAL_STRATEGY_VERSION == "v2":
        from apps.tactics.services.strategy_v2 import evaluate_entry_v2

        decision = evaluate_entry_v2(company, as_of=dj_timezone.localdate())
        if not decision["passed"]:
            abort("gate v2: " + ", ".join(decision["reasons"]))
            return None

    price_row = latest_price(ticker)
    entry_market = (
        Decimal(str(price_row.close))
        if price_row is not None and price_row.close is not None and price_row.close > 0
        else None
    )
    if entry_market is None:
        abort("sin precio de entrada")
        return None
    # Piso de precio (auditoría 2026-09-09): el aborto va antes de ATR y
    # ancla — es el más barato de todos.
    if entry_market < TACTICAL_PRICE_FLOOR:
        abort(f"penny stock: precio {entry_market} < piso {TACTICAL_PRICE_FLOOR}")
        return None

    rows = list(
        DailyPrice.objects.filter(
            company=company, high__isnull=False, low__isnull=False, close__isnull=False
        )
        .order_by("-trade_date")
        .values("high", "low", "close")[: ATR_PERIOD + 1]
    )
    rows.reverse()  # ascendente para el ATR de Wilder
    atr_value = atr_svc.atr(rows, ATR_PERIOD)
    if atr_value is None:
        abort("sin ATR: datos de precios insuficientes")
        return None
    parts["atr"] = round(atr_value, 1)
    # Fase D (D-3): el ATR se redondea a 4dp ROUND_DOWN UNA sola vez y ese
    # mismo Decimal alimenta sizing y almacenamiento — lo usado = lo auditado.
    atr_frozen = Decimal(str(atr_value)).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)

    fv = fair_value_fn(ticker)
    fair_price = fv.get("fair_price")
    if fair_price is None or Decimal(str(fair_price)) <= 0:
        abort("sin ancla fundamental")
        return None
    fair = Decimal(str(fair_price))

    # Compuerta ontológica (Reapertura Táctica 2026-09-07): el Tribunal jamás
    # opera contra su ancla. Precio ≥ FV = sin margen de seguridad = sin
    # orden. Esto mata de raíz el cementerio de LIMITs inalcanzables.
    if entry_market >= fair:
        abort(f"sin margen de seguridad: precio {entry_market} ≥ FV {fair}")
        return None

    # Ley de entrada táctica: LIMIT una pizca bajo el precio de mercado para
    # cazar el dip intradiario (0.5xATR). El subsuelo (FV - 3xATR) murió:
    # producía 107 órdenes a 70-500% del mercado. El margen de seguridad ya
    # existe ontológicamente (precio < FV); la Ley 3 (TP ≤ FV, impuesta por
    # el sizing) exige además que el margen supere 2.5xATR — los candidatos
    # de margen nimio abortan con su nombre propio.
    rr_offset = Decimal(str(float(ENTRY_DIP_ATR) * float(atr_frozen)))
    entry_limit = (entry_market - rr_offset).quantize(Decimal("0.0001"), rounding=ROUND_DOWN)
    if entry_limit <= 0:
        abort(
            "sin entrada con margen de seguridad: el dip de 0.5xATR cae por "
            f"debajo de cero ({rr_offset})"
        )
        return None
    entry = entry_limit
    status = TradeBlueprint.Status.RESTING
    parts["entry"] = str(entry)
    parts["entry_market"] = str(entry_market)
    parts["fv"] = str(fair_price)

    equity, equity_source = equity_base()
    if equity <= 0:
        abort("sin equity base (cartera vacía y sin TACTICAL_NOMINAL_EQUITY)")
        return None
    parts["equity"] = str(equity)

    cap_pct, cap_warnings = level_cap_pct(outcome.verdict, company)
    if cap_warnings:
        parts["cap_warnings"] = cap_warnings

    # B.3 — Sizing Aristocrático. v2 usa dosis fija 0,5%, ATR 2,75 y RR 2,0
    # para que el vivo mida lo mismo que el shadow/backtest.
    discount_pct = (Decimal(str(fair_price)) - entry) / Decimal(str(fair_price)) * 100
    momentum = _momentum_20d(company)
    v2 = settings.TACTICAL_STRATEGY_VERSION == "v2"
    if v2:
        risk_dose = Decimal("0.50")
        atr_multiple = Decimal("2.75")
        rr_min = Decimal("2.00")
        cap_pct = min(cap_pct, Decimal("10"))
        parts["risk_pct"] = "0.50 (v2 fijo)"
    else:
        risk_dose = sizing_svc.dynamic_risk_pct(outcome.verdict.verdict, discount_pct, momentum)
        atr_multiple = ATR_MULTIPLE
        rr_min = sizing_svc.RR_MIN
        parts["risk_pct"] = (
            f"{risk_dose} ({outcome.verdict.verdict} x margen {discount_pct:.1f}% "
            f"x momentum {(f'{momentum:.1f}%') if momentum is not None else 'sin datos'})"
        )

    pre_heat = heat_used()
    sizing = sizing_svc.size_position(
        entry=entry,
        atr_value=atr_frozen,
        fair_value=Decimal(str(fair_price)),
        equity=equity,
        weight_cap_pct=Decimal(str(cap_pct)),
        risk_pct=risk_dose,
        atr_multiple=atr_multiple,
        rr_min=rr_min,
        heat_used=pre_heat,
    )
    if sizing.abort_reason is not None or sizing.sl_price is None:
        assert sizing.abort_reason is not None
        warning_note = f" [{'; '.join(cap_warnings)}]" if cap_warnings else ""
        abort(f"{sizing.abort_reason}{warning_note}")
        return None

    # ponytail: stop_distance/tp_price no pueden ser None con abort_reason None
    # (invariante del SizingResult); el assert se elimina con -O pero el dato
    # viene del único constructor del dataclass.
    assert sizing.stop_distance is not None
    assert sizing.tp_price is not None
    # Cap agregado por empresa (auditoría 2026-09-09): cada folleto respeta
    # su cap de nivel, pero la SUMA por tesis también — los ADD_DCA jamás
    # concentran más de cap nivel x ADD_AGGREGATE_MULT. Vale antes del Juez:
    # abortar barato antes del I/O del LLM.
    committed = _company_committed_value(company)
    agg_cap = equity * Decimal(str(cap_pct)) * Decimal(str(ADD_AGGREGATE_MULT)) / 100
    if committed + Decimal(str(sizing.position_value)) > agg_cap:
        abort(
            f"{ticker}: cap agregado superado: comprado {committed} + dosis nueva "
            f"{sizing.position_value} > {agg_cap} (cap de nivel {cap_pct}% x "
            f"{ADD_AGGREGATE_MULT}); promedia a la baja con martingala no"
        )
        return None
    if v2 and sizing.position_value is not None:
        live_gross = sum(
            (
                Decimal(value)
                for value in TradeBlueprint.objects.filter(oco_resolved_at__isnull=True)
                .exclude(status=TradeBlueprint.Status.STALE)
                .values_list("position_value", flat=True)
            ),
            Decimal("0"),
        )
        if live_gross + Decimal(str(sizing.position_value)) > equity * Decimal("0.50"):
            abort(
                f"{ticker}: gross v2 superaría 50% del equity "
                f"({live_gross} + {sizing.position_value} > {equity * Decimal('0.50')})"
            )
            return None
    # Compuerta B (Fase LLM): el Juez audita ANTES del bloque atómico (I/O de
    # red fuera de la transacción). Audita la dosis pre-lock: el re-sizing
    # bajo heat solo puede REDUCIR la posición, jamás agrandarla — lo
    # auditado es una cota superior de lo emitido.
    veto_reason = _capital_gate(outcome, sizing, ticker)
    if veto_reason is not None:
        abort(veto_reason)
        return None
    try:
        with transaction.atomic():
            # Carrera A-2: el presupuesto es global — advisory lock primero,
            # luego el heat bajo lock es la última palabra del techo
            # PORTFOLIO_HEAT_MAX_PCT (con cero pólizas vivas, SELECT FOR
            # UPDATE no tendría fila que blindar).
            _lock_portfolio_budget()
            live_heat = sum(
                (
                    Decimal(v)
                    for v in _live_blueprints(for_update=True)
                    .filter(oco_resolved_at__isnull=True)
                    .values_list("capital_at_risk", flat=True)
                ),
                Decimal("0"),
            )
            if live_heat != pre_heat:
                sizing = sizing_svc.size_position(
                    entry=entry,
                    atr_value=atr_value,
                    fair_value=Decimal(str(fair_price)),
                    equity=equity,
                    weight_cap_pct=Decimal(str(cap_pct)),
                    risk_pct=risk_dose,
                    atr_multiple=atr_multiple,
                    rr_min=rr_min,
                    heat_used=live_heat,
                )
                if sizing.abort_reason is not None or sizing.sl_price is None:
                    warning_note = f" [{'; '.join(cap_warnings)}]" if cap_warnings else ""
                    raise _HeatAbortError(f"{sizing.abort_reason}{warning_note}")
                assert sizing.stop_distance is not None
                assert sizing.tp_price is not None
            blueprint = TradeBlueprint.objects.create(
                outcome=outcome,
                atr_value=atr_frozen,
                atr_period=ATR_PERIOD,
                atr_multiple=atr_multiple,
                entry_price=entry,
                fair_value_price=Decimal(str(fair_price)),
                equity_value=equity,
                risk_pct=risk_dose,  # B.3: la dosis aristocrática queda auditada
                sl_price=sizing.sl_price,
                stop_distance=sizing.stop_distance,
                tp_price=sizing.tp_price,
                shares=sizing.shares,
                capital_at_risk=sizing.capital_at_risk,
                position_value=sizing.position_value,
                limit_price=entry,
                # RFC A-Trading aprobado: reposo GTC (la intención espera al
                # ancla sin morir al cierre), inmediata DAY. Un RESTING en DAY
                # expira cada sesión y muere como CANCELLED sin haber esperado.
                entry_tif=(
                    TradeBlueprint.TIF.GTC
                    if status == TradeBlueprint.Status.RESTING
                    else TradeBlueprint.TIF.DAY
                ),
                oco_tif=TradeBlueprint.TIF.GTC,
                oco_spec={
                    "entry_leg": {
                        "side": "BUY",
                        "type": "LIMIT",
                        "limit_price": str(entry),
                        "tif": "GTC" if status == TradeBlueprint.Status.RESTING else "DAY",
                    },
                    "stop_leg": {
                        "side": "SELL",
                        "type": "STOP",
                        "stop_price": str(sizing.sl_price),
                        "tif": "GTC",
                    },
                    "limit_leg": {
                        "side": "SELL",
                        "type": "LIMIT",
                        "limit_price": str(sizing.tp_price),
                        "tif": "GTC",
                    },
                },
                status=status,
                strategy_version=settings.TACTICAL_STRATEGY_VERSION,
            )
        parts["shares"] = sizing.shares
        warning_note = f" [{'; '.join(cap_warnings)}]" if cap_warnings else ""
        event_kind = "RESTING" if status == TradeBlueprint.Status.RESTING else "GENERATED"
        verb = (
            "en REPOSO (LIMIT bajo el cierre)"
            if status == TradeBlueprint.Status.RESTING
            else "GENERADO"
        )
        _record_event(
            event_kind,
            company,
            f"{ticker}: blueprint {verb} - {sizing.shares}x{entry} "
            f"SL={sizing.sl_price} TP={sizing.tp_price} (FV {fair_price}) "
            f"(riesgo {sizing.capital_at_risk} de {equity} via {equity_source})"
            f"{warning_note}",
            parts,
        )
    except IntegrityError:
        # Carrera (F57: la constraint es la última palabra): otro proceso ya
        # generó el blueprint. Idempotencia pura: se devuelve el existente.
        return TradeBlueprint.objects.get(outcome=outcome)
    except _HeatAbortError as exc:
        # El aborto se registra FUERA de la transacción: el evento sobrevive
        # aunque la póliza nunca exista.
        abort(str(exc))
        return None
    return blueprint


def _current_fair_price(outcome: VerdictOutcome) -> Decimal | None:
    company = outcome.verdict.company
    fv = fair_value_fn(company.ticker)
    price = fv.get("fair_price")
    return Decimal(str(price)) if price is not None else None


def run_blueprint_engine(service: AlpacaService | None = None) -> dict[str, Any]:
    """Corrida idempotente: muertes epistemológicas primero, generación después.

    - Los GENERATED cuya tesis ya no está VIGENTE pasan a STALE (la póliza no
      sobrevive a su tesis).
    - Los elegibles sin blueprint GENERATED se generan; abortos quedan en
      SystemEvent (sin fila, sin re-alerta por dedup).
    """
    stats: dict[str, Any] = {
        "stale": 0,
        "zombies": 0,
        "partials": 0,
        "generated": 0,
        "resting": 0,
        "aborted": 0,
        "skipped": 0,
    }
    # Fase O: las RESTING también mueren con su tesis — la intención de
    # comprar a valor no sobrevive a un veredicto que ya no es vigente.
    # R7-1 (B.3): una orden GTC con tesis muerta es capital RETENIDO sin
    # justificación — el zombi se cancela en el broker (cancel-then-mark:
    # crash entre ambos = póliza RESTING con orden muerta → el próximo run
    # reintenta; idempotente por 404-tolerancia del adapter).
    dead_order_status = [
        TradeBlueprint.OrderStatus.CANCELLED,
        TradeBlueprint.OrderStatus.REJECTED,
    ]
    for blueprint in TradeBlueprint.objects.filter(
        status__in=[TradeBlueprint.Status.GENERATED, TradeBlueprint.Status.RESTING]
    ).exclude(outcome__thesis_state=VerdictOutcome.ThesisState.VIGENTE):
        stale_company = blueprint.outcome.verdict.company
        # L3-1: una póliza FILLED tiene acciones reales — jamás es zombi (el
        # Vigía la escuda; el OCO gestionará la salida aunque la tesis muera).
        zombie = blueprint.broker_order_id is not None and blueprint.order_status not in [
            *dead_order_status,
            TradeBlueprint.OrderStatus.FILLED,
        ]
        filled_qty = Decimal("0")
        filled_avg: Decimal | None = None
        raw_status: Any = None
        if zombie:
            try:
                svc = service or AlpacaService()
                svc.cancel_order(blueprint.broker_order_id)
                # Clasificación post-cancel (L3-1): ¿había fill parcial que
                # preservar? La verdad material manda sobre el epitafo.
                order = svc.get_order(blueprint.broker_order_id)
                filled_qty = Decimal(str(order.filled_qty or 0))
                filled_avg = (
                    Decimal(str(order.filled_avg_price))
                    if order.filled_avg_price is not None
                    else None
                )
                raw_status = status_str(order.status)
            except Exception as exc:
                # aislamiento: la red (o el broker) sangra — la póliza queda
                # viva en local y el próximo run del engine reintenta la purga
                # (self-healing: cancel-then-mark es idempotente por 404).
                events.record_error(
                    company=stale_company,
                    ticker=stale_company.ticker,
                    blueprint_id=blueprint.pk,
                    step="stale_cancel_zombie",
                    exc=exc,
                )
                continue
        # Fase D (D-5): el salto a STALE y su evento comparten transacción —
        # un crash entre ambos jamás deja una póliza muerta sin epitafio.
        with transaction.atomic():
            if zombie and filled_qty > 0:
                # L3-1: fill parcial = acciones REALES — FILLED jamás STALE.
                blueprint.order_status = TradeBlueprint.OrderStatus.FILLED
                blueprint.broker_filled_qty = filled_qty
                blueprint.broker_filled_avg_price = filled_avg
                blueprint.broker_status = raw_status
                blueprint.last_synced_at = dj_timezone.now()
                blueprint.save(
                    update_fields=[
                        "order_status",
                        "broker_status",
                        "broker_filled_qty",
                        "broker_filled_avg_price",
                        "last_synced_at",
                        "updated_at",
                    ]
                )
                _record_event(
                    "STALE",
                    stale_company,
                    f"{stale_company.ticker}: tesis muerta con FILL PARCIAL "
                    f"preservado ({filled_qty} acciones) — la póliza pasa a "
                    "FILLED: el Vigía las escudará (jamás se mutilan)",
                    {"ticker": stale_company.ticker},
                )
            else:
                blueprint.status = TradeBlueprint.Status.STALE
                if zombie:
                    blueprint.order_status = TradeBlueprint.OrderStatus.CANCELLED
                    blueprint.broker_status = "cancelled:stale"
                    blueprint.last_synced_at = dj_timezone.now()
                blueprint.save(
                    update_fields=(
                        ["status", "updated_at"]
                        if not zombie
                        else [
                            "status",
                            "order_status",
                            "broker_status",
                            "last_synced_at",
                            "updated_at",
                        ]
                    )
                )
                _record_event(
                    "STALE",
                    stale_company,
                    f"{stale_company.ticker}: blueprint STALE — "
                    f"tesis {blueprint.outcome.thesis_state}, la póliza no sobrevive a su tesis"
                    + (" — orden GTC zombi cancelada en el broker (R7-1)" if zombie else ""),
                    {"ticker": stale_company.ticker},
                )
        if zombie and filled_qty > 0:
            stats["partials"] += 1
        if zombie and filled_qty == 0:
            stats["zombies"] += 1
        stats["stale"] += 1

    eligible = (
        VerdictOutcome.objects.filter(
            verdict__verdict__in=BUY_LEVELS,
            thesis_state=VerdictOutcome.ThesisState.VIGENTE,
        )
        .exclude(verdict__source__startswith="experiment:")
        .select_related("verdict__company")
        .order_by("-created_at")
    )
    # Fase O: dedup por EMPRESA - una sola poliza por ticker aunque existan
    # multiples outcomes vigentes (TSM x2, GS x3): gana el veredicto mas
    # fuerte (STRONG_BUY > BUY > SPECULATIVE_BUY), empate: el mas reciente.
    level_rank = {"STRONG_BUY": 3, "BUY": 2, "SPECULATIVE_BUY": 1}
    by_company: dict[int, VerdictOutcome] = {}
    for outcome in eligible:
        company_id = outcome.verdict.company_id
        current = by_company.get(company_id)
        if current is None:
            by_company[company_id] = outcome
            continue
        incumbent = current.verdict.verdict
        challenger = outcome.verdict.verdict
        if level_rank.get(challenger, 0) > level_rank.get(incumbent, 0):
            by_company[company_id] = outcome
    current_equity, _equity_source = equity_base()
    for outcome in by_company.values():
        # GENERATED colocadas y STALE bloquean: el OneToOne es inquebrantable
        # y una póliza llena o muerta no se renegocia. RESTING y GENERATED sin
        # colocar son intenciones vivas: si el ancla o la equity cambiaron, se
        # re-emiten (una orden de reposo a precio/equity vieja no sirve).
        existing_bp = TradeBlueprint.objects.filter(outcome=outcome).first()
        if existing_bp is not None:
            # Fase 73: RESTING o GENERATED aún sin colocar cuya equity congeló
            # otra era son intenciones obsoletas — una orden dimensionada para
            # $3.2K con cuenta de $100K nadie la quiere. GENERATED colocadas
            # (order_status no null) o STALE quedan congeladas.
            equity_changed = (
                existing_bp.status
                in (TradeBlueprint.Status.RESTING, TradeBlueprint.Status.GENERATED)
                and existing_bp.order_status is None
                and existing_bp.equity_value != current_equity
            )
            fair_changed = (
                existing_bp.status == TradeBlueprint.Status.RESTING
                and existing_bp.fair_value_price != _current_fair_price(outcome)
            )
            if equity_changed or fair_changed:
                existing_bp.delete()
            else:
                stats["skipped"] += 1
                continue
        blueprint = generate_blueprint(outcome)
        if blueprint is None:
            stats["aborted"] += 1
        elif blueprint.status == TradeBlueprint.Status.RESTING:
            stats["resting"] += 1
        else:
            stats["generated"] += 1
    return stats


def check_resting_fills() -> dict[str, Any]:
    """Fase O: circuito de llenado — RESTING cuyo cierre cruza el LIMIT pasa
    a GENERATED (orden llena) y empieza a consumir heat.

    Se invoca diariamente tras el scoring (WF03) cuando los precios están
    frescos. Los que no llenan permanecen en REPOSO esperando al ancla.
    Fase A.1 (D2): pólizas con orden ya en el broker las gobierna Alpaca
    (fill real, quizá parcial, a precio real) — el cruce local se retira.
    """

    filled: list[str] = []
    for blueprint in TradeBlueprint.objects.filter(
        status=TradeBlueprint.Status.RESTING, broker_order_id__isnull=True
    ):
        company = blueprint.outcome.verdict.company
        latest = (
            DailyPrice.objects.filter(company=company, close__isnull=False)
            .order_by("-trade_date")
            .first()
        )
        if latest is None or latest.close is None:
            continue
        if Decimal(str(latest.close)) <= blueprint.limit_price:
            already = TradeBlueprint.objects.filter(
                outcome=blueprint.outcome, status=TradeBlueprint.Status.GENERATED
            ).exists()
            if already:
                continue
            blueprint.status = TradeBlueprint.Status.GENERATED
            blueprint.save(update_fields=["status", "updated_at"])
            filled.append(f"{company.ticker}@{latest.close}")
            _record_event(
                "LLENADA",
                company,
                f"{company.ticker}: orden de reposo LLENADA — cierre {latest.close} "
                f"cruzó el LIMIT {blueprint.limit_price}; la póliza pasa a viva "
                f"(riesgo {blueprint.capital_at_risk} al heat)",
                {"ticker": company.ticker},
            )
    return {"filled": filled, "count": len(filled)}
