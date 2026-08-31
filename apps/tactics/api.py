"""Endpoints tácticos (Fase 58): lectura de blueprints para el operador y n8n."""

from __future__ import annotations

from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.filings.models import Company
from apps.tactics.models import TradeBlueprint
from apps.tactics.services import blueprint as blueprint_svc

router = Router(tags=["tactics"])


class BlueprintOut(Schema):
    ticker: str
    verdict: str
    thesis_state: str
    status: str
    order_status: str | None
    entry_price: float
    atr_value: float
    atr_multiple: float
    sl_price: float
    stop_distance: float
    tp_price: float
    fair_value_price: float
    shares: int
    capital_at_risk: float
    position_value: float
    risk_pct: float
    equity_value: float
    equity_source: str
    order_type: str
    limit_price: float
    entry_tif: str
    oco_tif: str
    oco_spec: dict


def _to_out(bp: TradeBlueprint, equity_source: str) -> BlueprintOut:
    verdict = bp.outcome.verdict
    return BlueprintOut(
        ticker=verdict.company.ticker,
        verdict=verdict.verdict,
        thesis_state=bp.outcome.thesis_state,
        status=bp.status,
        order_status=bp.order_status,
        entry_price=float(bp.entry_price),
        atr_value=float(bp.atr_value),
        atr_multiple=float(bp.atr_multiple),
        sl_price=float(bp.sl_price),
        stop_distance=float(bp.stop_distance),
        tp_price=float(bp.tp_price),
        fair_value_price=float(bp.fair_value_price),
        shares=bp.shares,
        capital_at_risk=float(bp.capital_at_risk),
        position_value=float(bp.position_value),
        risk_pct=float(bp.risk_pct),
        equity_value=float(bp.equity_value),
        equity_source=equity_source,
        order_type=bp.order_type,
        limit_price=float(bp.limit_price),
        entry_tif=bp.entry_tif,
        oco_tif=bp.oco_tif,
        oco_spec=bp.oco_spec,
    )


@router.get("/tactics/blueprints", response=list[BlueprintOut])
def blueprints(request) -> list[BlueprintOut]:
    """Todas las pólizas vivas con su fuente de equity actual."""
    _, equity_source = blueprint_svc.equity_base()
    rows = TradeBlueprint.objects.select_related("outcome__verdict__company").order_by(
        "-created_at"
    )[:100]
    return [_to_out(bp, equity_source) for bp in rows]


@router.post("/companies/{ticker}/trade-blueprint", response=BlueprintOut)
def generate_trade_blueprint(request, ticker: str) -> BlueprintOut:
    """Genera (o devuelve) la póliza del veredicto BUY vigente (dossier táctico).

    409 con el motivo cuando la protección del capital aborta: sin margen de
    seguridad, sin ancla, sin precios... jamás silencio.
    """
    try:
        bp = blueprint_svc.ensure_blueprint(ticker)
    except blueprint_svc.BlueprintError as exc:
        raise HttpError(409, str(exc)) from None
    if bp is None:
        reason = blueprint_svc.last_abort_reason(ticker) or "generación abortada"
        raise HttpError(409, reason)
    _, equity_source = blueprint_svc.equity_base()
    return _to_out(bp, equity_source)


@router.get("/companies/{ticker}/trade-blueprint", response=BlueprintOut)
def trade_blueprint(request, ticker: str) -> BlueprintOut:
    """El blueprint del veredicto vigente de un ticker, o 404 sin operación."""
    company = get_object_or_404(Company, ticker=ticker.strip().upper())
    bp = (
        TradeBlueprint.objects.filter(outcome__verdict__company=company)
        .select_related("outcome__verdict__company")
        .first()
    )
    if bp is None:
        raise HttpError(404, f"sin blueprint táctico para {company.ticker}")
    _, equity_source = blueprint_svc.equity_base()
    return _to_out(bp, equity_source)
