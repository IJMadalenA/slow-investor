"""Tests del extractor de contexto 10-K/20-F."""

from __future__ import annotations

from datetime import date

import pytest

from apps.core.services.client import UpstreamError
from apps.filings.models import Company, Filing, FilingDocument
from apps.filings.services import document as doc_svc

TEN_K_TEXT = """\
PART I

Item 1. Business

We sell widgets. Our supply chain depends on 3 suppliers.

Our largest customer accounts for 62% of net sales.

Item 1A. Risk Factors

Geopolitical risk in Asia. Dependency on single-source suppliers.

Item 2. Properties

We own buildings.

PART II

Item 7. Management Discussion
"""

TWENTY_F_TEXT = """\
PART I

Item 3. Key Information

D. Risk Factors

We face currency and trade risk in China.

Item 4. Information on the Company

B. Business Overview

We manufacture lithography machines.

Item 5. Operating and Financial Review

Revenue grew 10%.
"""

TEN_K_HTML = """\
<html><head><title>10-K</title><style>p { color: red; }</style>
<script>var x = 1;</script></head>
<body>
<p>Item 1. Business</p>
<p>We sell&nbsp;widgets.</p>
<table><tr><td>2024</td><td>2023</td></tr><tr><td>391,035</td><td>383,285</td></tr></table>
<p>Item 1A. Risk Factors</p>
<p>Risk text here.</p>
</body></html>
"""


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="TEST")


@pytest.fixture
def filing_10k(company: Company) -> Filing:
    return Filing.objects.create(
        company=company,
        accession_number="0000320193-25-000079",
        form_type="10-K",
        filing_date=date(2025, 10, 31),
        primary_document="aapl-20250927.htm",
        source_url="https://www.sec.gov/Archives/edgar/data/320193/0000320193-25-000079-index.htm",
    )


def test_strip_html_removes_tags_scripts_and_tables() -> None:
    text = doc_svc.strip_html(TEN_K_HTML)
    assert "var x = 1" not in text
    assert "color: red" not in text
    assert "Item 1. Business" in text
    assert "2024" in text  # tabla aún presente aquí, sanitize la elimina


def test_sanitize_drops_numeric_table_lines() -> None:
    text = doc_svc.strip_html(TEN_K_HTML)
    cleaned = doc_svc.sanitize_text(text)
    assert "391,035" not in cleaned
    assert "Item 1. Business" in cleaned
    assert "We sell widgets." in cleaned
    assert "Risk text here." in cleaned


def test_sanitize_collapses_whitespace() -> None:
    cleaned = doc_svc.sanitize_text("  hello   world \n\n\n   spaced   \n")
    assert cleaned == "hello world\nspaced"


def test_extract_sections_10k() -> None:
    sections = doc_svc.extract_sections(TEN_K_TEXT, "10-K")
    assert "We sell widgets." in sections["business"]
    assert "Item 1A" not in sections["business"]
    assert "We own buildings." not in sections["business"]
    assert "Geopolitical risk in Asia" in sections["risk_factors"]
    assert "Item 2" not in sections["risk_factors"]


def test_extract_sections_10k_legal_and_mda() -> None:
    # F31.1: Item 3 y Item 7 con ToC duplicado arriba (reverse-scan elige cuerpo).
    text = """\
Table of Contents

Item 1. Business
Item 1A. Risk Factors
Item 3. Legal Proceedings
Item 7. Management's Discussion

Item 1. Business
We sell widgets.
Item 1A. Risk Factors
Risks here.
Item 2. Properties
Buildings.
Item 3. Legal Proceedings
Pending litigation about patents.
Item 4. Mine Safety
None.
Item 7. Management's Discussion and Analysis
Revenue grew because of demand.
Item 7A. Quantitative Disclosures
Market risk numbers.
Item 8. Financial Statements
Statements.
"""
    sections = doc_svc.extract_sections(text, "10-K")
    assert "Pending litigation about patents." in sections["legal_proceedings"]
    assert "Item 4" not in sections["legal_proceedings"]
    assert "Revenue grew because of demand." in sections["mda"]
    assert "Market risk numbers." not in sections["mda"]


def test_extract_sections_20f_has_four_keys() -> None:
    sections = doc_svc.extract_sections(TWENTY_F_TEXT, "20-F")
    assert sections["legal_proceedings"] == ""
    assert sections["mda"] == ""


def test_extract_sections_20f() -> None:
    sections = doc_svc.extract_sections(TWENTY_F_TEXT, "20-F")
    assert "currency and trade risk in China" in sections["risk_factors"]
    assert "lithography machines" in sections["business"]
    assert "Revenue grew" not in sections["business"]


def test_extract_sections_embedded_heading_fallback() -> None:
    text = "Preliminary text. ITEM 1. BUSINESS\nWe sell things.\nITEM 1A. RISK FACTORS\nRisks.\n"
    sections = doc_svc.extract_sections(text, "10-K")
    assert "We sell things." in sections["business"]
    assert "Risks." in sections["risk_factors"]


def test_extract_sections_skips_toc() -> None:
    text = """\
Table of Contents

Item 1.
Business

Item 1A.
Risk Factors

Item 1. Business

We sell real widgets now.

Item 1A. Risk Factors

Real risks: geopolitics in Asia.

Item 2. Properties

Buildings.
"""
    sections = doc_svc.extract_sections(text, "10-K")
    assert "We sell real widgets now." in sections["business"]
    assert "Table of Contents" not in sections["business"]
    assert "Real risks: geopolitics in Asia." in sections["risk_factors"]
    assert "Buildings." not in sections["risk_factors"]


def test_extract_sections_missing_returns_empty() -> None:
    sections = doc_svc.extract_sections("No items here at all.", "10-K")
    assert sections == {
        "business": "",
        "risk_factors": "",
        "legal_proceedings": "",
        "mda": "",
    }


def test_build_document_url(filing_10k: Filing) -> None:
    assert (
        doc_svc.build_document_url(filing_10k)
        == "https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm"
    )


def test_build_document_url_missing_primary_document(filing_10k: Filing) -> None:
    filing_10k.primary_document = ""
    assert doc_svc.build_document_url(filing_10k) == ""


def test_get_latest_annual_context_fetches_and_persists(filing_10k: Filing, monkeypatch) -> None:
    def fake_fetcher(url: str) -> str:
        return f"<html><p>{TEN_K_TEXT.replace(chr(10), '</p><p>')}</p></html>"

    monkeypatch.setattr(doc_svc, "fetch_document_text", lambda f, fetcher=None: TEN_K_TEXT)
    ctx = doc_svc.get_latest_annual_context("test")
    assert ctx.form_type == "10-K"
    assert "We sell widgets." in ctx.sections["business"]
    assert ctx.char_counts["business"] > 0
    doc = FilingDocument.objects.get(filing=filing_10k)
    assert doc.full_text == TEN_K_TEXT
    assert doc.document_type == "10-K"


def test_get_latest_annual_context_idempotent(filing_10k: Filing, monkeypatch) -> None:
    calls = {"n": 0}

    def counting(text: str) -> str:
        calls["n"] += 1
        return text

    def fake_fetch(filing: Filing, fetcher=None) -> str:
        return counting(TEN_K_TEXT)

    monkeypatch.setattr(doc_svc, "fetch_document_text", fake_fetch)
    doc_svc.get_latest_annual_context("test")
    doc_svc.get_latest_annual_context("test")
    assert calls["n"] == 1
    assert FilingDocument.objects.filter(filing=filing_10k).count() == 1


def test_get_latest_annual_context_prefers_latest_10k(
    company: Company, filing_10k: Filing, monkeypatch
) -> None:
    monkeypatch.setattr(doc_svc, "fetch_document_text", lambda f, fetcher=None: "")
    older = Filing.objects.create(
        company=company,
        accession_number="0000320193-24-000001",
        form_type="10-K",
        filing_date=date(2024, 11, 1),
        primary_document="old.htm",
        source_url="https://www.sec.gov/Archives/edgar/data/320193/0000320193-24-000001-index.htm",
    )
    assert doc_svc.get_latest_annual_context("test").accession_number == filing_10k.accession_number
    assert older is not None


def test_get_latest_annual_context_20f_selected(company: Company, monkeypatch) -> None:
    monkeypatch.setattr(doc_svc, "fetch_document_text", lambda f, fetcher=None: "")
    Filing.objects.create(
        company=company,
        accession_number="0000000000-25-000001",
        form_type="20-F",
        filing_date=date(2026, 2, 25),
        primary_document="asml-20251231.htm",
        source_url="https://www.sec.gov/Archives/edgar/data/937966/0000000000-25-000001-index.htm",
    )
    ctx = doc_svc.get_latest_annual_context("test")
    assert ctx.form_type == "20-F"


def test_get_latest_annual_context_unknown_ticker(db) -> None:
    with pytest.raises(doc_svc.FilingNotFoundError):
        doc_svc.get_latest_annual_context("NOSUCH")


def test_get_latest_annual_context_no_annual_forms(company: Company) -> None:
    Filing.objects.create(
        company=company,
        accession_number="0000320193-25-000002",
        form_type="10-Q",
        filing_date=date(2025, 7, 31),
        primary_document="q.htm",
        source_url="https://www.sec.gov/Archives/edgar/data/320193/0000320193-25-000002-index.htm",
    )
    with pytest.raises(doc_svc.FilingNotFoundError):
        doc_svc.get_latest_annual_context("test")


# --- F35.2: ramas híbridas 20-F, _http_get y fetch_document_text ---


def test_extract_20f_hybrid_prefers_split_heading_business() -> None:
    """Headings partidos ("Our"/"business") con cuerpo mayor que el slice del ToC."""
    text = (
        "Item 4. Information on the Company\n"
        "slice corto de referencia\n"
        "Part II\n"
        "Our\n"
        "business\n"
        + ("contenido real del negocio anual " * 100)
        + "\nFinancial\nperformance\ntail\n"
    )
    sections = doc_svc._extract_20f(text)
    assert "contenido real del negocio anual" in sections["business"]
    assert "slice corto" not in sections["business"]
    # Sin marcador de cierre ("Financial"/"performance"): la sección llega hasta el final.
    open_ended = doc_svc._extract_hybrid_business("intro\nOur\nbusiness\ncuerpo sin cierre")
    assert open_ended == "Our\nbusiness\ncuerpo sin cierre"


def test_extract_20f_risk_fallback_wins_when_primary_slice_short() -> None:
    """Risk < MIN_SECTION_CHARS → el fallback "Overview of Risk Factors" gana."""
    text = (
        "Key information\n"
        "corto\n"
        "Item 5. Operating Review\n"
        "Overview of Risk Factors\n" + ("riesgo real de suministro " * 200) + "\n"
    )
    sections = doc_svc._extract_20f(text)
    assert len(sections["risk_factors"]) >= doc_svc.MIN_SECTION_CHARS
    assert "riesgo real de suministro" in sections["risk_factors"]


def test_http_get_success_and_upstream_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        text = "<html>ok</html>"

        def raise_for_status(self) -> None:
            return None

    monkeypatch.setattr(
        doc_svc.requests, "get", lambda url, headers=None, timeout=None: FakeResponse()
    )
    assert doc_svc._http_get("https://sec.gov/x.htm") == "<html>ok</html>"

    def boom(url, headers=None, timeout=None):
        raise doc_svc.requests.RequestException("timeout")

    monkeypatch.setattr(doc_svc.requests, "get", boom)
    with pytest.raises(UpstreamError, match="SEC document fetch failed"):
        doc_svc._http_get("https://sec.gov/x.htm")


def test_fetch_document_text_sanitizes_via_fetcher(filing_10k: Filing) -> None:
    raw = TEN_K_HTML
    out = doc_svc.fetch_document_text(filing_10k, fetcher=lambda url: raw)
    assert "We sell widgets." in out
    assert "<" not in out


def test_fetch_document_text_without_url_raises(filing_10k: Filing) -> None:
    filing_10k.primary_document = ""
    with pytest.raises(UpstreamError, match="sin URL de documento"):
        doc_svc.fetch_document_text(filing_10k)
