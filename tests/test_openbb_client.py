import pytest
from django.core.cache import cache
from django.test import override_settings

from apps.core.services.client import PayloadInvalidError, UpstreamError, fetch_cached
from apps.core.services.sec import get_company_filings

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@override_settings(CACHES=LOCMEM)
def test_cache_hit_skips_fetcher():
    cache.clear()
    calls = {"n": 0}

    def fetcher() -> dict[str, int]:
        calls["n"] += 1
        return {"data": 1}

    assert fetch_cached("key", fetcher) == {"data": 1}
    assert fetch_cached("key", fetcher) == {"data": 1}
    assert calls["n"] == 1


@override_settings(CACHES=LOCMEM)
def test_retries_then_succeeds():
    cache.clear()
    state = {"n": 0}

    def fetcher() -> dict[str, bool]:
        state["n"] += 1
        if state["n"] < 3:
            raise ConnectionError("upstream down")
        return {"ok": True}

    assert fetch_cached("key", fetcher, base_delay=0) == {"ok": True}
    assert state["n"] == 3


@override_settings(CACHES=LOCMEM)
def test_raises_upstream_error_after_retries():
    cache.clear()

    def fetcher() -> dict[str, int]:
        raise ConnectionError("upstream down")

    with pytest.raises(UpstreamError):
        fetch_cached("key", fetcher, base_delay=0)


@override_settings(CACHES=LOCMEM)
def test_none_payload_raises_payload_invalid():
    cache.clear()

    def fetcher() -> None:
        return None

    with pytest.raises(PayloadInvalidError):
        fetch_cached("key", fetcher, base_delay=0)


@override_settings(CACHES=LOCMEM)
def test_sec_filings_wrapper_uses_cache():
    cache.clear()
    calls = {"n": 0}

    def fetcher() -> list[dict[str, str]]:
        calls["n"] += 1
        return [{"accession_number": "0001"}]

    first = get_company_filings("aapl", fetcher=fetcher)
    second = get_company_filings("aapl", fetcher=fetcher)
    assert first == second == [{"accession_number": "0001"}]
    assert calls["n"] == 1
