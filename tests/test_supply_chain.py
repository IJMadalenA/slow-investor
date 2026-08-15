import json
from datetime import date

import httpx
import pytest
import respx
from django.test import override_settings
from pydantic import ValidationError

from apps.filings.models import Company, Filing
from apps.filings.services.document import FilingContext, FilingNotFoundError
from apps.fundamentals.models import Statement
from apps.market.models import DailyPrice
from apps.supply_chain.models import CustomerMention, Extraction, RiskMention, SupplierMention
from apps.supply_chain.services import extract as svc
from apps.supply_chain.services.llm import LLMError, complete_json

LLM_URL = "http://llm.test/chat/completions"
LLM_SETTINGS = override_settings(
    OPENROUTER_API_KEY="test-key",
    OPENROUTER_BASE_URL="http://llm.test",
    OPENROUTER_MODEL="deepseek/deepseek-v4-flash",
)


def _llm_response(payload: dict) -> respx.MockRouter:
    router = respx.mock(base_url="http://llm.test")
    router.post("/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(payload)}}]},
        )
    )
    return router


BUSINESS_OK = {
    "suppliers": [
        {
            "name": "TSMC",
            "material_or_service": "foundry services",
            "evidence": "we rely on TSMC for fabrication",
            "confidence": 0.95,
        }
    ],
    "customers": [
        {
            "name": "Best Buy",
            "concentration_pct": 12.5,
            "evidence": "no customer represents more than 10%",
            "confidence": 0.8,
        }
    ],
}

RISKS_OK = {
    "risks": [
        {
            "category": "geopolitical",
            "summary": "tensions in Taiwan could disrupt supply",
            "severity": "high",
            "evidence": "geopolitical tensions could disrupt our supply chain",
        }
    ]
}

VERDICT_OK = {
    "strategic_verdict": "FRAGILE ALERT",
    "verdict_rationale": "dependencia externa crítica detectada en sus filings",
}


def _ok(payload: dict) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})


def _fake_context(
    ticker: str = "AAPL", business: str = "text business", risk: str = "text risk"
) -> FilingContext:
    return FilingContext(
        ticker=ticker,
        accession_number="0000320193-25-000079",
        form_type="10-K",
        filing_date=date(2025, 10, 31),
        primary_document="aapl-20250927.htm",
        sections={"business": business, "risk_factors": risk},
        char_counts={"business": len(business), "risk_factors": len(risk)},
    )


@pytest.fixture
def company() -> Company:
    return Company.objects.create(ticker="AAPL")


@pytest.fixture
def filing(company: Company) -> Filing:
    return Filing.objects.create(
        company=company,
        accession_number="0000320193-25-000079",
        form_type="10-K",
        filing_date=date(2025, 10, 31),
        primary_document="aapl-20250927.htm",
    )


@pytest.mark.django_db
def test_complete_json_ok() -> None:
    with LLM_SETTINGS, _llm_response({"ok": True}):
        assert complete_json("sys", "usr") == {"ok": True}


@pytest.mark.django_db
@override_settings(OPENROUTER_API_KEY="")
def test_complete_json_no_key() -> None:
    with pytest.raises(LLMError, match="OPENROUTER_API_KEY"):
        complete_json("sys", "usr")


@pytest.mark.django_db
def test_complete_json_retries_then_succeeds() -> None:
    with LLM_SETTINGS, respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(
            side_effect=[
                httpx.Response(500),
                httpx.Response(500),
                httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]}),
            ]
        )
        assert complete_json("sys", "usr", base_delay=0) == {"ok": True}
        assert route.call_count == 3


@pytest.mark.django_db
def test_complete_json_exhausted() -> None:
    with LLM_SETTINGS, respx.mock(base_url="http://llm.test") as router:
        router.post("/chat/completions").mock(return_value=httpx.Response(500))
        with pytest.raises(LLMError):
            complete_json("sys", "usr", retries=2, base_delay=0)


@pytest.mark.django_db
def test_analyze_company_happy(
    monkeypatch: pytest.MonkeyPatch, company: Company, filing: Filing
) -> None:
    monkeypatch.setattr(svc, "get_latest_annual_context", lambda ticker: _fake_context())
    with LLM_SETTINGS, respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(
            side_effect=[_ok(BUSINESS_OK), _ok(RISKS_OK), _ok(VERDICT_OK)]
        )
        result = svc.analyze_company("aapl")
    assert result.ticker == "AAPL"
    assert result.form_type == "10-K"
    assert result.suppliers[0].name == "TSMC"
    assert result.customers[0].concentration_pct == 12.5
    assert result.risks[0].category == "geopolitical"
    assert Extraction.objects.count() == 1
    assert SupplierMention.objects.count() == 1
    assert CustomerMention.objects.count() == 1
    assert RiskMention.objects.count() == 1
    extraction = Extraction.objects.get()
    assert extraction.model == "deepseek/deepseek-v4-flash"
    assert extraction.raw_response["business"]["suppliers"][0]["name"] == "TSMC"
    assert result.strategic_verdict == "FRAGILE ALERT"
    assert result.verdict_rationale == VERDICT_OK["verdict_rationale"]
    assert extraction.strategic_verdict == "FRAGILE ALERT"
    assert extraction.verdict_rationale == VERDICT_OK["verdict_rationale"]
    verdict_request = json.loads(route.calls[2].request.content)["messages"][1]["content"]
    assert "TIER: 2" in verdict_request
    assert svc.MISSION_TIER23 in verdict_request


@pytest.mark.django_db
def test_analyze_validation_retry(
    monkeypatch: pytest.MonkeyPatch, company: Company, filing: Filing
) -> None:
    monkeypatch.setattr(svc, "get_latest_annual_context", lambda ticker: _fake_context())
    with LLM_SETTINGS, respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(
            side_effect=[
                httpx.Response(
                    200, json={"choices": [{"message": {"content": '{"suppliers": "nope"}'}}]}
                ),
                _ok(BUSINESS_OK),
                _ok(RISKS_OK),
                _ok(VERDICT_OK),
            ]
        )
        result = svc.analyze_company("aapl")
    assert route.call_count == 4
    assert result.suppliers[0].name == "TSMC"


@pytest.mark.django_db
def test_analyze_validation_fails_both(
    monkeypatch: pytest.MonkeyPatch, company: Company, filing: Filing
) -> None:
    monkeypatch.setattr(svc, "get_latest_annual_context", lambda ticker: _fake_context())
    with LLM_SETTINGS, respx.mock(base_url="http://llm.test") as router:
        router.post("/chat/completions").mock(
            return_value=httpx.Response(
                200, json={"choices": [{"message": {"content": '{"suppliers": "nope"}'}}]}
            )
        )
        with pytest.raises(LLMError):
            svc.analyze_company("aapl")
    assert Extraction.objects.count() == 0


@pytest.mark.django_db
def test_reanalyze_same_filing_returns_cached(
    monkeypatch: pytest.MonkeyPatch, company: Company, filing: Filing
) -> None:
    monkeypatch.setattr(svc, "get_latest_annual_context", lambda ticker: _fake_context())
    with LLM_SETTINGS, respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(
            side_effect=[_ok(BUSINESS_OK), _ok(RISKS_OK), _ok(VERDICT_OK)]
        )
        first = svc.analyze_company("aapl")
        second = svc.analyze_company("aapl")
    assert first.status == "ok"
    assert second.status == "cached"
    assert Extraction.objects.count() == 1
    assert route.call_count == 3


@pytest.mark.django_db
def test_refresh_forces_new_row(
    monkeypatch: pytest.MonkeyPatch, company: Company, filing: Filing
) -> None:
    monkeypatch.setattr(svc, "get_latest_annual_context", lambda ticker: _fake_context())
    with LLM_SETTINGS, respx.mock(base_url="http://llm.test") as router:
        router.post("/chat/completions").mock(
            side_effect=[
                _ok(BUSINESS_OK),
                _ok(RISKS_OK),
                _ok(VERDICT_OK),
                _ok(BUSINESS_OK),
                _ok(RISKS_OK),
                _ok(VERDICT_OK),
            ]
        )
        svc.analyze_company("aapl")
        result = svc.analyze_company("aapl", refresh=True)
    assert Extraction.objects.count() == 2
    assert result.status == "ok"


@pytest.mark.django_db
def test_truncation_on_huge_section(
    monkeypatch: pytest.MonkeyPatch, company: Company, filing: Filing
) -> None:
    big = "palabra " * 40_000
    monkeypatch.setattr(
        svc, "get_latest_annual_context", lambda ticker: _fake_context(business=big)
    )
    with LLM_SETTINGS, respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(
            side_effect=[_ok(BUSINESS_OK), _ok(RISKS_OK), _ok(VERDICT_OK)]
        )
        svc.analyze_company("aapl")
    sent = json.loads(route.calls[0].request.content)["messages"][1]["content"]
    assert "[...TRUNCADO...]" in sent
    assert len(big) > svc.MAX_SECTION_CHARS


@pytest.mark.django_db
def test_latest_result_empty() -> None:
    Company.objects.create(ticker="MSFT")
    with pytest.raises(FilingNotFoundError):
        svc.latest_result("MSFT")


@pytest.mark.django_db
def test_latest_result_ok(company: Company, filing: Filing) -> None:
    extraction = Extraction.objects.create(company=company, filing=filing, model="m", status="ok")
    SupplierMention.objects.create(extraction=extraction, name="TSMC", confidence=0.9)
    result = svc.latest_result("AAPL")
    assert result.suppliers[0].name == "TSMC"


@pytest.mark.django_db
def test_api_analyze_200(
    monkeypatch: pytest.MonkeyPatch, client, company: Company, filing: Filing
) -> None:
    result = svc.SupplyChainResult(
        ticker="AAPL",
        filing_accession="acc",
        form_type="10-K",
        filing_date="2025-10-31",
        model="m",
        status="ok",
        suppliers=[],
        customers=[],
        risks=[],
        strategic_verdict="HOLD",
        verdict_rationale="nada nuevo",
    )
    monkeypatch.setattr(svc, "analyze_company", lambda ticker, *, refresh=False, model=None: result)
    resp = client.post("/api/v1/companies/aapl/supply-chain/analyze")
    assert resp.status_code == 200
    assert resp.json()["ticker"] == "AAPL"


@pytest.mark.django_db
def test_api_analyze_404(monkeypatch: pytest.MonkeyPatch, client) -> None:
    def boom(
        ticker: str, *, refresh: bool = False, model: str | None = None
    ) -> svc.SupplyChainResult:
        raise FilingNotFoundError(ticker)

    monkeypatch.setattr(svc, "analyze_company", boom)
    resp = client.post("/api/v1/companies/aapl/supply-chain/analyze")
    assert resp.status_code == 404


@pytest.mark.django_db
def test_api_analyze_503(monkeypatch: pytest.MonkeyPatch, client) -> None:
    def boom(
        ticker: str, *, refresh: bool = False, model: str | None = None
    ) -> svc.SupplyChainResult:
        raise LLMError("sin key")

    monkeypatch.setattr(svc, "analyze_company", boom)
    resp = client.post("/api/v1/companies/aapl/supply-chain/analyze")
    assert resp.status_code == 503


@pytest.mark.django_db
def test_api_latest_404(client) -> None:
    resp = client.get("/api/v1/companies/aapl/supply-chain")
    assert resp.status_code == 404


@pytest.mark.django_db
def test_api_latest_200(
    monkeypatch: pytest.MonkeyPatch, client, company: Company, filing: Filing
) -> None:
    monkeypatch.setattr(
        svc,
        "latest_result",
        lambda ticker: svc.SupplyChainResult(
            ticker="AAPL",
            filing_accession="acc",
            form_type="10-K",
            filing_date="2025-10-31",
            model="m",
            status="ok",
            suppliers=[],
            customers=[],
            risks=[],
            strategic_verdict="HOLD",
            verdict_rationale="nada nuevo",
        ),
    )
    resp = client.get("/api/v1/companies/aapl/supply-chain")
    assert resp.status_code == 200
    assert resp.json()["ticker"] == "AAPL"


@pytest.mark.django_db
def test_verdict_enum_invalid() -> None:
    with pytest.raises(ValidationError):
        svc.VerdictAnalysis.model_validate({"strategic_verdict": "BUY", "verdict_rationale": "x"})


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("close", "shares", "expected_tier"),
    [(300.0, 1e9, "1"), (50.0, 1e8, "2"), (1.0, 1e6, "3")],
)
def test_tier_for(company: Company, close: float, shares: float, expected_tier: str) -> None:
    DailyPrice.objects.create(company=company, trade_date=date(2025, 10, 31), close=close)
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=date(2025, 9, 27),
        fiscal_period="FY",
        data={"weighted_ave_diluted_shares_os": shares},
    )
    tier, mission = svc._tier_for(company)
    assert tier == expected_tier
    expected_mission = svc.MISSION_TIER1 if expected_tier == "1" else svc.MISSION_TIER23
    assert mission == expected_mission


@pytest.mark.django_db
def test_tier_for_no_data(company: Company) -> None:
    assert svc._tier_for(company) == ("2", svc.MISSION_TIER23)


@pytest.mark.django_db
def test_fundamentals_context_empty(company: Company) -> None:
    assert "no disponible" in svc._fundamentals_context(company)


@pytest.mark.django_db
def test_fundamentals_context_with_data(company: Company) -> None:
    DailyPrice.objects.create(company=company, trade_date=date(2025, 10, 31), close=200.0)
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=date(2025, 9, 27),
        fiscal_period="FY",
        data={
            "weighted_ave_diluted_shares_os": 1e9,
            "total_revenue": 1e11,
            "net_income": 1e10,
        },
    )
    text = svc._fundamentals_context(company)
    assert "AAPL" in text
    assert "P/E" in text
    assert "XBRL" in text


@pytest.mark.django_db
@override_settings(
    OPENROUTER_API_KEY="test-key", OPENROUTER_BASE_URL="https://openrouter.ai/api/v1"
)
def test_cache_control_openrouter() -> None:
    with respx.mock(base_url="https://openrouter.ai") as router:
        route = router.post("/api/v1/chat/completions").mock(return_value=_ok({"ok": True}))
        complete_json("sys", "usr")
    sent = json.loads(route.calls[0].request.content)
    assert sent["messages"][0]["cache_control"] == {"type": "ephemeral"}


@pytest.mark.django_db
def test_cache_control_absent_local() -> None:
    with LLM_SETTINGS, respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(return_value=_ok({"ok": True}))
        complete_json("sys", "usr")
    sent = json.loads(route.calls[0].request.content)
    assert "cache_control" not in sent["messages"][0]


@pytest.mark.django_db
def test_model_override() -> None:
    with LLM_SETTINGS, respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(return_value=_ok({"ok": True}))
        complete_json("sys", "usr", model="deepseek/deepseek-v4-flash:beta")
    sent = json.loads(route.calls[0].request.content)
    assert sent["model"] == "deepseek/deepseek-v4-flash:beta"
