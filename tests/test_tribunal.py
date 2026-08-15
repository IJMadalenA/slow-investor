"""Tests estructurales y de unidad para la calibración del Tribunal (F23)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx
from django.test import override_settings

from apps.filings.models import Company
from apps.filings.services.document import FilingContext
from apps.fundamentals.services.scoring import ScoringSnapshot
from apps.supply_chain.services import tribunal as tvl

GOLDEN_SET = Path(__file__).resolve().parent / "fixtures" / "golden_set.json"

LLM_URL = "http://llm.test/chat/completions"
LLM_SETTINGS = override_settings(
    OPENROUTER_API_KEY="test-key",
    OPENROUTER_BASE_URL="http://llm.test",
    OPENROUTER_MODEL="deepseek/deepseek-v4-flash",
)


def _ok(payload: dict) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})


@pytest.fixture
def golden() -> list[dict]:
    return tvl.load_golden_set(GOLDEN_SET)


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="MSFT", name="Microsoft Corporation")


# ---------------------------------------------------------------- golden set


def test_golden_set_loads_46_unique_tickers(golden) -> None:
    tickers = [e["ticker"] for e in golden]
    assert len(tickers) == 46
    assert len(set(tickers)) == 46
    for entry in golden:
        assert entry["expected"][0] in tvl.SIX_LEVELS
        assert entry["expected"][1] in tvl.SIX_LEVELS
        assert entry["category"] in {"bunker", "asymmetric_growth", "dinosaur", "zombie"}


def test_golden_set_category_counts(golden) -> None:
    counts = dict.fromkeys(("bunker", "asymmetric_growth", "dinosaur", "zombie"), 0)
    for entry in golden:
        counts[entry["category"]] += 1
    assert counts == {"bunker": 16, "asymmetric_growth": 8, "dinosaur": 12, "zombie": 10}


def test_golden_set_brk_normalized(golden) -> None:
    brk = next(e for e in golden if e["ticker"].startswith("BRK"))
    assert brk["ticker"] == "BRK-B"


# ---------------------------------------------------------------- adyacencia


def test_adjacency_neighbors() -> None:
    assert tvl.ADJACENCY["STRONG_BUY"] == {"STRONG_BUY", "BUY"}
    assert tvl.ADJACENCY["TOXIC"] == {"SELL", "TOXIC"}
    assert "SPECULATIVE_BUY" in tvl.ADJACENCY["BUY"]
    assert "SPECULATIVE_BUY" not in tvl.ADJACENCY["STRONG_BUY"]


def test_compare_verdict_exact_pass() -> None:
    assert tvl.compare_verdict("STRONG_BUY", ["STRONG_BUY", "BUY"])["pass"] is True


def test_compare_verdict_secondary_pass() -> None:
    assert tvl.compare_verdict("BUY", ["STRONG_BUY", "BUY"])["pass"] is True


def test_compare_verdict_adjacent_pass() -> None:
    # SELL es vecino de WEAK_SELL (primario) aunque no esté en expected.
    assert tvl.compare_verdict("SELL", ["WEAK_SELL", "TOXIC"])["pass"] is True


def test_compare_verdict_fail() -> None:
    result = tvl.compare_verdict("SPECULATIVE_BUY", ["STRONG_BUY", "BUY"])
    assert result["pass"] is False


def test_compare_verdict_fp_grave() -> None:
    result = tvl.compare_verdict("BUY", ["TOXIC", "SELL"])
    assert result["pass"] is False
    assert result["fp_grave"] is True


def test_compare_verdict_fn() -> None:
    result = tvl.compare_verdict("TOXIC", ["BUY", "STRONG_BUY"])
    assert result["fn"] is True


# ---------------------------------------------------------------- matriz


def test_confusion_matrix_synthetic() -> None:
    rows = [
        {"ticker": "A", "pass": True, "fp_grave": False, "fn": False},
        {"ticker": "B", "pass": False, "fp_grave": True, "fn": False},
        {"ticker": "C", "pass": False, "fp_grave": False, "fn": True},
        {"ticker": "D", "pass": True, "fp_grave": False, "fn": False},
    ]
    matrix = tvl.confusion_matrix(rows)
    assert matrix["total"] == 4
    assert matrix["accuracy"] == 0.5
    assert matrix["fp_rate"] == 0.25
    assert matrix["fn_rate"] == 0.25
    assert matrix["fp_tickers"] == ["B"]
    assert matrix["fn_tickers"] == ["C"]


# ---------------------------------------------------------------- prompts


def test_load_prompts_reads_workflow_json() -> None:
    prompts = tvl.load_prompts()
    for name in (
        "Quant Analyst",
        "Supply Auditor",
        "Geopolitical Analyst",
        "Devil's Advocate",
        "CIO Verdict",
    ):
        assert prompts[name]["system"]
        assert prompts[name]["text"]
    assert "VERDICT:" in prompts["CIO Verdict"]["text"]
    assert "STRONG_BUY" in prompts["CIO Verdict"]["system"]


def test_sub_ticker_and_reports() -> None:
    text = "ticker: {{ $('Validate Ticker').item.json.ticker }}"
    assert tvl._sub_ticker(text, "AAPL") == "ticker: AAPL"
    reports = tvl._sub_reports(
        "q={{ $('Quant Analyst').item.json.output }} "
        'd={{ $("Devil\'s Advocate").item.json.output }}',
        "Q",
        "S",
        "G",
        "D",
    )
    assert reports == "q=Q d=D"


def test_parse_cio_output() -> None:
    verdict, rationale = tvl._parse_cio_output(
        "VERDICT: SPECULATIVE_BUY\nRATIONALE: búnker escondido"
    )
    assert verdict == "SPECULATIVE_BUY"
    assert rationale == "búnker escondido"


# ---------------------------------------------------------------- tribunal


@override_settings(
    OPENROUTER_API_KEY="test-key",
    OPENROUTER_BASE_URL="http://llm.test",
    OPENROUTER_MODEL="deepseek/deepseek-v4-flash",
)
def test_run_tribunal_happy(db, company, monkeypatch) -> None:
    from apps.fundamentals.services.scoring import ScoringSnapshot, scoring_snapshot
    from apps.market.services import valuation as valuation_svc

    snapshot = ScoringSnapshot(
        period_end=date(2025, 6, 30),
        previous_period_end=date(2024, 6, 30),
        current={},
        previous={},
        market_cap=1_000_000_000.0,
    )
    monkeypatch.setattr(scoring_snapshot, "__module__", "apps.fundamentals.services.scoring")
    monkeypatch.setattr(
        "apps.fundamentals.services.scoring.scoring_snapshot", lambda company: snapshot
    )
    monkeypatch.setattr(
        valuation_svc, "valuation_snapshot", lambda company: {"price": 200.0, "pe_ratio": 30.0}
    )
    fake_context = FilingContext(
        ticker="MSFT",
        accession_number="acc",
        form_type="10-K",
        filing_date=date(2025, 6, 30),
        primary_document="msft.htm",
        sections={"business": "negocio real", "risk_factors": "riesgos reales"},
        char_counts={},
    )
    monkeypatch.setattr(
        "apps.filings.services.document.get_latest_annual_context", lambda ticker: fake_context
    )
    monkeypatch.setattr("apps.market.services.news.get_company_news", lambda ticker, name=None: [])

    with respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(
            side_effect=[
                _ok({"output": "informe cuantitativo"}),
                _ok({"output": "auditoría de suministro"}),
                _ok({"output": "sin novedades críticas"}),
                _ok({"output": "ataque del diablo"}),
                _ok({"output": "VERDICT: HOLD\nRATIONALE: nada nuevo"}),
            ]
        )
        result = tvl.run_tribunal("msft")

    assert route.call_count == 5
    assert result.quant == "informe cuantitativo"
    assert result.verdict == "HOLD"
    assert result.rationale == "nada nuevo"


def test_quant_data_unknown_ticker_raises(db) -> None:
    with pytest.raises(tvl.TribunalError):
        tvl._quant_data("NOPE")


def test_truncate_section() -> None:
    big = "x" * (tvl.MAX_SECTION_CHARS + 100)
    out = tvl._truncate(big)
    assert len(out) < len(big)
    assert "[...TRUNCADO...]" in out


class TestQuantDataBankingException:
    def test_quant_data_injects_banking_exception_for_financial_sic(self, db, monkeypatch) -> None:
        Company.objects.create(ticker="JPM", sic="6021")
        monkeypatch.setattr("apps.fundamentals.services.scoring.scoring_snapshot", lambda c: None)
        monkeypatch.setattr("apps.market.services.valuation.valuation_snapshot", lambda c: None)
        text = tvl._quant_data("jpm")
        assert "EXCEPCIÓN BANCARIA" in text
        assert "6021" in text
        assert "JPM" in text

    def test_quant_data_masks_altman_for_financial_sic(self, db, monkeypatch) -> None:
        Company.objects.create(ticker="JPM", sic="6021")
        snapshot = ScoringSnapshot(date(2025, 9, 27), date(2024, 9, 28), {}, {}, 1e12)
        monkeypatch.setattr(
            "apps.fundamentals.services.scoring.scoring_snapshot", lambda c: snapshot
        )
        monkeypatch.setattr("apps.market.services.valuation.valuation_snapshot", lambda c: None)
        text = tvl._quant_data("jpm")
        assert "ALTMAN Z-SCORE: N/A - Banking Sector Exception" in text
        assert "ZONA ALTMAN" not in text

    def test_quant_data_keeps_altman_for_non_financial(self, db, monkeypatch) -> None:
        Company.objects.create(ticker="AAPL", sic="3571")
        snapshot = ScoringSnapshot(date(2025, 9, 27), date(2024, 9, 28), {}, {}, 1e12)
        monkeypatch.setattr(
            "apps.fundamentals.services.scoring.scoring_snapshot", lambda c: snapshot
        )
        monkeypatch.setattr("apps.market.services.valuation.valuation_snapshot", lambda c: None)
        text = tvl._quant_data("aapl")
        assert "N/A - Banking Sector Exception" not in text

    def test_quant_data_omits_exception_for_non_financial(self, db, monkeypatch) -> None:
        Company.objects.create(ticker="AAPL", sic="3571")
        monkeypatch.setattr("apps.fundamentals.services.scoring.scoring_snapshot", lambda c: None)
        monkeypatch.setattr("apps.market.services.valuation.valuation_snapshot", lambda c: None)
        text = tvl._quant_data("aapl")
        assert "EXCEPCIÓN BANCARIA" not in text


def test_prompts_contain_calibration_rules() -> None:
    prompts = tvl.load_prompts()
    assert "DOGMATIC RULE 1" in prompts["CIO Verdict"]["system"]
    assert "VALUE TRAP AWARENESS" not in prompts["CIO Verdict"]["system"]
    assert "EXCEPCIÓN BANCARIA" in prompts["Quant Analyst"]["system"]
    assert "MISSING DATA TOLERANCE" in prompts["Quant Analyst"]["system"]
    assert "NO NEWS IS GOOD NEWS" in prompts["Geopolitical Analyst"]["system"]
    assert "DATA ANOMALY TOLERANCE" in prompts["CIO Verdict"]["system"]
    assert "FORBIDDEN from returning 'ALERT'" in prompts["CIO Verdict"]["system"]
    assert "ÚNICA excepción" not in prompts["CIO Verdict"]["system"]
