"""Tests del extractor de dependencias con chunking por keywords (F31.3)."""

from __future__ import annotations

from datetime import date

import pytest

from apps.filings.models import Company, Filing10K
from apps.supply_chain.services import risk_extractor as svc


def _record() -> Filing10K:
    company = Company.objects.create(ticker="LMT")
    filler_1 = "\n".join(["We design helicopters. Marketing campaigns reached millions."] * 30)
    filler_1a = "\n".join(["Market conditions may fluctuate with consumer sentiment."] * 30)
    return Filing10K.objects.create(
        company=company,
        accession_number="acc",
        filing_date=date(2025, 2, 10),
        item_1_text=(
            filler_1
            + "\nOur single-source supplier of rare earth magnets is in China."
            + "\nNothing else here is relevant to concentration."
        ),
        item_1a_text=(
            filler_1a
            + "\nWe rely on a limited number of vendors for titanium."
            + "\nCustomer concentration: the U.S. Government accounted for 72% of sales."
            + "\nThe weather in Ohio is temperate."
        ),
        item_3_legal="Pending litigation about patents.",
        item_7_mda="Backlog grew this year.",
    )


def test_keyword_chunks_selects_only_relevant() -> None:
    filler = "Marketing campaigns reached millions of viewers across the country."
    text = (
        "\n".join([filler] * 12) + "\nOur single-source supplier of rare earth magnets is in China."
    )
    chunks = svc.keyword_chunks(text)
    assert len(chunks) == 1
    assert "single-source supplier" in chunks[0]
    # Contrato de diseño: todo chunk devuelto contiene al menos una keyword.
    for chunk in chunks:
        assert svc.KEYWORD_RE.search(chunk)


def test_keyword_chunks_word_boundary() -> None:
    # "resource" NO debe matchear \bsource\b... "source" sí.
    text = "The company leverages its resource base and its source of titanium."
    chunks = svc.keyword_chunks(text)
    assert len(chunks) == 1
    assert "source of titanium" in chunks[0]


@pytest.mark.django_db
def test_build_dependency_payload_assembles_dense_summary() -> None:
    record = _record()
    payload = svc.build_dependency_payload(record)
    assert "=== ITEM 1 ===" in payload
    assert "=== ITEM 1A ===" in payload
    assert "=== ITEM 3 ===" in payload
    assert "single-source supplier of rare earth magnets" in payload
    assert "72% of sales" in payload
    assert "\n...\n" in payload
    # El MD&A queda fuera por diseño (F31.3).
    assert "Backlog grew" not in payload
    # Densidad: el payload es mucho menor que la fuente completa.
    total_source = len(record.item_1_text) + len(record.item_1a_text) + len(record.item_3_legal)
    assert len(payload) < total_source // 2


@pytest.mark.django_db
def test_two_pass_supplier_priority_wins_at_limit(monkeypatch) -> None:
    # F31.3.1: el proveedor del FINAL del texto le roba la plaza al cliente
    # del INICIO cuando el techo no da para ambos.
    monkeypatch.setattr(svc, "MAX_PAYLOAD_CHARS", 500)
    company = Company.objects.create(ticker="PRIO")
    record = Filing10K.objects.create(
        company=company,
        accession_number="acc",
        filing_date=date(2025, 2, 10),
        item_1_text=(
            "Customer concentration is high: one client represents 90% of revenue. " + ("y " * 120)
        ),
        item_1a_text=("Our single-source supplier of gallium is in China. " + ("x " * 60)),
        item_3_legal="Legal note.",
        item_7_mda="MD&A.",
    )
    payload = svc.build_dependency_payload(record)
    assert "single-source supplier of gallium" in payload
    assert "Customer concentration is high" not in payload


@pytest.mark.django_db
def test_extract_dependencies_valid_payload(monkeypatch) -> None:
    record = _record()
    captured: dict[str, str] = {}

    def fake_complete(system: str, user: str, *, model: str | None) -> dict:
        captured["user"] = user
        return {
            "customers": [
                {"name": "U.S. Government", "concentration_pct": 72, "evidence": "Item 1A"}
            ],
            "suppliers": [
                {"name": "China Rare Earths", "bottleneck": "single-source", "evidence": "Item 1"}
            ],
            "legal_risks": [{"description": "patent suit", "severity": "high"}],
        }

    monkeypatch.setattr("apps.supply_chain.services.risk_extractor.complete_json", fake_complete)
    result = svc.extract_dependencies(record)
    assert result.customers[0].concentration_pct == 72
    assert result.suppliers[0].bottleneck == "single-source"
    assert result.legal_risks[0].severity == "high"
    assert "rare earth magnets" in captured["user"]
    assert "72% of sales" in captured["user"]


@pytest.mark.django_db
def test_extract_dependencies_invalid_payload_falls_back(monkeypatch) -> None:
    record = _record()
    monkeypatch.setattr(
        "apps.supply_chain.services.risk_extractor.complete_json",
        lambda system, user, *, model=None: {"customers": "not-a-list"},
    )
    result = svc.extract_dependencies(record)
    assert result.customers == []
    assert result.suppliers == []
    assert result.legal_risks == []


@pytest.mark.django_db
def test_extract_dependencies_empty_payload_skips_llm(monkeypatch) -> None:
    company = Company.objects.create(ticker="EMPTY")
    record = Filing10K.objects.create(
        company=company,
        accession_number="acc",
        filing_date=date(2025, 2, 10),
        item_1_text="",
        item_1a_text="",
        item_3_legal="",
        item_7_mda="",
    )
    called = {"n": 0}

    def fake_complete(system: str, user: str, *, model: str | None) -> dict:
        called["n"] += 1
        return {}

    monkeypatch.setattr("apps.supply_chain.services.risk_extractor.complete_json", fake_complete)
    result = svc.extract_dependencies(record)
    assert called["n"] == 0
    assert result.customers == []


@pytest.mark.django_db
def test_extract_dependencies_caches_result(monkeypatch) -> None:
    # F31.4: 1ª llamada extrae y persiste; 2ª devuelve caché SIN LLM.
    record = _record()
    calls = {"n": 0}

    def fake_complete(system: str, user: str, *, model: str | None) -> dict:
        calls["n"] += 1
        return {
            "customers": [
                {"name": "U.S. Government", "concentration_pct": 72, "evidence": "Item 1A"}
            ],
            "suppliers": [],
            "legal_risks": [],
        }

    monkeypatch.setattr("apps.supply_chain.services.risk_extractor.complete_json", fake_complete)
    first = svc.extract_dependencies(record)
    assert calls["n"] == 1
    assert first.customers[0].concentration_pct == 72
    record.refresh_from_db()
    assert record.dependencies_json is not None

    def boom(system: str, user: str, *, model: str | None) -> dict:
        raise AssertionError("el LLM no debe llamarse con caché poblada")

    monkeypatch.setattr("apps.supply_chain.services.risk_extractor.complete_json", boom)
    second = svc.extract_dependencies(record)
    assert calls["n"] == 1
    assert second.customers[0].concentration_pct == 72


@pytest.mark.django_db
def test_extract_dependencies_invalid_does_not_persist(monkeypatch) -> None:
    record = _record()
    monkeypatch.setattr(
        "apps.supply_chain.services.risk_extractor.complete_json",
        lambda system, user, *, model=None: {"customers": "basura"},
    )
    result = svc.extract_dependencies(record)
    assert result.customers == []
    record.refresh_from_db()
    assert record.dependencies_json is None


def test_summarize_dependencies_compact() -> None:
    extraction = svc.RiskExtraction(
        customers=[
            svc.CustomerDependency(name="U.S. Government", concentration_pct=72),
            svc.CustomerDependency(name="F-35 program", concentration_pct=27),
        ],
        suppliers=[svc.SupplierDependency(name="China Rare Earths", bottleneck="single-source")],
        legal_risks=[
            svc.LegalRisk(description="False Claims Act", severity="high"),
            svc.LegalRisk(description="trademark dispute", severity="low"),
        ],
    )
    summary = svc.summarize_dependencies(extraction)
    assert "U.S. Government [72%]" in summary
    assert "F-35 program [27%]" in summary
    assert "China Rare Earths (single-source)" in summary
    assert "[high] False Claims Act" in summary
    assert "trademark dispute" not in summary  # low queda fuera


def test_summarize_dependencies_empty() -> None:
    assert svc.summarize_dependencies(svc.RiskExtraction()) == ""


def test_schema_legal_risks_has_strict_description() -> None:
    desc = svc.RiskExtraction.model_fields["legal_risks"].description or ""
    assert "Item 3" in desc
    assert "hypothetical" in desc
    assert "empty list" in desc


def test_system_prompt_is_ruthless_about_legal_risks() -> None:
    assert "ruthless corporate auditor" in svc.SYSTEM_PROMPT
    assert "Empty arrays are perfectly acceptable" in svc.SYSTEM_PROMPT
    assert "ACTIVE proceedings from Item 3 ONLY" in svc.SYSTEM_PROMPT


@pytest.mark.django_db
def test_legal_risks_forced_empty_without_item_3(monkeypatch) -> None:
    # F31.5: LLM alucina riesgos hipotéticos, pero sin Item 3 se fuerzan a [].
    company = Company.objects.create(ticker="NOLEGAL")
    record = Filing10K.objects.create(
        company=company,
        accession_number="acc",
        filing_date=date(2025, 2, 10),
        item_1_text="Our single-source supplier of gallium is in China.",
        item_1a_text="Customer concentration: 80% of sales to one client.",
        item_3_legal="",
        item_7_mda="MD&A.",
    )
    monkeypatch.setattr(
        "apps.supply_chain.services.risk_extractor.complete_json",
        lambda system, user, *, model=None: {
            "customers": [{"name": "Big Client", "concentration_pct": 80}],
            "suppliers": [],
            "legal_risks": [
                {"description": "could suffer a cyberattack", "severity": "high"},
                {"description": "environmental contingencies", "severity": "medium"},
            ],
        },
    )
    result = svc.extract_dependencies(record)
    assert result.legal_risks == []
    assert result.customers[0].concentration_pct == 80


@pytest.mark.django_db
def test_force_flag_bypasses_cache(monkeypatch) -> None:
    record = _record()
    calls = {"n": 0}

    def fake_complete(system: str, user: str, *, model: str | None) -> dict:
        calls["n"] += 1
        return {
            "customers": [{"name": "U.S. Government", "concentration_pct": 72}],
            "suppliers": [],
            "legal_risks": [],
        }

    monkeypatch.setattr("apps.supply_chain.services.risk_extractor.complete_json", fake_complete)
    svc.extract_dependencies(record)
    assert calls["n"] == 1
    svc.extract_dependencies(record)
    assert calls["n"] == 1  # caché
    svc.extract_dependencies(record, force=True)
    assert calls["n"] == 2  # --force re-evalúa
