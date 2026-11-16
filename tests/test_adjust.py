from datetime import date

from apps.market.services.adjust import adjusted_closes


def test_adjusted_closes_applies_dividend_to_prior_days():
    prices = [(date(2026, 1, 1), 100.0), (date(2026, 1, 2), 101.0)]
    out = adjusted_closes(prices, [(date(2026, 1, 2), 1.0)])
    assert round(out[0][1], 4) == round(100.0 * (1 - 1.0 / 101.0), 4)
    assert out[1][1] == 101.0


def test_adjusted_closes_ignores_degenerate_dividend():
    prices = [(date(2026, 1, 1), 10.0)]
    out = adjusted_closes(prices, [(date(2026, 1, 1), 20.0)])
    assert out == [(date(2026, 1, 1), 10.0)]
