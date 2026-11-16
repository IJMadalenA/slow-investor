from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

from apps.core.services import llm
from apps.core.services.llm import collect_usage
from apps.core.services.pricing import usage_cost


def test_collect_usage_crosses_threads() -> None:
    def record() -> None:
        collector = llm._USAGE.get()
        assert collector is not None
        collector.append({"model": "m", "usage": {}})

    with collect_usage() as usage:
        ctx = copy_context()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(ctx.run, record).result()
    assert usage == [{"model": "m", "usage": {}}]


def test_usage_cost_does_not_double_charge_cached_tokens(monkeypatch) -> None:
    monkeypatch.setattr(
        "apps.core.services.pricing.fetch_pricing",
        lambda: {"m": {"prompt": 1e-6, "completion": 2e-6, "cache_read": 1e-7}},
    )
    records = [
        {
            "model": "m",
            "usage": {
                "prompt_tokens": 1000,
                "completion_tokens": 0,
                "prompt_tokens_details": {"cached_tokens": 400},
            },
        }
    ]
    assert round(usage_cost(records), 8) == 0.00064


def test_usage_cost_sums_tokens(monkeypatch) -> None:
    monkeypatch.setattr(
        "apps.core.services.pricing.fetch_pricing",
        lambda: {"m": {"prompt": 1e-6, "completion": 2e-6, "cache_read": 1e-7}},
    )
    records = [{"model": "m", "usage": {"prompt_tokens": 1000, "completion_tokens": 500}}]
    assert usage_cost(records) == 0.002


def test_usage_cost_unknown_model_is_zero(monkeypatch) -> None:
    monkeypatch.setattr("apps.core.services.pricing.fetch_pricing", dict)
    assert usage_cost([{"model": "nope", "usage": {"prompt_tokens": 10}}]) == 0.0
