"""Tests del análisis Deep NLP del 10-K (F31.2)."""

from __future__ import annotations

from datetime import date
from io import StringIO

import pytest
from django.core.management import call_command

from apps.filings.models import Company, Filing10K
from apps.nlp.services import tenk_analysis as svc


def _record() -> Filing10K:
    company = Company.objects.create(ticker="LMT")
    return Filing10K.objects.create(
        company=company,
        accession_number="acc",
        filing_date=date(2025, 2, 10),
        item_1_text="We sell defense systems to governments. " * 60,
        item_1a_text="Our supply chain depends on rare earths. " * 60,
        item_3_legal="Pending litigation about patents.",
        item_7_mda="Backlog grew this year strongly. " * 60,
    )


def test_chunks_split_and_cap() -> None:
    long_text = "palabra " * 5000
    chunks = svc._chunks(long_text)
    assert 1 <= len(chunks) <= svc.MAX_CHUNKS_PER_SECTION
    for chunk in chunks:
        assert len(chunk) <= svc.CHUNK_CHARS + 20


@pytest.mark.django_db
def test_section_risk_scores_mean(monkeypatch) -> None:
    record = _record()
    calls: dict[str, int] = {}

    def fake_scores(headlines: list[str]) -> list[float]:
        calls["batch"] = calls.get("batch", 0) + 1
        return [-0.5, -0.1] * ((len(headlines) + 1) // 2)

    monkeypatch.setattr("apps.nlp.services.sentiment._engine_scores", fake_scores)
    scores = svc.section_risk_scores(record)
    assert set(scores) == {"item_1", "item_1a", "item_3", "item_7"}
    for key in scores:
        assert scores[key] is not None
    assert calls["batch"] == 4


@pytest.mark.django_db
def test_extract_dependencies_normalizes(monkeypatch) -> None:
    record = _record()
    captured: dict[str, str] = {}

    def fake_complete(system: str, user: str, *, model: str | None) -> dict:
        captured["system"] = system
        captured["user"] = user
        return {
            "customers": [{"name": "US Gov", "concentration_pct": 74}],
            "suppliers": [{"name": "China Rare Earths", "bottleneck": "single source"}],
            "legal_risks": [{"description": "patent suit", "severity": "high"}],
        }

    monkeypatch.setattr("apps.supply_chain.services.llm.complete_json", fake_complete)
    deps = svc.extract_dependencies(record)
    assert deps["customers"][0]["concentration_pct"] == 74
    assert deps["suppliers"][0]["bottleneck"] == "single source"
    assert "ITEM_1" in captured["user"]
    assert "We sell defense systems" in captured["user"]
    assert "never invent" in captured["system"]


@pytest.mark.django_db
def test_extract_dependencies_empty_defaults(monkeypatch) -> None:
    record = _record()
    monkeypatch.setattr(
        "apps.supply_chain.services.llm.complete_json",
        lambda system, user, *, model=None: {"output": "nothing"},
    )
    deps = svc.extract_dependencies(record)
    assert deps == {"customers": [], "suppliers": [], "legal_risks": []}


@pytest.mark.django_db
def test_analyze_10k_command_output(monkeypatch) -> None:
    company = Company.objects.create(ticker="LMT")
    Filing10K.objects.create(
        company=company,
        accession_number="acc",
        filing_date=date(2025, 2, 10),
        item_1_text="negocio",
        item_1a_text="riesgos",
        item_3_legal="legal",
        item_7_mda="mda",
    )
    monkeypatch.setattr("apps.nlp.management.commands.analyze_10k.ensure_data", lambda t: [])
    monkeypatch.setattr(
        "apps.nlp.management.commands.analyze_10k.extract_10k",
        lambda t: Filing10K.objects.get(company__ticker="LMT"),
    )
    monkeypatch.setattr(
        "apps.nlp.management.commands.analyze_10k.section_risk_scores",
        lambda record: {"item_1": -0.3, "item_1a": -0.4, "item_3": 0.1, "item_7": 0.2},
    )
    monkeypatch.setattr(
        "apps.nlp.management.commands.analyze_10k.extract_dependencies",
        lambda record, model=None: {
            "customers": [{"name": "US Gov", "concentration_pct": 74, "evidence": "Item 1"}],
            "suppliers": [{"name": "China RE", "bottleneck": "single source"}],
            "legal_risks": [{"description": "patent suit", "severity": "high"}],
        },
    )
    out = StringIO()
    call_command("analyze_10k", ticker="lmt", stdout=out)
    text = out.getvalue()
    assert "RIESGO POR SECCIÓN" in text
    assert "ITEM 1A (Risk Factors)" in text
    assert "carga de riesgo ALTA" in text
    assert "US Gov [74%]" in text
    assert "single source" in text
    assert "patent suit" in text
