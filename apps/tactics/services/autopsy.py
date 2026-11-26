"""Autopsia de cierres (auditoría 2026-10-19).

Para cada Position CLOSED: MAE/MFE desde la entrada y clasificación del SL
con ventana contrafactual de 10 y 20 sesiones tras el toque. El resultado
alimenta la decisión de refinamiento (¿ensanchar stops o filtrar BUYs?).
"""

from __future__ import annotations

from typing import Any

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.tactics.models import TradeAutopsy, TradeBlueprint

WINDOWS = (10, 20)


def _cls_for_exit_kind(exit_kind: str) -> str:
    if exit_kind == "TP":
        return TradeAutopsy.Classification.TP
    if exit_kind == "SL":
        # se decide con las ventanas; el default conservador si no hay datos
        return TradeAutopsy.Classification.SIN_DATOS
    return TradeAutopsy.Classification.SIN_BLUEPRINT


def _classify_after_touch(
    seg: list[DailyPrice], target: float, severe_level: float
) -> dict[str, Any]:
    """Ventana contrafactual tras el toque del SL.

    Orden cronológico (auditoría): si la caída severa (2x el riesgo original
    bajo el stop) llega antes que el rebote al objetivo, el stop evitó daño
    mayor → correcto. Si el rebote llega primero, el stop fue estrecho. Sin
    ninguna de las dos, la tesis estaba rota.
    """
    if not seg:
        return {"class": TradeAutopsy.Classification.SIN_DATOS}
    idx_drop = idx_hit = None
    for i, p in enumerate(seg):
        if idx_hit is None and p.close is not None and float(p.close) >= target:
            idx_hit = i
        if idx_drop is None and p.low is not None and float(p.low) <= severe_level:
            idx_drop = i
    if idx_drop is not None and (idx_hit is None or idx_drop <= idx_hit):
        cls = TradeAutopsy.Classification.CORRECTO
    elif idx_hit is not None:
        cls = TradeAutopsy.Classification.STOP_ESTRECHO
    else:
        cls = TradeAutopsy.Classification.TESIS_ROTA
    return {
        "class": cls,
        "hit_target": idx_hit is not None,
        "drop_index": idx_drop,
        "hit_index": idx_hit,
        "sessions": len(seg),
    }


def classify_autopsy(position: Any) -> TradeAutopsy:
    """Clasifica (idempotente) el cierre de una posición."""
    company: Company = position.company
    entry = float(position.average_buy_price)
    bp = (
        TradeBlueprint.objects.filter(position=position)
        .exclude(exit_kind="")
        .order_by("-oco_resolved_at")
        .first()
    )
    exit_kind = (bp.exit_kind if bp else "") or ""
    exit_price = bp.exit_price if bp else None
    exit_date = (
        bp.oco_resolved_at.date() if bp and bp.oco_resolved_at else position.updated_at.date()
    )
    travelled = (
        DailyPrice.objects.filter(
            company=company,
            trade_date__range=(position.entry_date, exit_date),
            close__isnull=False,
        ).order_by("trade_date")
        if bp is not None
        else DailyPrice.objects.none()
    )
    mae = mfe = None
    lows: list[float] = []
    highs: list[float] = []
    for p in travelled:
        if p.low is not None:
            lows.append(float(p.low))
        if p.high is not None:
            highs.append(float(p.high))
    if lows and highs and entry:
        mae = min(lows) / entry - 1
        mfe = max(highs) / entry - 1
    windows: dict[str, Any] = {}
    classification = _cls_for_exit_kind(exit_kind)
    if exit_kind == "SL" and bp is not None:
        sl_price = float(bp.sl_price)
        # El riesgo de referencia es el congelado al crear la póliza:
        # stop_distance no lo mueve el trinquete. sl_price >= entry es una
        # salida protegida en ganancia, no un fallo de stop.
        stop_dist = float(bp.stop_distance)
        if sl_price >= entry:
            classification = TradeAutopsy.Classification.TRINQUETE
        elif stop_dist <= 0:
            classification = TradeAutopsy.Classification.SIN_DATOS
        else:
            after = list(
                DailyPrice.objects.filter(company=company, trade_date__gt=exit_date)
                .exclude(close=None)
                .order_by("trade_date")[: max(WINDOWS)]
            )
            # Guard anti-freeze (auditoría): con menos sesiones que la ventana mayor
            # la clasificación sería PREMATURA y get_or_create la congelaría para
            # siempre. SIN_DATOS hasta que madure; run_autopsies re-procesa.
            if len(after) < max(WINDOWS):
                classification = TradeAutopsy.Classification.SIN_DATOS
            else:
                target = entry * 1.10
                severe_level = sl_price - 2 * stop_dist
                for w in WINDOWS:
                    windows[str(w)] = _classify_after_touch(after[:w], target, severe_level)
                # Jerarquía entre ventanas (auditoría): el hit de CUALQUIER ventana
                # es definitivo (stop_estrecho); el "correcto" sólo es visible en
                # la ventana LARGA (la caída 2x tarda); tesis_rota es el resto.
                classes = [windows[str(w)].get("class") for w in WINDOWS]
                if TradeAutopsy.Classification.STOP_ESTRECHO in classes:
                    classification = TradeAutopsy.Classification.STOP_ESTRECHO
                elif TradeAutopsy.Classification.CORRECTO in classes:
                    classification = TradeAutopsy.Classification.CORRECTO
                else:
                    classification = TradeAutopsy.Classification.TESIS_ROTA
    autopsy, _created = TradeAutopsy.objects.update_or_create(
        position=position,
        defaults={
            "company": company,
            "exit_kind": exit_kind,
            "exit_price": exit_price,
            "mae_pct": (mae * 100) if mae is not None else None,
            "mfe_pct": (mfe * 100) if mfe is not None else None,
            "windows": windows,
            "classification": classification,
        },
    )
    return autopsy


def run_autopsies() -> dict[str, Any]:
    """Autopsia de todos los CLOSED sin autopsia (idempotente)."""
    from django.db.models import Q

    from apps.portfolio.models import Position

    counts: dict[str, int] = {}
    closed = Position.objects.filter(status=Position.Status.CLOSED).select_related("company")
    # SIN_DATOS se re-procesa: la ventana contrafactual madura con el tiempo
    # (auditoría: el freeze prematuro congelaba un diagnóstico incompleto).
    pending = closed.filter(
        Q(autopsy__isnull=True) | Q(autopsy__classification=TradeAutopsy.Classification.SIN_DATOS)
    )
    for position in pending:
        autopsy = classify_autopsy(position)
        counts[autopsy.classification] = counts.get(autopsy.classification, 0) + 1
    return {"autopsiadas": sum(counts.values()), "por_clase": counts}


def autopsy_rows_for_admin() -> list[dict[str, Any]]:
    """Filas de la tabla de autopsia para la vista de diagnóstico."""
    rows: list[dict[str, Any]] = []
    for a in TradeAutopsy.objects.select_related("company").order_by("-created_at")[:30]:
        windows = a.windows or {}
        rows.append(
            {
                "ticker": a.company.ticker,
                "exit_kind": a.exit_kind or "—",
                "mae_pct": (f"{a.mae_pct:+.1f}") if a.mae_pct is not None else "—",
                "mfe_pct": (f"{a.mfe_pct:+.1f}") if a.mfe_pct is not None else "—",
                "class10": windows.get("10", {}).get("class", "—"),
                "class20": windows.get("20", {}).get("class", "—"),
            }
        )
    return rows
