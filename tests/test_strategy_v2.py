"""Score v2, gate y simulación de salidas sin lookahead."""

from __future__ import annotations

from datetime import date

import pytest
from django.test import override_settings

from apps.filings.models import Company
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.tactics.services.strategy_v2 import (
    V2_ATR_MULTIPLE,
    V2_SCORE_MIN,
    adjusted_bar,
    fair_value_for_bar,
    score_rows,
    simulate_trade,
)


def test_score_rewards_positive_factors() -> None:
    rows = [
        {
            "company_id": 1,
            "altman": 5,
            "momentum_6m": 0.2,
            "gross_margin": 0.5,
            "fcf_margin": 0.1,
            "size_log": 10,
            "adv20": 50_000_000,
        },
        {
            "company_id": 2,
            "altman": 1,
            "momentum_6m": -0.2,
            "gross_margin": 0.1,
            "fcf_margin": -0.1,
            "size_log": 9,
            "adv20": 5_000_000,
        },
    ]
    scored = score_rows(rows)
    assert scored[0]["score"] > scored[1]["score"]
    assert scored[0]["score"] == 100.0
    assert V2_SCORE_MIN > 0
    assert V2_ATR_MULTIPLE == 2.75


def test_adjusted_bar_scales_ohlc_by_adj_close_ratio() -> None:
    row = {
        "trade_date": date(2026, 9, 2),
        "open": 100,
        "high": 110,
        "low": 90,
        "close": 100,
        "adj_close": 50,
    }
    out = adjusted_bar(row)
    assert out["open"] == 50
    assert out["high"] == 55
    assert out["low"] == 45
    assert out["close"] == 50
    assert out["raw_open"] == 100
    assert out["raw_close"] == 100


def test_fair_value_scales_to_adjusted_entry_basis() -> None:
    bar = {
        "date": date(2026, 9, 2),
        "open": 5,
        "high": 6,
        "low": 4,
        "close": 5,
        "raw_open": 10,
        "raw_close": 10,
        "adj_close": 5,
    }
    assert fair_value_for_bar(8, bar) == pytest.approx(4)
    out = simulate_trade(
        bars=[bar],
        signal_date=date(2026, 9, 1),
        atr=1.0,
        fair_value=8,
    )
    assert out["status"] == "NO_ENTRY"


def test_simulate_trade_rejects_non_positive_stop() -> None:
    bar = {
        "date": date(2026, 9, 2),
        "open": 5,
        "high": 6,
        "low": 4,
        "close": 5,
    }
    out = simulate_trade(
        bars=[bar],
        signal_date=date(2026, 9, 1),
        atr=10.0,
    )
    assert out["status"] == "NO_ENTRY"


def test_simulate_trade_prefers_stop_when_both_touched() -> None:
    bars = [
        {"date": date(2026, 9, 2), "open": 10, "high": 10.5, "low": 9.8, "close": 10},
        {"date": date(2026, 9, 3), "open": 10, "high": 16, "low": 7, "close": 9},
    ]
    out = simulate_trade(
        bars=bars,
        signal_date=date(2026, 9, 1),
        atr=1.0,
        equity=100_000,
        risk_pct=0.5,
        max_position_pct=10,
        slippage=0.0005,
    )
    assert out["exit_kind"] == "SL"
    assert out["entry_date"] == date(2026, 9, 2)


@pytest.mark.django_db
@override_settings(TACTICAL_STRATEGY_VERSION="v2", TACTICAL_BUY_PAUSED=False)
def test_v2_gate_blocks_unqualified_signal(monkeypatch) -> None:
    from apps.tactics.services import blueprint as bp
    from apps.tactics.services import strategy_v2

    company = Company.objects.create(ticker="GATE")
    verdict = TribunalVerdict.objects.create(
        company=company, source="evaluate", verdict="BUY", rationale="r", model="m"
    )
    outcome = VerdictOutcome.objects.create(verdict=verdict)
    monkeypatch.setattr(
        strategy_v2,
        "evaluate_entry_v2",
        lambda *a, **k: {"passed": False, "reasons": ["score"]},
    )
    monkeypatch.setattr(
        bp, "latest_price", lambda *a, **k: (_ for _ in ()).throw(AssertionError("gate no cortó"))
    )
    assert bp.generate_blueprint(outcome) is None


@pytest.mark.django_db
def test_evaluate_entry_v2_does_not_mutate_cached_universe() -> None:
    from apps.tactics.services.strategy_v2 import evaluate_entry_v2

    company = Company.objects.create(ticker="CACHE")
    rows = [
        {
            "company_id": company.id,
            "score": 90.0,
            "passed": True,
            "reasons": [],
            "price": 10.0,
            "adv20": 3_000_000.0,
            "market_cap": 3_000_000_000.0,
            "valuation_margin": 0.1,
        }
    ]
    first = evaluate_entry_v2(company, date(2026, 9, 1), rows=rows)
    second = evaluate_entry_v2(company, date(2026, 9, 1), rows=rows)
    assert first["passed"] is True
    assert second["passed"] is True
    assert rows[0]["reasons"] == []
