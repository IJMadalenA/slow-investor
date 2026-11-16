"""Tests estructurales y de unidad para la calibración del Tribunal (F23)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from django.conf import settings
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


def _role_router(
    cio_output: str = "VERDICT: SELL\nRATIONALE: nada nuevo",
    frontier_cio_output: str | None = None,
):
    """Respuesta LLM enrutada por rol (system message), no por orden de llegada.

    El tribunal lanza quant/supply/geo en paralelo: el orden de las tres
    primeras llamadas es indeterminado. Fase LLM: si se provee
    frontier_cio_output, el CIO del modelo frontera (Kimi K3, identificado
    por el campo model del payload) recibe su propia respuesta — así se
    ensayan las compuertas del Juez.
    """
    outputs = [
        ("analista cuantitativo institucional", "informe cuantitativo completo y detallado"),
        ("auditor paranoico", "auditoría de suministro completa con hallazgos"),
        ("analista geopolítico", "sin novedades críticas en el panorama geopolítico"),
        ("destructor de tesis", "ataque del diablo contra la tesis de inversión"),
        ("Chief Investment Officer", cio_output),
    ]

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        system = body["messages"][0]["content"]
        if (
            frontier_cio_output is not None
            and "Chief Investment Officer" in system
            and body.get("model") == settings.OPENROUTER_MODEL_FRONTIER
        ):
            return _ok({"output": frontier_cio_output})
        for key, output in outputs:
            if key in system:
                return _ok({"output": output})
        return httpx.Response(500, json={"error": f"rol desconocido: {system[:80]}"})

    return respond


@pytest.fixture
def golden() -> list[dict]:
    return tvl.load_golden_set(GOLDEN_SET)


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="MSFT", name="Microsoft Corporation")


# ---------------------------------------------------------------- golden set


def test_golden_set_loads_54_unique_tickers(golden) -> None:
    tickers = [e["ticker"] for e in golden]
    assert len(tickers) == 54
    assert len(set(tickers)) == 54
    for entry in golden:
        assert entry["expected"]
        for level in entry["expected"]:
            assert level in tvl.SIX_LEVELS
        assert entry["category"] in {
            "bunker",
            "asymmetric_growth",
            "dinosaur",
            "zombie",
            "gics_stress",
        }


def test_golden_set_category_counts(golden) -> None:
    counts = dict.fromkeys(("bunker", "asymmetric_growth", "dinosaur", "zombie", "gics_stress"), 0)
    for entry in golden:
        counts[entry["category"]] += 1
    assert counts == {
        "bunker": 18,
        "asymmetric_growth": 9,
        "dinosaur": 11,
        "zombie": 8,
        "gics_stress": 8,
    }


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
    for role in ("quant", "supply", "geo", "devil", "cio"):
        assert prompts[role]["system"]
        assert prompts[role]["text"]
    assert "VERDICT:" in prompts["cio"]["text"]
    assert "STRONG_BUY" in prompts["cio"]["system"]


def test_sub_ticker_and_reports() -> None:
    assert tvl._sub_ticker("ticker: {ticker}", "AAPL") == "ticker: AAPL"
    reports = tvl._sub_reports(
        "q={quant} s={supply} g={geo} d={devil}",
        "Q",
        "S",
        "G",
        "D",
    )
    assert reports == "q=Q s=S g=G d=D"


def test_parse_cio_output() -> None:
    verdict, rationale = tvl._parse_cio_output(
        "VERDICT: SPECULATIVE_BUY\nRATIONALE: búnker escondido"
    )
    assert verdict == "SPECULATIVE_BUY"
    assert rationale == "búnker escondido"


def test_parse_cio_confidence_clamps() -> None:
    assert tvl._parse_cio_confidence("VERDICT: BUY\nCONFIDENCE: 0.72") == 0.72
    assert tvl._parse_cio_confidence("CONFIDENCE: 1.4") == 1.0
    assert tvl._parse_cio_confidence("CONFIDENCE: -0.2") == 0.0
    assert tvl._parse_cio_confidence("VERDICT: BUY") is None


# ---------------------------------------------------------------- tribunal


def _patch_tribunal_data(monkeypatch) -> None:
    """Arnés de datos del Tribunal: scoring, valuación, 10-K y noticias falsos."""
    from apps.fundamentals.services.scoring import scoring_snapshot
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


@override_settings(
    OPENROUTER_API_KEY="test-key",
    OPENROUTER_BASE_URL="http://llm.test",
    OPENROUTER_MODEL="deepseek/deepseek-v4-flash",
)
@pytest.mark.django_db(transaction=True)
def test_run_tribunal_happy(company, monkeypatch) -> None:
    _patch_tribunal_data(monkeypatch)

    with respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(side_effect=_role_router())
        result = tvl.run_tribunal("msft")

    assert route.call_count == 5
    assert result.quant == "informe cuantitativo completo y detallado"
    assert result.verdict == "SELL"
    assert result.rationale == "nada nuevo"


@override_settings(
    OPENROUTER_API_KEY="test-key",
    OPENROUTER_BASE_URL="http://llm.test",
    OPENROUTER_MODEL="deepseek/deepseek-v4-flash",
)
@pytest.mark.django_db(transaction=True)
def test_run_tribunal_runs_independent_analysts_in_parallel(company, monkeypatch) -> None:
    """Barrera de 3 partes: solo pasa si quant/supply/geo se solapan en el tiempo.

    Ejecución serial → la barrera expira (10s) → BrokenBarrierError → FAIL.
    """
    import threading

    monkeypatch.setattr("apps.fundamentals.services.scoring.scoring_snapshot", lambda c: None)
    monkeypatch.setattr(
        "apps.market.services.valuation.valuation_snapshot", lambda c: {"price": 200.0}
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

    barrier: threading.Barrier = threading.Barrier(3, timeout=10)
    counter = {"n": 0}
    lock = threading.Lock()

    def fake_complete(system: str, user: str, *, model: str | None, **_kw) -> dict:
        with lock:
            counter["n"] += 1
            is_analyst = counter["n"] <= 3
        if is_analyst:
            barrier.wait()
            return {"output": "informe del analista suficientemente largo"}
        if "Chief Investment Officer" in system:
            return {"output": "VERDICT: SELL\nRATIONALE: cierre"}
        return {"output": "síntesis cruzada suficientemente larga"}

    monkeypatch.setattr(tvl, "complete_json", fake_complete)
    result = tvl.run_tribunal("MSFT")
    assert counter["n"] == 5
    assert result.verdict == "SELL"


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
        assert "PERFIL SECTORIAL: FINANCIERO/SEGUROS" in text
        assert "6021" in text
        assert "JPM" in text
        assert "PIOTROSKI" not in text
        assert "ALTMAN" not in text

    def test_quant_data_masks_altman_for_financial_sic(self, db, monkeypatch) -> None:
        Company.objects.create(ticker="JPM", sic="6021")
        snapshot = ScoringSnapshot(date(2025, 9, 27), date(2024, 9, 28), {}, {}, 1e12)
        monkeypatch.setattr(
            "apps.fundamentals.services.scoring.scoring_snapshot", lambda c: snapshot
        )
        monkeypatch.setattr("apps.market.services.valuation.valuation_snapshot", lambda c: None)
        text = tvl._quant_data("jpm")
        assert "ALTMAN" not in text
        assert "PIOTROSKI" not in text
        assert "PERFIL SECTORIAL: FINANCIERO/SEGUROS" in text
        assert "ROE" in text
        assert "NET_INTEREST_MARGIN" in text
        assert "LOAN_TO_DEPOSIT_RATIO" in text
        assert "PROVISION_RATIO" in text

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
    assert "RESTRICCIÓN SECTORIAL" in prompts["cio"]["system"]
    assert "prioridad ABSOLUTA" in prompts["cio"]["system"]
    assert "SYSTEM FLAG" in prompts["cio"]["system"]
    assert "DOGMATIC RULE 1" not in prompts["cio"]["system"]
    assert "VALUE TRAP AWARENESS" not in prompts["cio"]["system"]
    assert "EXCEPCIÓN BANCARIA" in prompts["quant"]["system"]
    assert "MISSING DATA TOLERANCE" in prompts["quant"]["system"]
    assert "BANKING INSTRUCTION" in prompts["quant"]["system"]
    assert "evaluate bank solvency exclusively" in prompts["quant"]["system"]
    assert "If Net Income is positive, explicitly conclude" in prompts["quant"]["system"]
    assert "Debt-to-Equity. Do not output ERROR" not in prompts["quant"]["system"]
    assert "responde EXACTAMENTE" not in prompts["quant"]["system"]
    assert "Proceed with your analysis using the remaining available" in prompts["quant"]["system"]
    assert "STRICTLY FORBIDDEN from outputting the word 'ERROR'" in prompts["quant"]["system"]
    assert "NO NEWS IS GOOD NEWS" in prompts["geo"]["system"]
    assert "DATA ANOMALY TOLERANCE" in prompts["cio"]["system"]
    # Fase LLM: el CIO emite 7 niveles — UNCERTAIN es recurso de última
    # instancia (conflicto irreconciliable), jamás timidez.
    assert "TOXIC, UNCERTAIN]" in prompts["cio"]["system"]
    assert "no una salida" in prompts["cio"]["system"]
    assert "CONTRADICEN de forma irreconciliable" in prompts["cio"]["system"]
    assert "ÚNICA excepción" not in prompts["cio"]["system"]
    assert "ALERT" not in prompts["cio"]["system"]
    assert "ERROR" not in prompts["cio"]["system"]
    assert "ALERT" not in prompts["cio"]["text"]
    assert "ERROR" not in prompts["cio"]["text"]


def test_grounding_rule_in_all_agent_prompts() -> None:
    """F32.3: los 5 agentes deben citar SOLO métricas verificadas (anti-alucinación)."""
    prompts = tvl.load_prompts()
    for role in ("quant", "supply", "geo", "devil", "cio"):
        assert "CRITICAL GROUNDING RULE" in prompts[role]["system"], role
        assert (
            "forbidden from inventing, inferring, estimating, or calculating"
            in prompts[role]["system"]
        ), role
        assert "only use the exact numbers" in prompts[role]["system"].lower(), role
        assert "Never contradict the verified metrics" in prompts[role]["system"], role
        assert "CRITICAL GROUNDING RULE" in tvl.FALLBACK_SYSTEMS[role], role


@pytest.mark.parametrize(
    ("report", "role", "expected"),
    [
        (None, "geopolitical", tvl.GEO_STABLE_REPORT),
        ("", "geopolitical", tvl.GEO_STABLE_REPORT),
        ("Informe muy corto", "quant", tvl.NEUTRAL_REPORT),
        ("ERROR: búsqueda falló", "geopolitical", tvl.GEO_STABLE_REPORT),
        (
            "Informe cuantitativo completo con margen de error del 5% en métricas secundarias",
            "quant",
            "Informe cuantitativo completo con margen de error del 5% en métricas secundarias",
        ),
        (
            "ERROR puntual en una herramienta MCP; el resto del análisis de liquidez es válido",
            "supply",
            "ERROR puntual en una herramienta MCP; el resto del análisis de liquidez es válido",
        ),
        ("x" * 29, "quant", tvl.NEUTRAL_REPORT),
        ("x" * 30, "quant", "x" * 30),
        (
            "Informe válido con análisis detallado de riesgos",
            "geopolitical",
            "Informe válido con análisis detallado de riesgos",
        ),
        ("Búnker: Altman 3.4, márgenes sólidos", "quant", "Búnker: Altman 3.4, márgenes sólidos"),
    ],
)
def test_sanitize_report(report: str | None, role: str, expected: str) -> None:
    assert tvl._sanitize_report(report, role=role) == expected


@pytest.mark.django_db(transaction=True)
def test_run_tribunal_sanitizes_missing_reports(company, monkeypatch) -> None:
    from apps.filings.models import Filing
    from apps.filings.services import document as doc_svc
    from apps.market.services import news as news_svc

    filing = Filing.objects.create(
        company=company,
        accession_number="0000320193-25-000079",
        form_type="10-K",
        filing_date=date(2025, 10, 31),
        primary_document="aapl-20250927.htm",
    )
    fake_context = doc_svc.FilingContext(
        ticker="MSFT",
        accession_number=filing.accession_number,
        form_type="10-K",
        filing_date=date(2025, 10, 31),
        primary_document="aapl-20250927.htm",
        sections={"business": "text business", "risk_factors": "text risk"},
        char_counts={"business": 13, "risk_factors": 9},
    )
    monkeypatch.setattr(doc_svc, "get_latest_annual_context", lambda t: fake_context)
    monkeypatch.setattr(news_svc, "get_company_news", lambda t, n: [])
    monkeypatch.setattr("apps.fundamentals.services.scoring.scoring_snapshot", lambda c: None)
    monkeypatch.setattr("apps.market.services.valuation.valuation_snapshot", lambda c: None)
    calls: list[str] = []

    def fake_role(system: str, user: str, *, model: str | None, **_kw) -> dict:
        calls.append(user)
        role_out = "sin datos"
        if "Emite el veredicto final" in user:
            role_out = "VERDICT: TOXIC\nRATIONALE: pánico"
        return {"output": role_out}

    monkeypatch.setattr(tvl, "complete_json", fake_role)
    result = tvl.run_tribunal("MSFT")
    assert result.verdict == "TOXIC"
    assert result.quant == tvl.NEUTRAL_REPORT
    assert result.supply == tvl.NEUTRAL_REPORT
    assert result.geopolitical == tvl.GEO_STABLE_REPORT
    assert result.devil == tvl.NEUTRAL_REPORT
    cio_user = calls[-1]
    assert tvl.GEO_STABLE_REPORT in cio_user
    assert "ERROR" not in cio_user


@pytest.mark.django_db(transaction=True)
def test_run_tribunal_preserves_reports_mentioning_minor_errors(company, monkeypatch) -> None:
    from apps.filings.models import Filing
    from apps.filings.services import document as doc_svc
    from apps.market.services import news as news_svc

    filing = Filing.objects.create(
        company=company,
        accession_number="0000320193-25-000079",
        form_type="10-K",
        filing_date=date(2025, 10, 31),
        primary_document="aapl-20250927.htm",
    )
    fake_context = doc_svc.FilingContext(
        ticker="MSFT",
        accession_number=filing.accession_number,
        form_type="10-K",
        filing_date=date(2025, 10, 31),
        primary_document="aapl-20250927.htm",
        sections={"business": "text business", "risk_factors": "text risk"},
        char_counts={"business": 13, "risk_factors": 9},
    )
    monkeypatch.setattr(doc_svc, "get_latest_annual_context", lambda t: fake_context)
    monkeypatch.setattr(news_svc, "get_company_news", lambda t, n: [])
    monkeypatch.setattr("apps.fundamentals.services.scoring.scoring_snapshot", lambda c: None)
    monkeypatch.setattr("apps.market.services.valuation.valuation_snapshot", lambda c: None)
    long_report = (
        "Informe cuantitativo válido: Altman 3.4, márgenes sólidos, "
        "margen de error del 5% en estimaciones secundarias."
    )

    def fake_role(system: str, user: str, *, model: str | None, **_kw) -> dict:
        if "Emite el veredicto final" in user:
            return {"output": "VERDICT: BUY\nRATIONALE: búnker real"}
        return {"output": long_report}

    monkeypatch.setattr(tvl, "complete_json", fake_role)
    result = tvl.run_tribunal("MSFT")
    assert result.verdict == "BUY"
    assert result.quant == long_report
    assert result.supply == long_report
    assert result.geopolitical == long_report
    assert result.devil == long_report


class TestSectorProfilesInTribunal:
    def test_quant_data_injects_sector_profile_for_tech(self, db, monkeypatch) -> None:
        Company.objects.create(ticker="AAPL", sic="3571", sector="Technology")
        monkeypatch.setattr("apps.fundamentals.services.scoring.scoring_snapshot", lambda c: None)
        monkeypatch.setattr("apps.market.services.valuation.valuation_snapshot", lambda c: None)
        text = tvl._quant_data("aapl")
        assert "PERFIL SECTORIAL: TECNOLOGÍA/SOFTWARE (Technology)" in text
        assert "CAGR" in text

    def test_quant_data_sector_profile_falls_back_to_general(self, db, monkeypatch) -> None:
        Company.objects.create(ticker="AAPL", sic="3571", sector="")
        monkeypatch.setattr("apps.fundamentals.services.scoring.scoring_snapshot", lambda c: None)
        monkeypatch.setattr("apps.market.services.valuation.valuation_snapshot", lambda c: None)
        text = tvl._quant_data("aapl")
        assert "PERFIL SECTORIAL: GENERAL" in text

    def test_run_cio_appends_sector_restriction(self, db, monkeypatch) -> None:
        Company.objects.create(ticker="KO", sic="2080", sector="Consumer Defensive")
        captured: dict[str, str] = {}

        def fake_complete(system: str, user: str, *, model: str | None, **_kw) -> dict:
            captured["user"] = user
            return {"output": "VERDICT: WEAK_SELL\nRATIONALE: trampa de valor"}

        monkeypatch.setattr(tvl, "complete_json", fake_complete)
        tvl.run_cio("KO", "q", "s", "g", "d")
        assert "RESTRICCIÓN SECTORIAL DEL CIO" in captured["user"]
        assert "DOGMATIC RULE 1" in captured["user"]

    def test_run_cio_no_restriction_for_general(self, db, monkeypatch) -> None:
        Company.objects.create(ticker="ZZZ", sic="9999", sector="Widgets")
        captured: dict[str, str] = {}

        def fake_complete(system: str, user: str, *, model: str | None, **_kw) -> dict:
            captured["user"] = user
            return {"output": "VERDICT: SELL\nRATIONALE: nada nuevo"}

        monkeypatch.setattr(tvl, "complete_json", fake_complete)
        tvl.run_cio("ZZZ", "q", "s", "g", "d")
        assert "RESTRICCIÓN SECTORIAL DEL CIO" not in captured["user"]


class TestTruncatedReportShield:
    """F25.5: nota de truncado determinista en el input, no heurística en el output."""

    def test_truncate_injects_deterministic_note(self) -> None:
        big = "x" * (tvl.MAX_SECTION_CHARS + 100)
        out = tvl._truncate(big)
        assert "[...TRUNCADO...]" in out
        assert "[NOTA: TRUNCADO POR LÍMITE DE TOKENS]" in out
        assert len(out) < len(big)

    def test_truncate_short_text_untouched(self) -> None:
        short = "sección corta sin truncar"
        out = tvl._truncate(short)
        assert out == short
        assert "NOTA: TRUNCADO" not in out

    def test_sanitize_report_keeps_full_reports_unmarked(self) -> None:
        full = "Informe completo de cadena de suministro sin truncados, con análisis extenso"
        result = tvl._sanitize_report(full, role="supply")
        assert result == full
        assert "ADVERTENCIA" not in result

    def test_supply_data_propagates_truncation_note(self, monkeypatch) -> None:
        big = "x" * (tvl.MAX_SECTION_CHARS + 100)
        monkeypatch.setattr(
            "apps.filings.services.document.get_latest_annual_context",
            lambda ticker: FilingContext(
                "AAPL",
                "acc-1",
                "10-K",
                date(2025, 10, 31),
                "aapl.htm",
                {"business": big, "risk_factors": "r"},
                {"business": 1, "risk_factors": 1},
            ),
        )
        text = tvl._supply_data("AAPL")
        assert "[NOTA: TRUNCADO POR LÍMITE DE TOKENS]" in text


class TestSystemFlagInjection:
    """F26.2: flags deterministas [SYSTEM FLAG] al final del Quant Report."""

    @override_settings(
        OPENROUTER_API_KEY="test-key",
        OPENROUTER_BASE_URL="http://llm.test",
        OPENROUTER_MODEL="deepseek/deepseek-v4-flash",
    )
    @pytest.mark.django_db(transaction=True)
    def test_run_tribunal_appends_value_trap_flag(self, monkeypatch) -> None:
        from apps.fundamentals.models import Statement

        company = Company.objects.create(ticker="DINO", sic="9999")
        for i, revenue in enumerate([100.0, 102.0, 104.0, 106.0, 108.0, 110.0]):
            Statement.objects.create(
                company=company,
                statement_type="income",
                period_end=f"{2019 + i}-12-31",
                fiscal_period="FY",
                data={"total_revenue": revenue},
            )
        Statement.objects.create(
            company=company,
            statement_type="cash",
            period_end="2024-12-31",
            fiscal_period="FY",
            data={
                "net_cash_from_operating_activities": 5e9,
                "purchase_of_plant_property_and_equipment": 1e9,
            },
        )
        monkeypatch.setattr("apps.fundamentals.services.scoring.scoring_snapshot", lambda c: None)
        monkeypatch.setattr("apps.market.services.valuation.valuation_snapshot", lambda c: None)
        monkeypatch.setattr(
            "apps.market.services.news.get_company_news", lambda ticker, name=None: []
        )
        fake_context = FilingContext(
            ticker="DINO",
            accession_number="acc",
            form_type="10-K",
            filing_date=date(2025, 6, 30),
            primary_document="dino.htm",
            sections={"business": "negocio real", "risk_factors": "riesgos reales"},
            char_counts={},
        )
        monkeypatch.setattr(
            "apps.filings.services.document.get_latest_annual_context", lambda ticker: fake_context
        )

        with respx.mock(base_url="http://llm.test") as router:
            router.post("/chat/completions").mock(side_effect=_role_router())
            result = tvl.run_tribunal("dino")

        assert "SYSTEM FLAG: DECLINING VALUE TRAP" in result.quant
        assert "ABSOLUTE MAXIMUM RATING ALLOWED: WEAK_SELL" in result.quant


class TestStructuralIntelligenceInjection:
    """F31.4: inteligencia 10-K cacheada se inyecta en el supply report."""

    @override_settings(
        OPENROUTER_API_KEY="test-key",
        OPENROUTER_BASE_URL="http://llm.test",
        OPENROUTER_MODEL="deepseek/deepseek-v4-flash",
    )
    @pytest.mark.django_db(transaction=True)
    def test_run_tribunal_injects_cached_dependencies(self, monkeypatch) -> None:
        from datetime import date

        from apps.filings.models import Filing10K
        from apps.supply_chain.services.risk_extractor import (
            CustomerDependency,
            RiskExtraction,
            SupplierDependency,
        )

        company = Company.objects.create(ticker="LMT", sic="3760", sector="Industrials")
        Filing10K.objects.create(
            company=company,
            accession_number="acc",
            filing_date=date(2025, 2, 10),
            item_1_text="b",
            item_1a_text="r",
            item_3_legal="l",
            item_7_mda="m",
            dependencies_json=RiskExtraction(
                customers=[CustomerDependency(name="U.S. Government", concentration_pct=72)],
                suppliers=[
                    SupplierDependency(name="China Rare Earths", bottleneck="single-source")
                ],
                legal_risks=[],
            ).model_dump(),
        )
        monkeypatch.setattr("apps.fundamentals.services.scoring.scoring_snapshot", lambda c: None)
        monkeypatch.setattr("apps.market.services.valuation.valuation_snapshot", lambda c: None)
        monkeypatch.setattr("apps.market.services.news.get_company_news", lambda t, name=None: [])
        fake_context = FilingContext(
            ticker="LMT",
            accession_number="acc",
            form_type="10-K",
            filing_date=date(2025, 2, 10),
            primary_document="lmt.htm",
            sections={"business": "negocio real", "risk_factors": "riesgos reales"},
            char_counts={},
        )
        monkeypatch.setattr(
            "apps.filings.services.document.get_latest_annual_context", lambda ticker: fake_context
        )

        with respx.mock(base_url="http://llm.test") as router:
            router.post("/chat/completions").mock(
                side_effect=_role_router("VERDICT: BUY\nRATIONALE: búnker con aviso")
            )
            result = tvl.run_tribunal("lmt")

        assert "INTELIGENCIA ESTRUCTURAL 10-K (verificada)" in result.supply
        assert "U.S. Government [72%]" in result.supply
        assert "China Rare Earths (single-source)" in result.supply
        assert "STRONG_BUY debe justificarlo" in result.supply


# ------------------------------------------------- compuerta C (Fase 75)


@pytest.mark.django_db
def test_run_devil_ignora_el_stance_generativo(monkeypatch) -> None:
    """S3: el stance ya no viaja en el JSON del Devil — lo clasifica Jev.

    El campo residual 'stance' del payload generativo es ignorado; el prompt
    del Devil lleva la directiva JSON simple, sin el contrato de stance."""
    users: list[str] = []

    def fake_role(system: str, user: str, *, model: str | None, **_kw) -> dict:
        users.append(user)
        return {"output": "ataque", "stance": "CONTRADICT"}

    monkeypatch.setattr(tvl, "complete_json", fake_role)
    report, stance = tvl.run_devil("MSFT", "quant", "supply", "geo")
    assert (report, stance) == ("ataque", "NEUTRAL")  # stub autouse
    assert "Semántica de stance" not in users[0]
    assert "Responde SOLO con JSON válido" in users[0]


def _stub_decision(choice: str, confidence: float):
    from apps.core.schemas.decision import Answer, FrozenDecision

    return FrozenDecision(
        model="stub",
        answers={
            "decision": Answer(
                type="choice",
                choice=choice,
                probabilities={choice: confidence},
                confidence=confidence,
            )
        },
    )


@pytest.mark.django_db
def test_run_devil_gate_stance(monkeypatch) -> None:
    """El gate determinista dicta el stance que la compuerta C consume."""

    def _gate(quant, supply, geo, devil, *, ticker=""):
        return "CONTRADICT", _stub_decision("CONTRADICT", 0.9)

    monkeypatch.setattr(tvl, "complete_json", lambda *a, **k: {"output": "ataque"})
    monkeypatch.setattr(tvl, "classify_stance", _gate)
    report, stance = tvl.run_devil("MSFT", "quant", "supply", "geo")
    assert (report, stance) == ("ataque", "CONTRADICT")


@pytest.mark.django_db
def test_run_devil_decision_fail_loud(monkeypatch) -> None:
    """DecisionSchemaError jamás degrada: detona TribunalError (atomicidad)."""
    from apps.core.services.decision import DecisionSchemaError

    def _boom(*_a, **_k):
        raise DecisionSchemaError("cuerpo corrupto")

    monkeypatch.setattr(tvl, "complete_json", lambda *a, **k: {"output": "ataque"})
    monkeypatch.setattr(tvl, "classify_stance", _boom)
    with pytest.raises(tvl.TribunalError, match="compuerta de stance falló"):
        tvl.run_devil("MSFT", "q", "s", "g")


@pytest.mark.django_db(transaction=True)
class TestGateC:
    def _run(
        self,
        monkeypatch,
        *,
        stance: str = "NEUTRAL",
        cio_output: str = "VERDICT: BUY\nRATIONALE: sentencia",
        replica_output: str = "mis datos resisten: margen 55,5% verificado",
        prompt_version: str = "v2",
        routing: bool = False,
    ):
        _patch_tribunal_data(monkeypatch)
        users: list[str] = []
        calls: dict[str, Any] = {"n": 0, "models": []}

        def fake_role(system: str, user: str, *, model: str | None, **_kw) -> dict:
            calls["n"] += 1
            calls["models"].append(model)
            users.append(user)
            if "Refuta o concede" in user:  # réplica del Quant
                return {"output": replica_output}
            if "Emite el veredicto final" in user:  # CIO (y Juez en escalada)
                return {"output": cio_output}
            return {"output": "informe suficientemente largo para no ser saneado"}

        def _gate(quant, supply, geo, devil, *, ticker=""):
            return stance, _stub_decision(stance, 0.9)

        monkeypatch.setattr(tvl, "complete_json", fake_role)
        monkeypatch.setattr(tvl, "classify_stance", _gate)
        result = tvl.run_tribunal("MSFT", prompt_version=prompt_version, routing=routing)
        return result, users, calls

    def test_triggers_on_contradict(self, company, monkeypatch) -> None:
        from apps.core.models import SystemEvent

        result, users, calls = self._run(monkeypatch, stance="CONTRADICT")
        assert result.verdict == "BUY"
        assert calls["n"] == 6  # 3 analistas + devil + réplica + cio
        assert "DEBATE QUANT-DEVIL" in users[-1]  # el CIO juzga con la transcripción
        ev = SystemEvent.objects.get(payload__gate="C")
        assert ev.payload["replica_ok"] is True
        assert ev.payload["stance"] == "CONTRADICT"

    def test_silent_on_support(self, company, monkeypatch) -> None:
        from apps.core.models import SystemEvent

        _result, _users, calls = self._run(monkeypatch, stance="SUPPORT")
        assert calls["n"] == 5  # sin réplica
        assert not SystemEvent.objects.filter(payload__gate="C").exists()

    def test_replica_failure_degrades(self, company, monkeypatch) -> None:
        from apps.core.models import SystemEvent
        from apps.supply_chain.services.llm import LLMError

        _patch_tribunal_data(monkeypatch)
        users: list[str] = []

        def fake_role(system: str, user: str, *, model: str | None, **_kw) -> dict:
            users.append(user)
            if "Refuta o concede" in user:
                raise LLMError("llm caído")
            if "Emite el veredicto final" in user:
                return {"output": "VERDICT: BUY\nRATIONALE: sin debate"}
            return {"output": "informe suficientemente largo para no ser saneado"}

        def _gate(*_a, **_k):
            return "CONTRADICT", _stub_decision("CONTRADICT", 0.9)

        monkeypatch.setattr(tvl, "complete_json", fake_role)
        monkeypatch.setattr(tvl, "classify_stance", _gate)
        result = tvl.run_tribunal("MSFT")
        assert result.verdict == "BUY"  # degradación, jamás aborta
        ev = SystemEvent.objects.get(payload__gate="C")
        assert ev.payload["replica_ok"] is False
        assert "DEBATE QUANT-DEVIL" not in users[-1]

    def test_escalation_receives_transcript(self, company, monkeypatch) -> None:
        result, users, calls = self._run(
            monkeypatch,
            stance="CONTRADICT",
            cio_output="VERDICT: UNCERTAIN\nRATIONALE: irreconciliable",
        )
        assert calls["n"] == 7  # + la re-dictaminación del Juez
        assert result.verdict == "UNCERTAIN"  # el Juez ratifica la incertidumbre
        assert "DEBATE QUANT-DEVIL" in users[-1]  # mismos inputs: Juez con transcript

    def test_v3_escalation_defaults_confidence(self, company, monkeypatch) -> None:
        result, _users, _calls = self._run(
            monkeypatch,
            cio_output="VERDICT: UNCERTAIN\nRATIONALE: irreconciliable",
            prompt_version="v3",
        )
        assert result.confidence == 0.0  # sin CONFIDENCE no se inventa confianza media

    def test_v3_frontier_uses_v3_prompts(self, company, monkeypatch) -> None:
        _result, users, _calls = self._run(
            monkeypatch,
            cio_output="VERDICT: UNCERTAIN\nRATIONALE: irreconciliable",
            prompt_version="v3",
        )
        assert "CONFIDENCE" in users[-1]

    def test_cio_structured_payload_normalized(self, monkeypatch) -> None:
        monkeypatch.setattr(
            tvl,
            "complete_json",
            lambda *_a, **_k: {
                "verdict": "BUY",
                "confidence": 0.7,
                "rationale": "margen 55,5%",
                "citations": ["10-K: Item 1A"],
            },
        )
        metadata: dict[str, Any] = {}
        verdict, rationale = tvl.run_cio(
            "MSFT", "q", "s", "g", "d", prompts=tvl.load_prompts("v3"), metadata=metadata
        )
        assert verdict == "BUY"
        assert rationale == "margen 55,5%"
        assert metadata["confidence"] == 0.7
        assert metadata["citations"] == ("10-K: Item 1A",)

    def test_default_routing_keeps_operative(self, company, monkeypatch) -> None:
        _result, _users, calls = self._run(monkeypatch)
        assert set(calls["models"]) == {settings.OPENROUTER_MODEL_OPERATIVE}

    def test_routing_sends_analysts_to_perception(self, company, monkeypatch) -> None:
        _result, _users, calls = self._run(monkeypatch, routing=True)
        assert settings.OPENROUTER_MODEL in calls["models"]
        assert settings.OPENROUTER_MODEL_OPERATIVE in calls["models"]

    def test_grounding_haystack_includes_transcript(self, company, monkeypatch) -> None:
        from apps.core.models import SystemEvent

        result, _users, _calls = self._run(
            monkeypatch,
            stance="CONTRADICT",
            replica_output="mis datos resisten: margen 55,5% verificado",
            cio_output="VERDICT: BUY\nRATIONALE: margen 55,5% resistido",
        )
        assert result.verdict == "BUY"
        # La cifra citada vive en la réplica: sin evento (haystack completo).
        assert not SystemEvent.objects.filter(payload__gate="grounding").exists()
