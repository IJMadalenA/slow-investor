"""Tests del screener cuantitativo (F32): FMP directo + degradación 402/429."""

from __future__ import annotations

from io import StringIO

import httpx
import pytest
import respx
from django.core.management import call_command
from django.test import override_settings

from apps.market.services import screener as svc

SCREENER_URL = "https://financialmodelingprep.com/api/v3/stock-screener"
METRICS_URL = "https://financialmodelingprep.com/api/v3/key-metrics-ttm/AAPL"


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    from django.core.cache import cache

    cache.clear()


@override_settings(FMP_API_KEY="test-fmp-key")
@respx.mock
def test_screen_market_api_side_filters() -> None:
    respx.get(SCREENER_URL).mock(
        return_value=httpx.Response(
            200, json=[{"symbol": "AAPL", "marketCap": 3e12, "price": 200.0}]
        )
    )
    rows = svc.screen_market(limit=100)
    assert rows[0]["symbol"] == "AAPL"
    request = respx.calls[0].request
    url = str(request.url)
    assert "fcfYieldMoreThan=0.08" in url
    assert "debtToEquityLowerThan=1" in url
    assert "revenueGrowthMoreThan=0.1" in url
    assert "grossProfitMarginMoreThan=0.3" in url
    assert "marketCapMoreThan=300000000" in url
    assert "isActivelyTrading=true" in url
    assert "isEtf=false" in url
    assert "exchange=NYSE%2CNASDAQ" in url or "exchange=NYSE" in url
    assert "apikey=test-fmp-key" in url


@override_settings(FMP_API_KEY="test-fmp-key")
@respx.mock
def test_screen_market_degrades_to_post_filter(monkeypatch) -> None:
    monkeypatch.setattr(svc.time, "sleep", lambda s: None)
    respx.get(SCREENER_URL).mock(
        side_effect=[
            httpx.Response(402, text="Premium endpoint"),
            httpx.Response(
                200,
                json=[
                    {"symbol": "GOOD", "marketCap": 5e9, "price": 50.0},
                    {"symbol": "BAD", "marketCap": 2e9, "price": 20.0},
                ],
            ),
        ]
    )
    respx.get("https://financialmodelingprep.com/api/v3/key-metrics-ttm/GOOD").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "fcfYieldTTM": 0.12,
                    "debtToEquityTTM": 0.5,
                    "revenueGrowthTTMYoy": 0.15,
                    "grossProfitMarginTTM": 0.4,
                }
            ],
        )
    )
    respx.get("https://financialmodelingprep.com/api/v3/key-metrics-ttm/BAD").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "fcfYieldTTM": 0.03,
                    "debtToEquityTTM": 2.0,
                    "revenueGrowthTTMYoy": 0.05,
                    "grossProfitMarginTTM": 0.2,
                }
            ],
        )
    )
    rows = svc.screen_market(limit=100)
    assert [r["symbol"] for r in rows] == ["GOOD"]
    assert rows[0]["fcfYieldTTM"] == 0.12


@override_settings(FMP_API_KEY="test-fmp-key")
@respx.mock
def test_screen_market_total_unavailable() -> None:
    respx.get(SCREENER_URL).mock(
        side_effect=[httpx.Response(402, text="Premium"), httpx.Response(402, text="Premium")]
    )
    with pytest.raises(svc.ScreenerUnavailableError):
        svc.screen_market(limit=100)


@override_settings(FMP_API_KEY="test-fmp-key")
@respx.mock
def test_enrich_metrics_rate_limited(monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(svc.time, "sleep", lambda s: sleeps.append(s))
    respx.get(METRICS_URL).mock(return_value=httpx.Response(200, json=[{"fcfYieldTTM": 0.09}]))
    out = svc.enrich_metrics(["AAPL"])
    assert out["AAPL"]["fcfYieldTTM"] == 0.09
    assert sleeps == [svc.RATE_LIMIT_DELAYS["fmp"]]


@override_settings(FMP_API_KEY="test-fmp-key")
def test_screen_market_command_output(monkeypatch) -> None:
    monkeypatch.setattr(
        "apps.market.management.commands.screen_market.screen_market",
        lambda limit=100: [{"symbol": "AAPL", "marketCap": 3e12}],
    )
    monkeypatch.setattr(
        "apps.market.management.commands.screen_market.enrich_metrics",
        lambda tickers: {
            "AAPL": {
                "fcfYieldTTM": 0.09,
                "debtToEquityTTM": 0.4,
                "grossProfitMarginTTM": 0.45,
                "revenueGrowthTTMYoy": 0.12,
            }
        },
    )
    out = StringIO()
    call_command("screen_market", stdout=out)
    text = out.getvalue()
    assert "JOYAS OCULTAS" in text
    assert "AAPL" in text
    assert "9.0%" in text
    assert "Universo: 100 → Supervivientes: 1" in text


@override_settings(FMP_API_KEY="test-fmp-key")
@respx.mock
def test_screen_from_universe_applies_filters(monkeypatch) -> None:
    monkeypatch.setattr(svc.time, "sleep", lambda s: None)
    respx.get("https://financialmodelingprep.com/api/v3/key-metrics-ttm/GOOD").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "fcfYieldTTM": 0.11,
                    "debtToEquityTTM": 0.6,
                    "revenueGrowthTTMYoy": 0.14,
                    "grossProfitMarginTTM": 0.35,
                }
            ],
        )
    )
    respx.get("https://financialmodelingprep.com/api/v3/key-metrics-ttm/MEH").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "fcfYieldTTM": 0.02,
                    "debtToEquityTTM": 1.8,
                    "revenueGrowthTTMYoy": 0.03,
                    "grossProfitMarginTTM": 0.2,
                }
            ],
        )
    )
    rows = svc.screen_from_universe(["GOOD", "MEH"])
    assert [r["symbol"] for r in rows] == ["GOOD"]


@override_settings(FMP_API_KEY="test-fmp-key")
def test_screen_market_command_universe_file(tmp_path, monkeypatch) -> None:
    universe = tmp_path / "universe.txt"
    universe.write_text("AAPL\n# comentario\n  msft\n")
    monkeypatch.setattr(
        "apps.market.management.commands.screen_market.screen_from_universe",
        lambda tickers: [
            {
                "symbol": "AAPL",
                "fcfYieldTTM": 0.09,
                "debtToEquityTTM": 0.4,
                "grossProfitMarginTTM": 0.45,
                "revenueGrowthTTMYoy": 0.12,
                "marketCapTTM": 3e12,
            }
        ],
    )
    monkeypatch.setattr(
        "apps.market.management.commands.screen_market.enrich_metrics",
        lambda tickers: {
            "AAPL": {
                "fcfYieldTTM": 0.09,
                "debtToEquityTTM": 0.4,
                "grossProfitMarginTTM": 0.45,
                "revenueGrowthTTMYoy": 0.12,
            }
        },
    )
    out = StringIO()
    call_command("screen_market", universe_file=str(universe), stdout=out)
    text = out.getvalue()
    assert "Universo local: 2 tickers" in text
    assert "JOYAS OCULTAS" in text
    assert "AAPL" in text
