"""IC y spread por deciles del diagnóstico."""

from __future__ import annotations

import pytest

from apps.supply_chain.services.diagnostics import decile_spread, group_stats, spearman


def test_spearman_is_one_for_monotonic() -> None:
    assert spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)


def test_decile_spread_detects_top_bottom() -> None:
    rows = [{"factor": i, "alpha": float(i)} for i in range(20)]
    assert decile_spread(rows, "factor", "alpha") == pytest.approx(18.0)


def test_group_stats_reports_hit_rate() -> None:
    rows = [
        {"sector": "Tech", "alpha_spy": 1.0},
        {"sector": "Tech", "alpha_spy": -1.0},
        {"sector": "Energy", "alpha_spy": 2.0},
    ]
    stats = {row["group"]: row for row in group_stats(rows, "sector")}
    assert stats["Tech"]["n"] == 2
    assert stats["Tech"]["hit_rate"] == 50.0
    assert stats["Energy"]["median"] == pytest.approx(2.0)
