from datetime import date

import pytest

from apps.tactics.services.strategy_v2 import sector_allows, simulate_trade


def test_v2_tp_is_capped_by_fair_value():
    bars = [
        {"date": date(2026, 1, 2), "open": 100.0, "high": 105.0, "low": 99.0, "close": 104.0},
    ]
    result = simulate_trade(
        bars=bars,
        signal_date=date(2026, 1, 1),
        entry_after=date(2026, 1, 1),
        atr=2.0,
        fair_value=101.0,
    )
    assert result["status"] == "CLOSED"
    assert result["tp_price"] == pytest.approx(101.0)
    assert result["exit_price"] == pytest.approx(101.0 * (1 - 0.0005))


def test_v2_tp_uses_2r_without_fair_value():
    bars = [
        {"date": date(2026, 1, 2), "open": 100.0, "high": 120.0, "low": 99.0, "close": 110.0},
    ]
    result = simulate_trade(
        bars=bars,
        signal_date=date(2026, 1, 1),
        entry_after=date(2026, 1, 1),
        atr=2.0,
    )
    assert result["tp_price"] == pytest.approx(result["entry_price"] + 2 * 2.75 * 2.0)


def test_sector_cap_blocks_known_sector_but_not_unknown():
    assert sector_allows("Technology", 20_000, 100_000, 10_000) is False
    assert sector_allows("Technology", 10_000, 100_000, 10_000) is True
    assert sector_allows("Unknown", 90_000, 100_000, 10_000) is True
