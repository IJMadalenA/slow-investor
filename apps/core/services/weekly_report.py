"""Informe semanal (Fase 47): digest pasivo de lo acumulado en la semana.

Contrato: el informe es un DIGEST — no dispara barridas ni ingesta pesada
(un sweep completo son horas; inviable en un HTTP request). Lee telemetría,
veredictos con deriva, outcomes y joyas de la semana (SweepSurvivor), y lo
entrega como mensaje Telegram batch único. Sin token → silencioso.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.utils import timezone

from apps.core.services.ingestion_telemetry import build_report
from apps.supply_chain.models import TribunalVerdict
from apps.supply_chain.services.outcomes import build_scorecard


def _week_window() -> tuple[Any, Any]:
    now = timezone.now()
    return now - timedelta(days=7), now


def _funnel_section() -> dict[str, Any]:
    week = build_report()["last_7d"]
    runs = week["runs"]
    ok_pct = round(week["successful_runs"] / runs * 100, 1) if runs else None
    return {
        "runs": runs,
        "ok_pct": ok_pct,
        "failed": week["failed_runs"],
        "buda_interceptions": week["corrupt_rejections"],
        "statements_created": week["statements_created"],
    }


def _verdicts_section(start: Any) -> dict[str, Any]:
    """Veredictos de la semana + drift contra el estado previo a la ventana."""
    weekly = list(
        TribunalVerdict.objects.filter(created_at__gte=start)
        .exclude(source__startswith="experiment:")
        .order_by("created_at")
        .values("company_id", "company__ticker", "verdict")
    )
    by_level: dict[str, int] = {}
    drift: list[dict[str, str]] = []
    seen_companies: set[int] = set()
    for row in weekly:
        level = row["verdict"]
        by_level[level] = by_level.get(level, 0) + 1
        company_id = row["company_id"]
        if company_id in seen_companies:
            continue
        previous = (
            TribunalVerdict.objects.filter(company_id=company_id, created_at__lt=start)
            .exclude(source__startswith="experiment:")
            .order_by("-created_at")
            .first()
        )
        if previous is not None and previous.verdict != level:
            drift.append(
                {
                    "ticker": row["company__ticker"],
                    "old": previous.verdict,
                    "new": level,
                }
            )
        seen_companies.add(company_id)
    return {"total": len(weekly), "by_level": by_level, "drift": drift}


def _outcomes_section() -> dict[str, Any]:
    from apps.supply_chain.models import VerdictOutcome

    start, _ = _week_window()
    matured_week = VerdictOutcome.objects.filter(
        status=VerdictOutcome.Status.MATURED, updated_at__gte=start
    ).select_related("verdict", "verdict__company")
    from apps.supply_chain.services.outcomes import is_hit

    hits = misses = unknown = 0
    miss_lines: list[str] = []
    for outcome in matured_week:
        alpha = float(outcome.alpha_pct) if outcome.alpha_pct is not None else None
        if alpha is None:
            unknown += 1
            continue
        if is_hit(outcome.verdict.verdict, alpha):
            hits += 1
        else:
            misses += 1
            miss_lines.append(
                f"❌ {outcome.verdict.company.ticker} {outcome.verdict.verdict} {alpha:+.1f}%"
            )
    card = build_scorecard()
    return {
        "matured_this_week": matured_week.count(),
        "hits": hits,
        "misses": misses,
        "unknown_alpha": unknown,
        "miss_lines": miss_lines[:5],
        "global_hit_rate_pct": card.get("hit_rate_pct"),
        "global_n": card.get("n"),
    }


def _joyas_section(start: Any) -> list[dict[str, Any]]:
    from apps.market.models import SweepSurvivor

    rows = (
        SweepSurvivor.objects.filter(swept_at__gte=start.date())
        .select_related("company")
        .order_by("-fcf_yield")[:8]
    )
    return [
        {
            "ticker": row.company.ticker,
            "fcf_yield_pct": round(row.fcf_yield * 100, 1) if row.fcf_yield is not None else None,
            "debt_to_equity": row.debt_to_equity,
        }
        for row in rows
    ]


def build_weekly_report() -> dict[str, Any]:
    start, end = _week_window()
    from apps.portfolio.services.stress import portfolio_stress

    payload = {
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "funnel": _funnel_section(),
        "verdicts": _verdicts_section(start),
        "outcomes": _outcomes_section(),
        "joyas": _joyas_section(start),
        "scorecard_by_source": build_scorecard().get("by_source", {}),
        "stress": portfolio_stress(),
    }
    return payload


def format_weekly_text(payload: dict[str, Any]) -> str:
    funnel = payload["funnel"]
    verdicts = payload["verdicts"]
    outcomes = payload["outcomes"]
    ok_pct = funnel["ok_pct"] if funnel["ok_pct"] is not None else "—"
    lines = [
        "📊 INFORME SEMANAL — slow-investor",
        f"Embudo 7d: {funnel['runs']} ingestas ({ok_pct}% OK) "
        f"· BUDA {funnel['buda_interceptions']} · +{funnel['statements_created']} statements",
    ]
    levels = " · ".join(f"{k} x{v}" for k, v in sorted(verdicts["by_level"].items())) or "—"
    lines.append(f"Tribunal: {verdicts['total']} veredictos [{levels}]")
    for change in verdicts["drift"][:6]:
        lines.append(f"🔀 {change['ticker']}: {change['old']} → {change['new']}")
    lines.append(
        f"Outcome tracking semanal: {outcomes['matured_this_week']} vencidos "
        f"({outcomes['hits']} hits · {outcomes['misses']} misses)"
    )
    for line in outcomes["miss_lines"]:
        lines.append(line)
    if outcomes["global_hit_rate_pct"] is not None:
        hit_rate = outcomes["global_hit_rate_pct"]
        lines.append(f"Precisión acumulada: {hit_rate}% sobre {outcomes['global_n']} medidos")
    stress = payload["stress"]
    totals = stress["totals"]
    if totals["tickers"]:
        pl = totals["unrealized_pl_pct"]
        pl_txt = f"{pl:+.1f}%" if pl is not None else "—"
        value = f"${totals['portfolio_value']:,.2f}"
        lines.append(f"💼 CARTERA: {totals['tickers']} tickers · {value} · P/L latente {pl_txt}")
        for breach in stress["breaches"]:
            lines.append(
                f"⚠️ {breach['ticker']} sobre cap ({breach['weight_pct']}% > {breach['cap_pct']}%)"
            )
        for hold in stress["non_buy_holdings"]:
            lines.append(f"🚫 {hold['ticker']} en cartera con veredicto {hold['verdict']}")
        if stress["distress_zones"]:
            lines.append("🚨 Altman distress: " + ", ".join(stress["distress_zones"]))
        for cheap in stress["cheap_holdings"]:
            lines.append(
                f"💎 Cheap en cartera: {cheap['ticker']} (+{cheap['upside_pct']}% vs ancla)"
            )
    if payload["joyas"]:
        lines.append("💎 Joyas de la semana:")
        for j in payload["joyas"]:
            fcf = f"{j['fcf_yield_pct']}%" if j["fcf_yield_pct"] is not None else "—"
            lines.append(f"• {j['ticker']} — FCF {fcf}")
    sources = payload["scorecard_by_source"]
    for source, stats in sorted(sources.items()):
        if stats.get("n"):
            lines.append(f"[{source}] hit {stats['hit_rate_pct']}% · n={stats['n']}")
    return "\n".join(lines)


def run_weekly_report() -> dict[str, Any]:
    """Vía única CLI/endpoint/n8n: compone y envía. Nunca lanza por Telegram."""
    from apps.core.services.alerts import send_telegram_alert

    payload = build_weekly_report()
    message = format_weekly_text(payload)
    alerted = send_telegram_alert(message)
    return {"payload": payload, "message": message, "alerted": alerted}
