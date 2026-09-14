"""Tests de la CLI de calibración del Tribunal (Fase 35.2, blindaje de calibrate_tribunal)."""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import call_command

from apps.supply_chain.services.tribunal import TribunalResult

CMD = "apps.supply_chain.management.commands.calibrate_tribunal"


def _result(ticker: str, verdict: str) -> TribunalResult:
    return TribunalResult(
        ticker=ticker,
        quant="informe cuantitativo suficientemente largo",
        supply="auditoría de suministro suficientemente larga",
        geopolitical="parte geopolítico suficientemente largo",
        devil="ataque del diablo suficientemente largo",
        verdict=verdict,
        rationale=f"sentencia de {ticker}",
    )


def test_calibrate_requires_ticker_or_batch() -> None:
    with pytest.raises(SystemExit) as exc:
        call_command("calibrate_tribunal", stderr=StringIO())
    assert exc.value.code == 1


def test_calibrate_ticker_not_in_golden_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{CMD}.load_golden_set",
        lambda path: [{"ticker": "MSFT", "expected": ["BUY"], "category": "bunker"}],
    )
    err = StringIO()
    with pytest.raises(SystemExit) as exc:
        call_command("calibrate_tribunal", "--ticker", "NOPE", stderr=err)
    assert exc.value.code == 1
    assert "NOPE" in err.getvalue()


def test_calibrate_single_ticker_pass_with_verbose(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{CMD}.load_golden_set",
        lambda path: [{"ticker": "MSFT", "expected": ["BUY"], "category": "bunker"}],
    )
    monkeypatch.setattr("apps.core.services.pipeline.ensure_data", lambda ticker: [])
    captured: dict = {}

    def fake_tribunal(ticker: str, *, model=None, use_memory=True):
        captured["use_memory"] = use_memory
        return _result(ticker, "STRONG_BUY")

    monkeypatch.setattr(f"{CMD}.run_tribunal", fake_tribunal)
    out = StringIO()
    call_command("calibrate_tribunal", "--ticker", "MSFT", "--verbose", stdout=out)
    text = out.getvalue()
    assert "PASS" in text
    assert "sentencia de MSFT" in text  # --verbose imprime el RATIONALE
    assert "Total evaluados: 1" in text
    assert "Accuracy: 100.0%" in text


def test_calibrate_exempt_from_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fase 74: el golden set corre con use_memory=False (reproducibilidad)."""
    monkeypatch.setattr(
        f"{CMD}.load_golden_set",
        lambda path: [{"ticker": "MSFT", "expected": ["BUY"], "category": "bunker"}],
    )
    monkeypatch.setattr("apps.core.services.pipeline.ensure_data", lambda ticker: [])
    captured: dict = {}

    def fake_tribunal(ticker: str, *, model=None, use_memory=True):
        captured["use_memory"] = use_memory
        return _result(ticker, "STRONG_BUY")

    monkeypatch.setattr(f"{CMD}.run_tribunal", fake_tribunal)
    call_command("calibrate_tribunal", "--ticker", "MSFT", stdout=StringIO())
    assert captured["use_memory"] is False


def test_calibrate_batch_reports_skips_matrix_and_fn(monkeypatch: pytest.MonkeyPatch) -> None:
    golden = [
        {"ticker": "GOOD", "expected": ["SELL"], "category": "value_trap"},
        {"ticker": "BAD", "expected": ["BUY"], "category": "bunker"},
        {"ticker": "TRAP", "expected": ["SELL"], "category": "value_trap"},
        {"ticker": "SKIPDATA", "expected": ["BUY"], "category": "bunker"},
        {"ticker": "SKIPLLM", "expected": ["BUY"], "category": "bunker"},
    ]
    monkeypatch.setattr(f"{CMD}.load_golden_set", lambda path: golden)

    def fake_ingest(ticker: str) -> list[str]:
        return ["filings: boom"] if ticker == "SKIPDATA" else []

    monkeypatch.setattr("apps.core.services.pipeline.ensure_data", fake_ingest)

    def fake_tribunal(ticker: str, *, model=None, use_memory=True):
        if ticker == "GOOD":
            return _result(ticker, "SELL")
        if ticker == "BAD":
            return _result(ticker, "TOXIC")
        if ticker == "TRAP":
            return _result(ticker, "BUY")
        raise RuntimeError("LLM caído")

    monkeypatch.setattr(f"{CMD}.run_tribunal", fake_tribunal)

    out = StringIO()
    call_command("calibrate_tribunal", "--batch", "--verbose", stdout=out)
    text = out.getvalue()
    assert "SKIP SKIPDATA: filings: boom" in text
    assert "SKIP SKIPLLM: LLM caído" in text
    assert "PASS" in text  # GOOD
    assert "FAIL" in text  # BAD y TRAP
    assert "sentencia de BAD" in text  # --verbose + TOXIC imprime también el informe Quant
    assert "INFORME QUANT" in text
    assert "Total evaluados: 3 | Skipped: 2" in text
    assert "Accuracy: 33.3%" in text
    assert "Tasa FN (SELL contra BUY): 33.3%" in text
    assert "Falso negativo: BAD" in text
    assert "ERROR CRÍTICO: FP grave en TRAP" in text
