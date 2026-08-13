"""Vista landing del admin — panorama clave del data engine."""

from __future__ import annotations

from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render

from apps.filings.models import Company, Filing
from apps.fundamentals.models import Statement
from apps.market.models import DailyPrice
from apps.portfolio.models import Position
from apps.supply_chain.models import Extraction

VERDICT_COLORS = {
    "HIDDEN BUY": "text-green-700",
    "CONTRARIAN SELL": "text-red-600",
    "FRAGILE ALERT": "text-orange-700",
    "HOLD": "text-blue-700",
}


def dashboard(request: HttpRequest) -> HttpResponse:
    stats = {
        "companies": Company.objects.count(),
        "filings": Filing.objects.count(),
        "statements": Statement.objects.count(),
        "prices": DailyPrice.objects.count(),
        "extractions": Extraction.objects.count(),
    }

    positions: QuerySet = Position.objects.filter(status="ACTIVE").select_related("company")
    latest_close: dict[int, float] = {
        int(row["company_id"]): float(row["close"])
        for row in DailyPrice.objects.order_by("company_id", "-trade_date")
        .distinct("company_id")
        .values("company_id", "close")
    }
    portfolio_rows: list[list[dict | str]] = []
    for position in positions:
        close = latest_close.get(position.company_id)
        pnl = None
        if close is not None and position.average_buy_price:
            pnl = (
                (close - float(position.average_buy_price))
                / float(position.average_buy_price)
                * 100
            )
        if pnl is None:
            pnl_cell: dict | str = {"content": "—", "class": "text-font-subtle"}
        else:
            pnl_cell = {
                "content": f"{pnl:+.2f}%",
                "class": "font-semibold text-green-700"
                if pnl >= 0
                else "font-semibold text-red-600",
            }
        portfolio_rows.append(
            [
                position.company.ticker,
                str(position.average_buy_price),
                str(position.shares),
                position.entry_date.strftime("%Y-%m-%d"),
                {"content": f"{close:.2f}" if close is not None else "—"},
                pnl_cell,
            ]
        )
    portfolio_table = {
        "headers": ["Ticker", "Precio medio", "Shares", "Entrada", "Último", "P&L"],
        "rows": portfolio_rows,
    }

    verdict_rows: list[list[dict | str]] = []
    for extraction in Extraction.objects.select_related("company", "filing").order_by(
        "-created_at"
    )[:5]:
        verdict_rows.append(
            [
                extraction.company.ticker,
                extraction.filing.form_type,
                {
                    "content": extraction.strategic_verdict,
                    "class": (
                        f"font-semibold {VERDICT_COLORS.get(extraction.strategic_verdict, '')}"
                    ),
                },
                {"content": extraction.verdict_rationale, "class": "text-font-subtle"},
                extraction.created_at.strftime("%Y-%m-%d %H:%M"),
            ]
        )
    verdicts_table = {
        "headers": ["Ticker", "Filing", "Veredicto", "Motivo", "Fecha"],
        "rows": verdict_rows,
    }

    return render(
        request,
        "admin/dashboard.html",
        {
            "title": "Panorama",
            "stats": stats,
            "portfolio_table": portfolio_table,
            "verdicts_table": verdicts_table,
            "has_positions": bool(portfolio_rows),
            "has_verdicts": bool(verdict_rows),
            "teable_url": "http://localhost:8081",
            "teable_attrs": {"target": "_blank"},
        },
    )
