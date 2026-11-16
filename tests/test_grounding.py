"""Fase 76: grounding check del RATIONALE — anti-alucinación numérica post-hoc.

Solo telemetría (SystemEvent Kind.LLM, gate=grounding): jamás bloquea el
veredicto ni muta el RATIONALE almacenado. Cobertura objetivo: 100% de ramas
de grounding.py (HappyPath + UnhappyPath).
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.supply_chain.models import VerdictOutcome
from apps.supply_chain.services import grounding
from apps.supply_chain.services import tribunal as tvl
from tests.test_lessons import _outcome, _verdict

HAYSTACK = "Informe cuantitativo: margen bruto 32.4% y P/E 8.2. Deuda $1,200M. FY2025 cerrado."


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="MSFT", name="Microsoft Corporation")


class TestUnverifiedFigures:
    def test_all_figures_present(self) -> None:
        assert grounding.unverified_figures("margen bruto 32,4% con P/E 8.2", HAYSTACK) == []

    def test_suffix_cross_format(self) -> None:
        # $1.2B (rationale) ↔ 1,200M (haystack): comparación ciega de unidad.
        assert grounding.unverified_figures("deuda $1.2B", HAYSTACK) == []

    def test_rounding_tolerance(self) -> None:
        assert grounding.unverified_figures("margen 32,4%", "margen 32.38% reportado") == []

    def test_hallucinated_flagged(self) -> None:
        assert grounding.unverified_figures("margen 44,7% imposible", HAYSTACK) == ["44,7%"]

    def test_multiple_hallucinated_all_returned(self) -> None:
        out = grounding.unverified_figures("margen 11,1% y 22,2% y 33,3%", HAYSTACK)
        assert out == ["11,1%", "22,2%", "33,3%"]

    def test_single_digit_skipped(self) -> None:
        # "3" sin unidad ni decimales: índices y listas no se verifican.
        assert grounding.unverified_figures("top 3 proveedores", "sin el tres aquí") == []

    def test_bare_year_skipped(self) -> None:
        # Años pelados de 4 dígitos sin unidad: prosa temporal, no métrica.
        assert grounding.unverified_figures("cerró en 2025", "") == []

    def test_unit_must_be_glued(self) -> None:
        # "12 m" (12 meses) jamás es 12 millones: unidad solo pegada.
        assert grounding.unverified_figures("12 m de plazo", "plazo de 12 meses") == []

    def test_unit_multipliers(self) -> None:
        haystack = "capex 1,200 y plantilla 3000000 y deuda 4000000000 y margen 250 y ratio 2.0"
        assert (
            grounding.unverified_figures(
                "capex 1.2K y 3mm personas y 4bn deuda y 250bps y 2x", haystack
            )
            == []
        )

    def test_es_canonical_thousands(self) -> None:
        # "1.234,56" (ES canónico) parsea como UNA cifra contra "1234.56".
        assert grounding.unverified_figures("empleados 1.234,56", "empleados 1234.56") == []

    def test_dual_interpretation(self) -> None:
        # "1.234" (ES millares) casa con "1,234" (EN millares).
        assert grounding.unverified_figures("empleados 1.234", "empleados 1,234") == []

    def test_round_branch_decisive(self) -> None:
        # Solo el redondeo salva: diff 0.07 > 0.05, ambos → 32.4 (half-even).
        assert grounding.unverified_figures("margen 32,35%", "margen 32.42%") == []

    def test_tolerance_branch_decisive(self) -> None:
        # Solo la tolerancia salva: diff 0.05 ≤ 0.05; redondeo 32.2 ≠ 32.1.
        assert grounding.unverified_figures("margen 32,15%", "margen 32.10%") == []

    def test_empty_rationale(self) -> None:
        assert grounding.unverified_figures("  ", HAYSTACK) == []

    def test_pegged_tokens(self) -> None:
        # FY2025 no se extrae (pegado a letras); "10" de 10-K sí (y aquí es
        # una cifra hallucinada contra haystack vacío — honestidad del test).
        assert grounding.unverified_figures("formularios FY2025 y 10-K revisados", "") == ["10"]


@pytest.mark.django_db
class TestCheckGrounding:
    def test_no_event_when_clean(self) -> None:
        grounding.check_grounding("MSFT", "margen 32,4%", HAYSTACK)
        assert not SystemEvent.objects.filter(payload__gate="grounding").exists()

    def test_event_payload_capped(self) -> None:
        rationale = "margen 11,1% 22,2% 33,3% 44,4% 55,5% 66,6% 77,7%"
        grounding.check_grounding("MSFT", rationale, HAYSTACK)
        ev = SystemEvent.objects.get(payload__gate="grounding")
        assert ev.kind == SystemEvent.Kind.LLM
        assert "MSFT" in ev.message
        assert ev.payload["unverified_count"] == 7
        assert len(ev.payload["unverified"]) == 5  # cap de payload
        assert ev.payload["cited"] == 7

    def test_company_attached(self) -> None:
        company = Company.objects.create(ticker="MSFT", sic="3571")
        grounding.check_grounding("MSFT", "44,7%", "nada relevante", company=company)
        ev = SystemEvent.objects.get(payload__gate="grounding")
        assert ev.company == company

    def test_returns_grounding_score(self) -> None:
        score = grounding.check_grounding("MSFT", "margen 44,7%", HAYSTACK)
        assert score == {"cited": 1, "verified": 0, "unverified": 1, "score": 0.0}
        clean = grounding.check_grounding("MSFT", "margen 32,4%", HAYSTACK)
        assert clean["score"] == 1.0

    def test_citation_brackets_are_not_figures(self) -> None:
        score = grounding.check_grounding("MSFT", "margen 32,4% [10-K: Item 1A]", HAYSTACK)
        assert score == {"cited": 1, "verified": 1, "unverified": 0, "score": 1.0}


# ---------------------------------------------------------------- integración


def _tribunal(company: Company, monkeypatch: pytest.MonkeyPatch, cio_output: str, **kwargs) -> Any:
    """run_tribunal con LLM capturado: informes con cifras, CIO controlado."""
    from apps.filings.models import Filing
    from apps.filings.services import document as doc_svc
    from apps.market.services import news as news_svc

    filing, _ = Filing.objects.get_or_create(
        company=company,
        accession_number="0000320193-25-000079",
        defaults={
            "form_type": "10-K",
            "filing_date": date(2025, 10, 31),
            "primary_document": "aapl-20250927.htm",
        },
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

    def fake_role(system: str, user: str, *, model: str | None, **_kw) -> dict:
        if "Emite el veredicto final" in user:
            return {"output": cio_output}
        return {"output": "informe con margen bruto 32.4% y P/E 8.2 y deuda de $1,200M"}

    monkeypatch.setattr(tvl, "complete_json", fake_role)
    return tvl.run_tribunal("MSFT", **kwargs)


@pytest.mark.django_db(transaction=True)
class TestTribunalGrounding:
    def test_clean_rationale_no_event(
        self, company: Company, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _tribunal(company, monkeypatch, "VERDICT: BUY\nRATIONALE: margen 32,4% y P/E 8.2")
        assert not SystemEvent.objects.filter(payload__gate="grounding").exists()

    def test_hallucinated_rationale_event(
        self, company: Company, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        result = _tribunal(company, monkeypatch, "VERDICT: BUY\nRATIONALE: margen 44,7% imposible")
        assert result.verdict == "BUY"
        ev = SystemEvent.objects.get(payload__gate="grounding")
        assert "44,7%" in ev.payload["unverified"]
        assert ev.payload["model"] == result.model  # atribución de flota

    def test_memory_figure_depends_on_haystack(
        self, company: Company, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """La cifra de la memoria es legítima solo si la memoria fue inyectada."""
        _outcome(
            _verdict(company, verdict="BUY", rationale="previa", days_ago=90),
            status=VerdictOutcome.Status.MATURED,
            thesis_state=VerdictOutcome.ThesisState.INVALIDADA,
            alpha_pct=-12.3,
        )
        _tribunal(company, monkeypatch, "VERDICT: BUY\nRATIONALE: alpha previo -12,3%")
        assert not SystemEvent.objects.filter(payload__gate="grounding").exists()

        _tribunal(
            company,
            monkeypatch,
            "VERDICT: SELL\nRATIONALE: alpha previo -12,3%",
            use_memory=False,
        )
        ev = SystemEvent.objects.get(payload__gate="grounding")
        assert "-12,3%" in ev.payload["unverified"]

    def test_grounding_crash_never_breaks_tribunal(
        self, company: Company, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("boom")

        monkeypatch.setattr("apps.supply_chain.services.grounding.unverified_figures", boom)
        result = _tribunal(company, monkeypatch, "VERDICT: BUY\nRATIONALE: margen 44,7%")
        assert result.verdict == "BUY"
        # La telemetría caída jamás fabrica eventos ni rompe la corrida.
        assert not SystemEvent.objects.filter(payload__gate="grounding").exists()
