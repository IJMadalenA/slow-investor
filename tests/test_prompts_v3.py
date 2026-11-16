from apps.supply_chain.services.prompts_v3 import V3_PROMPTS
from apps.supply_chain.services.tribunal import load_prompts


def test_v3_prompts_are_complete() -> None:
    assert set(V3_PROMPTS) == {"quant", "supply", "geo", "devil", "replica", "cio"}
    assert "CONFIDENCE:" in V3_PROMPTS["cio"]["text"]
    assert "CITATIONS:" in V3_PROMPTS["cio"]["text"]
    assert "UNVERIFIED" in V3_PROMPTS["quant"]["system"]


def test_load_prompts_versions_differ() -> None:
    assert load_prompts("v3")["cio"]["text"] == V3_PROMPTS["cio"]["text"]
    assert load_prompts("v2")["cio"]["text"] != V3_PROMPTS["cio"]["text"]
