"""Tests del radar geopolítico (SearXNG interno) — funciones puras con fetcher inyectado."""

import httpx

# Early binding: el import a nivel módulo congela la función ANTES de que
# el autouse _no_searxng del conftest la stubee — estos tests prueban la
# función real vía respx. NO convertir a import tardío (perdería el
# original y el stub del conftest los silenciaría).
from apps.market.services.news import MAX_RESULTS, get_company_news

SEARXNG_URL = "http://searxng:8080/search"


def _response(payload: dict) -> httpx.Response:
    return httpx.Response(200, json=payload)


def _item(title: str, url: str, snippet: str = "") -> dict:
    return {"title": title, "url": url, "snippet": snippet, "content": ""}


class TestGetCompanyNews:
    def test_returns_up_to_seven_results(self) -> None:
        payload = {"results": [_item(f"T {i}", f"http://x/{i}") for i in range(10)]}
        fetcher = lambda url: _response(payload)  # noqa: E731
        news = get_company_news("AAPL", "Apple Inc.", fetcher=fetcher)
        assert len(news) == MAX_RESULTS
        assert news[0] == {
            "title": "T 0",
            "snippet": "",
            "url": "http://x/0",
        }

    def test_uses_company_name_in_query(self, respx_mock) -> None:
        route = respx_mock.get(SEARXNG_URL).mock(return_value=_response({"results": []}))
        get_company_news("AAPL", "Apple Inc.")
        assert "Apple%20Inc." in str(route.calls[0].request.url)
        assert "tariffs" in str(route.calls[0].request.url)

    def test_network_error_returns_empty(self, respx_mock) -> None:
        respx_mock.get(SEARXNG_URL).mock(side_effect=httpx.ConnectError("down"))
        assert get_company_news("AAPL", "Apple Inc.") == []

    def test_non_json_response_returns_empty(self, respx_mock) -> None:
        respx_mock.get(SEARXNG_URL).mock(return_value=httpx.Response(200, text="<html>"))
        assert get_company_news("AAPL", "Apple Inc.") == []

    def test_empty_results_returns_empty(self, respx_mock) -> None:
        respx_mock.get(SEARXNG_URL).mock(return_value=_response({"results": []}))
        assert get_company_news("AAPL", "Apple Inc.") == []

    def test_fallback_to_ticker_when_name_empty(self, respx_mock) -> None:
        route = respx_mock.get(SEARXNG_URL).mock(return_value=_response({"results": []}))
        get_company_news("AAPL", "")
        assert "AAPL" in str(route.calls[0].request.url)
