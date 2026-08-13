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
    portfolio_rows = []
    for position in positions:
        close = latest_close.get(position.company_id)
        pnl = None
        if close is not None and position.average_buy_price:
            pnl = (
                (close - float(position.average_buy_price))
                / float(position.average_buy_price)
                * 100
            )
        portfolio_rows.append(
            {
                "ticker": position.company.ticker,
                "average_buy_price": position.average_buy_price,
                "shares": position.shares,
                "entry_date": position.entry_date,
                "close": close,
                "pnl": pnl,
            }
        )

    latest_verdicts = list(
        Extraction.objects.select_related("company", "filing").order_by("-created_at")[:5]
    )

    return render(
        request,
        "admin/dashboard.html",
        {
            "title": "Panorama",
            "stats": stats,
            "portfolio_rows": portfolio_rows,
            "latest_verdicts": latest_verdicts,
            "teable_url": "http://localhost:8081",
        },
    )
