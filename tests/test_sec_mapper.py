"""Tests del mapeador determinista ticker -> CIK (F26.2)."""

from __future__ import annotations

import httpx
import respx

from apps.core.services import sec_mapper
from apps.core.services.sec_mapper import ticker_to_cik


def test_ticker_to_cik_maps_and_zero_fills(monkeypatch) -> None:
    monkeypatch.setattr(sec_mapper, "load_sec_tickers", lambda: {"AAPL": "0000320193"})
    assert ticker_to_cik("aapl") == "0000320193"


def test_ticker_to_cik_falls_back_to_symbol(monkeypatch) -> None:
    monkeypatch.setattr(sec_mapper, "load_sec_tickers", dict)
    assert ticker_to_cik("WBA") == "WBA"


@respx.mock
def test_load_sec_tickers_downloads_with_user_agent(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sec_mapper, "CACHE_PATH", tmp_path / "sec_tickers.json")
    payload = {
        "0": {"ticker": "AAPL", "cik_str": 320193},
        "1": {"ticker": "MSFT", "cik_str": 789019},
    }
    route = respx.get(sec_mapper.SEC_TICKERS_URL).mock(
        return_value=httpx.Response(200, json=payload)
    )
    mapping = sec_mapper.load_sec_tickers()
    assert mapping == {"AAPL": "0000320193", "MSFT": "0000789019"}
    assert route.called
    assert route.calls[0].request.headers["User-Agent"] == "SlowInvestor slowinvestor@example.com"
    assert sec_mapper.CACHE_PATH.exists()
    # Segunda llamada usa caché: sin nueva petición HTTP.
    assert sec_mapper.load_sec_tickers() == mapping
    assert route.call_count == 1


@respx.mock
def test_load_sec_tickers_download_failure_returns_empty(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sec_mapper, "CACHE_PATH", tmp_path / "sec_tickers.json")
    respx.get(sec_mapper.SEC_TICKERS_URL).mock(return_value=httpx.Response(403))
    assert sec_mapper.load_sec_tickers() == {}
