"""F62 — regresión del crash de calendario y del filtro de universo.

Raíz del incidente: `_projected_ex_date` llamaba `statistics.median([])`
cuando una empresa de la watchlist post-sweep tenía UN solo pago de
dividendo → PANORAMA y CALENDARIO 500 en cada carga.
"""

from datetime import date, timedelta

import pytest

from apps.core.services.universe import active_universe
from apps.market.services.calendar import _projected_ex_date, upcoming_events
from apps.supply_chain.services.tribunal import BUY_LEVELS_STRONG


@pytest.mark.parametrize(
    ("payments", "expected"),
    [
        ([], (None, None)),  # cero pagos
        ([date(2026, 5, 1)], (None, None)),  # un solo pago → median([]) antes
        (
            [date(2025, 5, 1), date(2026, 5, 1)],
            (date(2026, 5, 1) + timedelta(days=365), 365.0),
        ),  # dos pagos anuales → proyección
        ([date(2026, 5, 1), date(2026, 5, 1)], (None, None)),  # fechas idénticas
        # mezcla: gaps 30d y 365d → annual_gaps=[365] existe → proyecta
        (
            [date(2025, 5, 1), date(2025, 5, 31), date(2026, 5, 31)],
            (date(2026, 5, 31) + timedelta(days=365), 365.0),
        ),
    ],
)
def test_projected_ex_date_edge_cases(payments, expected) -> None:
    assert _projected_ex_date(payments) == expected


@pytest.mark.django_db
def test_calendar_upcoming_events_with_single_payment_company(db) -> None:
    """La watchlist post-sweep incluye una empresa con UN pago → sin 500."""
    from apps.core.services.margin_watch import build_watchlist
    from apps.filings.models import Company
    from apps.market.models import DividendPayment
    from apps.supply_chain.services.tribunal import TribunalResult
    from apps.supply_chain.services.verdict_store import record_verdict

    solo = Company.objects.create(ticker="SOLO1", exchange="NASDAQ")
    DividendPayment.objects.create(company=solo, ex_date=date(2026, 6, 1), amount=1.25)
    record_verdict(
        TribunalResult(
            ticker="SOLO1",
            quant="t",
            supply="t",
            geopolitical="t",
            devil="t",
            verdict="BUY",
            rationale="regresión F62",
            model="test",
        ),
        source="drill",
    )
    assert "SOLO1" in build_watchlist()
    # antes del guard: StatisticsError en esta línea
    events = upcoming_events(days_ahead=45)
    assert "dividends" in events


@pytest.mark.django_db
def test_universe_filters_verdict_level_by_strong_buy(db) -> None:
    """F62 (b): solo BUY/STRONG_BUY <180d ingiere; SPECULATIVE_BUY/SELL fuera."""
    from apps.supply_chain.services.tribunal import TribunalResult
    from apps.supply_chain.services.verdict_store import record_verdict

    for ticker, verdict in (
        ("OKBUY1", "BUY"),
        ("SPECL1", "SPECULATIVE_BUY"),
        ("TOXIC1", "TOXIC"),
    ):
        record_verdict(
            TribunalResult(
                ticker=ticker,
                quant="t",
                supply="t",
                geopolitical="t",
                devil="t",
                verdict=verdict,
                rationale="test nivel",
                model="test",
            ),
            source="drill",
        )
    tickers = set(active_universe()["tickers"])
    assert "OKBUY1" in tickers
    assert "SPECL1" not in tickers
    assert "TOXIC1" not in tickers

    # last-wins: un SELL posterior expulsa aunque hubiera BUY antes
    record_verdict(
        TribunalResult(
            ticker="OKBUY1",
            quant="t",
            supply="t",
            geopolitical="t",
            devil="t",
            verdict="SELL",
            rationale="degradación posterior",
            model="test",
        ),
        source="drill",
    )
    assert "OKBUY1" not in set(active_universe()["tickers"])
    assert {"STRONG_BUY", "BUY"} == BUY_LEVELS_STRONG


@pytest.mark.django_db
def test_upcoming_events_queries_constant_independent_of_watchlist_size(db) -> None:
    """C1: el N+1 (4 queries x empresa) muere — el conteo de queries es
    idéntico con 10 o con 100 empresas de watchlist."""
    from django.db import connection, reset_queries
    from django.test.utils import CaptureQueriesContext

    from apps.filings.models import Company
    from apps.market.models import DividendPayment

    def seed(n: int) -> None:
        for i in range(n):
            ticker = f"BULK{i:03d}"
            c, _ = Company.objects.get_or_create(ticker=ticker, defaults={"exchange": "NASDAQ"})
            DividendPayment.objects.get_or_create(
                company=c, ex_date=date(2026, 5, 1), defaults={"amount": 1.0}
            )
            DividendPayment.objects.get_or_create(
                company=c, ex_date=date(2025, 5, 1), defaults={"amount": 1.0}
            )

    def measure() -> int:
        reset_queries()
        with CaptureQueriesContext(connection) as ctx:
            upcoming_events(days_ahead=45)
        return len(ctx.captured_queries)

    # watchlist externa (manual): SOLO1 + 10 BULK — measure() con 10
    seed(10)
    n_small = measure()

    # 90 más → watchlist 101
    seed(90)
    reset_queries()
    with CaptureQueriesContext(connection) as ctx:
        upcoming_events(days_ahead=45)
    n_big = len(ctx.captured_queries)

    assert n_big == n_small, f"N+1 vivo: {n_small} queries con 10 vs {n_big} con 100"
    # la carga completa (incluida build_watchlist) cabe en un puñado fijo
    assert n_small <= 8
