"""Tests del Bucle de Caza (F34) y del parser de universos locales (F34.3)."""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.core.management import call_command

from apps.core.services import ranking
from apps.core.utils.universe import read_tickers
from apps.supply_chain.services.tribunal import TribunalResult


def test_rank_survivors_buys_first_then_fcf_desc() -> None:
    rows = [
        {"symbol": "A", "verdict": "SELL", "fcfYieldTTM": 0.5},
        {"symbol": "B", "verdict": "BUY", "fcfYieldTTM": 0.09},
        {"symbol": "C", "verdict": "BUY", "fcfYieldTTM": 0.12},
        {"symbol": "D", "verdict": "UNPARSEABLE", "fcfYieldTTM": 0.99},
        {"symbol": "E", "verdict": "SKIP", "fcfYieldTTM": 0.99},
    ]
    ranked = ranking.rank_survivors(rows)
    assert [r["symbol"] for r in ranked] == ["C", "B", "A", "D", "E"]
    assert ranked[0]["fcfYieldTTM"] == 0.12


def test_rank_survivors_empty() -> None:
    assert ranking.rank_survivors([]) == []


@pytest.mark.django_db
def test_hunt_command_ranks_and_reports(monkeypatch, funnel_logs) -> None:
    survivors = [
        {
            "symbol": "GOOD",
            "fcfYieldTTM": 0.12,
            "grossProfitMarginTTM": 0.4,
            "debtToEquityTTM": 0.5,
        },
        {
            "symbol": "MEH",
            "fcfYieldTTM": 0.09,
            "grossProfitMarginTTM": 0.35,
            "debtToEquityTTM": 0.3,
        },
    ]

    def fake_tribunal(symbol, *, model=None):
        return TribunalResult(
            ticker=symbol,
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="SELL" if symbol == "GOOD" else "BUY",
            rationale=f"ratio de {symbol}",
        )

    monkeypatch.setattr("apps.core.services.pipeline.ensure_data", lambda t: [])
    monkeypatch.setattr("apps.core.management.commands.hunt.run_tribunal", fake_tribunal)
    monkeypatch.setattr("apps.market.services.screener.screen_market", lambda limit=100: survivors)
    out = StringIO()
    call_command("hunt", stdout=out)
    text = out.getvalue()
    assert "Supervivientes: 2 → Tribunal: 2" in text
    assert "CAZA" in text
    assert "Tribunales completos: 2/2" in text
    # MEH (BUY) debe rankear antes que GOOD (SELL): el rationale es único por fila
    assert text.index("ratio de MEH") < text.index("ratio de GOOD")
    # F35.1: telemetría del embudo en el log
    messages = [r.message for r in funnel_logs.records]
    assert "GOOD - Superó Screener" in messages
    assert "MEH - Superó Screener" in messages
    assert "GOOD - Veredicto: SELL" in messages
    assert "MEH - Veredicto: BUY" in messages
    # Fase 36: los veredictos quedan en memoria del Tribunal
    from apps.supply_chain.models import TribunalVerdict

    stored = TribunalVerdict.objects.filter(source="hunt").order_by("verdict")
    assert {r.verdict for r in stored} == {"BUY", "SELL"}
    assert all(r.company.ticker in {"GOOD", "MEH"} for r in stored)


def test_hunt_command_skips_broken_tickers(monkeypatch, funnel_logs) -> None:
    monkeypatch.setattr(
        "apps.market.services.screener.screen_market",
        lambda limit=100: [{"symbol": "ROTO", "fcfYieldTTM": 0.5}],
    )
    monkeypatch.setattr("apps.core.services.pipeline.ensure_data", lambda t: ["filings: boom"])

    def boom(symbol, *, model=None):
        raise AssertionError("el tribunal no debe ejecutarse si la ingesta falla")

    monkeypatch.setattr("apps.core.management.commands.hunt.run_tribunal", boom)
    out = StringIO()
    call_command("hunt", stdout=out)
    text = out.getvalue()
    assert "SKIP" in text
    assert "Tribunales completos: 0/1" in text
    skip_records = [r for r in funnel_logs.records if "- SKIP:" in r.message]
    assert any(
        r.levelname == "WARNING" and r.message.startswith("ROTO - SKIP:") for r in skip_records
    )


def test_hunt_command_tribunal_error_does_not_abort(monkeypatch) -> None:
    monkeypatch.setattr(
        "apps.market.services.screener.screen_market",
        lambda limit=100: [{"symbol": "FALLO", "fcfYieldTTM": 0.5}],
    )
    monkeypatch.setattr("apps.core.services.pipeline.ensure_data", lambda t: [])

    def boom(symbol, *, model=None):
        raise RuntimeError("LLM caído")

    monkeypatch.setattr("apps.core.management.commands.hunt.run_tribunal", boom)
    out = StringIO()
    call_command("hunt", stdout=out)
    text = out.getvalue()
    assert "ERROR FALLO" in text
    assert "Tribunales completos: 0/1" in text


# ---------------------------------------------------------------- F34.3 parser


def test_read_tickers_json_flat_list(tmp_path) -> None:
    f = tmp_path / "u.json"
    f.write_text(json.dumps(["msft", "aapl", "", "X" * 20, "AAPL"]), encoding="utf-8")
    assert read_tickers(str(f)) == ["MSFT", "AAPL"]


def test_read_tickers_json_golden_set_shape(tmp_path) -> None:
    f = tmp_path / "u.json"
    f.write_text(
        json.dumps({"tickers": [{"ticker": "MSFT", "expected": ["BUY"]}, {"ticker": "AAPL"}]}),
        encoding="utf-8",
    )
    assert read_tickers(str(f)) == ["MSFT", "AAPL"]


def test_read_tickers_json_dict_of_strings(tmp_path) -> None:
    f = tmp_path / "u.json"
    f.write_text(json.dumps({"tickers": ["msft", "aapl"]}), encoding="utf-8")
    assert read_tickers(str(f)) == ["MSFT", "AAPL"]


def test_read_tickers_json_unknown_shape_raises(tmp_path) -> None:
    f = tmp_path / "u.json"
    f.write_text(json.dumps({"foo": 1}), encoding="utf-8")
    with pytest.raises(ValueError, match="tickers"):
        read_tickers(str(f))


def test_read_tickers_txt_with_comments(tmp_path) -> None:
    f = tmp_path / "u.txt"
    f.write_text("MSFT\n# comentario\n  aapl  \n\n" + "x" * 30 + "\n", encoding="utf-8")
    assert read_tickers(str(f)) == ["MSFT", "AAPL"]


def test_read_tickers_csv_first_column(tmp_path) -> None:
    f = tmp_path / "u.csv"
    f.write_text("MSFT,Microsoft\nAAPL,Apple\n", encoding="utf-8")
    assert read_tickers(str(f)) == ["MSFT", "AAPL"]


def test_hunt_universe_file_json(monkeypatch, tmp_path) -> None:
    captured: dict[str, list[str]] = {}

    def fake_from_universe(tickers):
        captured["tickers"] = tickers
        return []

    monkeypatch.setattr("apps.market.services.screener.screen_from_universe", fake_from_universe)
    f = tmp_path / "u.json"
    f.write_text(json.dumps({"tickers": ["MSFT", "AAPL"]}), encoding="utf-8")
    call_command("hunt", "--universe-file", str(f), stdout=StringIO())
    assert captured["tickers"] == ["MSFT", "AAPL"]
