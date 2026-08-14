"""Tests de servicios de fundamentales: parseo + ingest idempotente."""

from datetime import date, datetime

import pytest

from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.fundamentals.services.statements import (
    ingest_statements,
    parse_period_end,
    to_json_safe,
)

STATEMENT_ITEMS = [
    {
        "period_ending": "2024-09-28",
        "fiscal_year": 2024,
        "fiscal_period": "FY",
        "reported_currency": "USD",
        "total_revenue": 1000.0,
        "net_income": 100.0,
    },
    {
        "period_ending": "2024-06-29",
        "fiscal_year": 2024,
        "fiscal_period": "Q3",
        "reported_currency": "USD",
        "total_revenue": 900.0,
        "net_income": 90.0,
    },
]


def test_parse_period_end() -> None:
    parsed = parse_period_end({"period_ending": "2024-09-28"})
    assert parsed == date(2024, 9, 28)
    assert parse_period_end({"period_ending": None}) is None
    assert parse_period_end({"period_ending": "garbage"}) is None
    assert parse_period_end({}) is None


def test_to_json_safe_serializes_dates() -> None:
    payload = {
        "period_ending": date(2024, 9, 28),
        "timestamp": datetime(2024, 9, 28, 12, 30),
        "nested": {"items": [date(2024, 6, 29), None]},
        "plain": 3.14,
        "text": "ok",
    }
    assert to_json_safe(payload) == {
        "period_ending": "2024-09-28",
        "timestamp": "2024-09-28T12:30:00",
        "nested": {"items": ["2024-06-29", None]},
        "plain": 3.14,
        "text": "ok",
    }


def test_to_json_safe_coerces_nan_and_inf_to_none() -> None:
    import math

    payload = {"nan": float("nan"), "inf": float("inf"), "neg_inf": float("-inf"), "ok": 1.5}
    assert to_json_safe(payload) == {"nan": None, "inf": None, "neg_inf": None, "ok": 1.5}
    assert math.isnan(payload["nan"])  # original no mutado


@pytest.mark.django_db
def test_ingest_statements_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    import apps.fundamentals.services.statements as svc

    monkeypatch.setattr(
        svc,
        "fetch_statements",
        lambda ticker, st, *, ttl=3600, fetcher=None, period="annual": STATEMENT_ITEMS,
    )
    created, existing = ingest_statements("AAPL", "income")
    assert (created, existing) == (2, 0)
    assert Statement.objects.count() == 2

    created, existing = ingest_statements("AAPL", "income")
    assert (created, existing) == (0, 2)
    assert Statement.objects.count() == 2

    statement = Statement.objects.get(period_end="2024-09-28", statement_type="income")
    assert statement.data["total_revenue"] == 1000.0
    assert statement.currency == "USD"
    assert Company.objects.get(ticker="AAPL") is not None
