import json
from types import SimpleNamespace

from django.core.management import call_command


def _result(ticker: str) -> SimpleNamespace:
    return SimpleNamespace(
        ticker=ticker,
        verdict="BUY",
        confidence=0.7,
        estimated_cost=0.01,
        grounding_score=0.9,
        rationale="r",
        model="m",
        quant="q",
        supply="s",
        geopolitical="g",
        devil="d",
    )


def test_llm_experiment_writes_rows(monkeypatch, tmp_path) -> None:
    seen: dict = {}

    def fake_tribunal(ticker, **kwargs):
        seen.update(kwargs)
        return _result(ticker)

    monkeypatch.setattr(
        "apps.supply_chain.management.commands.llm_experiment.run_tribunal",
        fake_tribunal,
    )
    monkeypatch.setattr(
        "apps.supply_chain.management.commands.llm_experiment.record_verdict",
        lambda result, **kwargs: None,
    )
    output = tmp_path / "experiment.json"
    call_command(
        "llm_experiment",
        "--tickers",
        "MSFT",
        "--versions",
        "v3",
        "--output",
        str(output),
    )
    payload = json.loads(output.read_text())
    assert len(payload["rows"]) == 1
    assert payload["rows"][0]["ticker"] == "MSFT"
    assert payload["rows"][0]["confidence"] == 0.7
    assert seen["use_memory"] is False


def test_llm_experiment_rejects_unknown_version(monkeypatch, tmp_path) -> None:
    output = tmp_path / "experiment.json"
    call_command(
        "llm_experiment",
        "--tickers",
        "MSFT",
        "--versions",
        "v9",
        "--output",
        str(output),
    )
    assert not output.exists()


def test_llm_experiment_records_ticker_error(monkeypatch, tmp_path) -> None:
    def boom(ticker, **kwargs):
        raise RuntimeError("LLM caído")

    monkeypatch.setattr(
        "apps.supply_chain.management.commands.llm_experiment.run_tribunal",
        boom,
    )
    output = tmp_path / "experiment.json"
    # El comando captura la excepción por ticker y escribe el JSON igualmente.
    call_command("llm_experiment", "--tickers", "MSFT", "--output", str(output))
    payload = json.loads(output.read_text())
    assert payload["rows"][0]["error"] == "LLM caído"
