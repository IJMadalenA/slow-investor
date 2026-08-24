"""Tests de la convicción interna (Fase 44: Form 4, código P)."""

from __future__ import annotations

from datetime import date, timedelta

import httpx
import pytest
import respx
from django.test import Client
from django.utils import timezone as dj_timezone

from apps.filings.models import Company, InsiderTransaction
from apps.filings.services.insider import (
    conviction_note,
    ingest_insiders,
    parse_form4,
)


@pytest.fixture(autouse=True)
def _isolated_cache():
    """fetch_cached (TTL 6h en submissions) contamina entre tests sin esto."""
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


FORM4_XML = b"""<?xml version="1.0"?>
<ownershipDocument xmlns="http://www.sec.gov/edgar/document/thirteenf/ownership">
  <issuer><issuerName>Test Corp</issuerName></issuer>
  <reportingOwner>
    <reportingOwnerId><reportingOwnerName>JANE DOE</reportingOwnerName></reportingOwnerId>
    <reportingOwnerRelationship>
      <isDirector>false</isDirector>
      <isOfficer>true</isOfficer>
      <isTenPercentOwner>false</isTenPercentOwner>
      <officerTitle>Chief Financial Officer</officerTitle>
    </reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <securityTitle><value>Common Stock</value></securityTitle>
      <transactionDate><value>2026-08-10</value></transactionDate>
      <transactionShares><value>5000</value></transactionShares>
      <pricePerShare><value>42.5</value></pricePerShare>
      <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      <transactionCode>P</transactionCode>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <securityTitle><value>Common Stock</value></securityTitle>
      <transactionDate><value>2026-08-11</value></transactionDate>
      <transactionShares><value>1000</value></transactionShares>
      <pricePerShare><value>0</value></pricePerShare>
      <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      <transactionCode>A</transactionCode>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <securityTitle><value>Common Stock</value></securityTitle>
      <transactionDate><value>2026-08-12</value></transactionDate>
      <transactionShares><value>2000</value></transactionShares>
      <pricePerShare><value>43.0</value></pricePerShare>
      <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
      <transactionCode>S</transactionCode>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
</ownershipDocument>
"""


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="TEST", cik="0001652044")


def test_parse_form4_keeps_only_open_market_purchases() -> None:
    rows = parse_form4(FORM4_XML)
    assert len(rows) == 1  # 'A' a precio 0 y venta 'S' excluidos
    row = rows[0]
    assert row["row_index"] == 0
    assert row["reporter_name"] == "JANE DOE"
    assert row["reporter_role"] == "Chief Financial Officer"
    assert row["is_officer"] is True
    assert row["is_director"] is False
    assert row["shares"] == 5000.0
    assert row["price_per_share"] == 42.5
    assert row["total_value"] == pytest.approx(212_500.0)
    assert row["transaction_date"] == date(2026, 8, 10)


def test_parse_form4_corrupt_xml_returns_empty() -> None:
    assert parse_form4(b"<ownershipDocument><unclosed>") == []
    assert parse_form4(b"") == []


@pytest.mark.django_db
def test_ingest_insiders_idempotent(company: Company, monkeypatch) -> None:
    from apps.filings.services import insider as mod

    monkeypatch.setattr(
        mod,
        "_recent_form4s",
        lambda cik, today: [
            {"accession": "0001234-56-000001", "document": "x.xml", "filed": "2026-08-12"}
        ],
    )
    monkeypatch.setattr(
        mod,
        "fetch_cached",
        lambda key, fetcher, **kw: FORM4_XML,
    )
    first = ingest_insiders("TEST")
    second = ingest_insiders("TEST")
    assert first == {"created": 1, "updated": 0, "filings_seen": 1}
    assert second["created"] == 0
    assert second["updated"] == 1
    assert InsiderTransaction.objects.filter(company=company).count() == 1


@pytest.mark.django_db
def test_ingest_insiders_unknown_ticker_is_noop(monkeypatch) -> None:
    monkeypatch.setattr(
        "apps.filings.services.insider._recent_form4s",
        lambda cik, today: (_ for _ in ()).throw(AssertionError),
    )
    assert ingest_insiders("GHOST") == {"created": 0, "updated": 0, "filings_seen": 0}


@pytest.mark.django_db
def test_conviction_note_with_and_without_activity(company: Company) -> None:
    empty = conviction_note("TEST")
    assert "sin compras open-market" in empty

    InsiderTransaction.objects.create(
        company=company,
        accession_number="acc-1",
        row_index=0,
        transaction_date=date.today() - timedelta(days=3),
        filing_date=date.today() - timedelta(days=2),
        reporter_name="JANE DOE",
        reporter_role="CFO",
        is_officer=True,
        shares=5000,
        price_per_share=42.5,
        total_value=212_500.0,
    )
    note = conviction_note("TEST")
    assert "1 compras" in note
    assert "$212,500" in note
    assert "CFO" in note


@pytest.mark.django_db
def test_insiders_endpoint_filters_by_days(company: Company) -> None:
    InsiderTransaction.objects.create(
        company=company,
        accession_number="acc-new",
        row_index=0,
        transaction_date=dj_timezone.now().date(),
        filing_date=dj_timezone.now().date(),
        reporter_name="CEO",
        reporter_role="CEO",
        is_officer=True,
        shares=100,
        price_per_share=10.0,
        total_value=1000.0,
    )
    old = InsiderTransaction.objects.create(
        company=company,
        accession_number="acc-old",
        row_index=0,
        transaction_date=date.today() - timedelta(days=180),
        filing_date=date.today() - timedelta(days=179),
        reporter_name="OLD",
        reporter_role="Director",
        is_director=True,
        shares=50,
        price_per_share=9.0,
        total_value=450.0,
    )
    client = Client()
    response = client.get("/api/v1/companies/TEST/insiders")
    assert response.status_code == 200
    body = response.json()
    assert [r["reporter_name"] for r in body] == ["CEO"]

    wide = client.get("/api/v1/companies/TEST/insiders?days=365")
    names = [r["reporter_name"] for r in wide.json()]
    assert names == ["CEO", "OLD"]
    assert old.total_value == 450.0


@pytest.mark.django_db
def test_ensure_data_runs_insider_step(company: Company, monkeypatch) -> None:
    """F44: el paso insiders corre dentro de ensure_data (7 pasos)."""
    calls: list[str] = []

    def ok(label: str):
        def fn(*args, **kwargs):
            calls.append(label)

        return fn

    monkeypatch.setattr("apps.filings.services.ingestion.ingest_company", ok("filings"))
    monkeypatch.setattr("apps.fundamentals.services.statements.ingest_statements", ok("financials"))
    monkeypatch.setattr("apps.market.services.prices.ingest_prices", ok("prices"))
    monkeypatch.setattr("apps.filings.services.document.get_latest_annual_context", ok("10-K"))
    monkeypatch.setattr("apps.filings.services.insider.ingest_insiders", ok("insiders"))
    monkeypatch.setattr("apps.market.services.dividends.ingest_dividends", ok("dividends"))

    from apps.core.services.pipeline import ensure_data

    errors = ensure_data("TEST")
    assert errors == []
    assert calls[-1] == "dividends"  # F45: dividends es el último paso
    assert "insiders" in calls


def test_recent_form4s_filters_form_window_and_cap(company, monkeypatch) -> None:
    from apps.filings.services import insider as mod

    today = date.today()
    old = (today - timedelta(days=200)).isoformat()
    fresh1 = (today - timedelta(days=5)).isoformat()
    fresh2 = (today - timedelta(days=1)).isoformat()

    def fake_json(url):
        return {
            "filings": {
                "recent": {
                    "form": ["4", "SC 13G", "4", "4"],
                    "accessionNumber": ["a1", "b2", "a3", "a4-old"],
                    "primaryDocument": ["f1.xml", "f2.xml", "f3.xml", "f4.xml"],
                    "filingDate": [fresh1, fresh2, fresh2, old],
                }
            }
        }

    monkeypatch.setattr(mod, "_fetch_json", fake_json)
    out = mod._recent_form4s(company.cik, today)
    assert out == [
        {"accession": "a1", "document": "f1.xml", "filed": fresh1},
        {"accession": "a3", "document": "f3.xml", "filed": fresh2},
    ]


def test_recent_form4s_caps_at_max(company, monkeypatch) -> None:
    from apps.filings.services import insider as mod

    today = date.today()
    fresh = (today - timedelta(days=2)).isoformat()
    n = mod.MAX_FILINGS + 5

    def fake_json(url):
        return {
            "filings": {
                "recent": {
                    "form": ["4"] * n,
                    "accessionNumber": [f"a{i}" for i in range(n)],
                    "primaryDocument": [f"f{i}.xml" for i in range(n)],
                    "filingDate": [fresh] * n,
                }
            }
        }

    monkeypatch.setattr(mod, "_fetch_json", fake_json)
    assert len(mod._recent_form4s(company.cik, today)) == mod.MAX_FILINGS


@pytest.mark.django_db
def test_ingest_full_path_with_network_layer_mocked(company, monkeypatch) -> None:
    """Ruta completa: submissions JSON falso + XML falso, fetch_cached real."""
    from apps.filings.services import insider as mod

    today = date.today()
    fresh = (today - timedelta(days=3)).isoformat()

    def fake_submissions(url):
        return {
            "filings": {
                "recent": {
                    "form": ["4"],
                    "accessionNumber": ["0001234-56-000009"],
                    "primaryDocument": ["primary_doc.xml"],
                    "filingDate": [fresh],
                }
            }
        }

    monkeypatch.setattr(mod, "_fetch_json", fake_submissions)
    monkeypatch.setattr(mod, "_fetch_xml", lambda url: FORM4_XML)
    result = ingest_insiders("TEST")
    assert result == {"created": 1, "updated": 0, "filings_seen": 1}
    row = InsiderTransaction.objects.get(accession_number="0001234-56-000009")
    assert row.filing_date == date.fromisoformat(fresh)


@pytest.mark.django_db
def test_ingest_skips_inaccessible_form4(company, monkeypatch) -> None:
    """Form 4 inaccesible → warning y skip; nunca lanza (regla de la casa)."""
    from apps.filings.services import insider as mod

    fresh = (date.today() - timedelta(days=1)).isoformat()

    monkeypatch.setattr(
        mod,
        "_fetch_json",
        lambda url: {
            "filings": {
                "recent": {
                    "form": ["4"],
                    "accessionNumber": ["x1"],
                    "primaryDocument": ["p.xml"],
                    "filingDate": [fresh],
                }
            }
        },
    )

    def boom(url):
        raise RuntimeError("SEC timeout")

    monkeypatch.setattr(mod, "_fetch_xml", boom)
    result = ingest_insiders("TEST")
    assert result == {"created": 0, "updated": 0, "filings_seen": 1}


@pytest.mark.django_db
def test_conviction_note_unknown_ticker_empty() -> None:
    assert conviction_note("GHOST") == ""


def test_recent_form4s_without_cik_returns_empty() -> None:
    from apps.filings.services import insider as mod

    assert mod._recent_form4s(None, date.today()) == []
    assert mod._recent_form4s("", date.today()) == []


def test_value_helpers_tolerate_garbage() -> None:
    import xml.etree.ElementTree as ET

    from apps.filings.services.insider import _num_value, _value_of

    assert _value_of(None, "value") == ""
    root = ET.fromstring("<a><b><value>12.5</value></b><c><value>oops</value></c></a>")
    b = next(el for el in root.iter() if el.tag == "b")
    c = next(el for el in root.iter() if el.tag == "c")
    assert _num_value(b, "value") == 12.5
    assert _num_value(c, "value") is None


def test_parse_form4_skips_transaction_with_bad_date() -> None:
    xml = FORM4_XML.replace(b"<value>2026-08-10</value>", b"<value>not-a-date</value>")
    rows = parse_form4(xml)
    assert rows == []


@pytest.mark.django_db
@respx.mock
def test_ingest_hits_real_http_layer(company, monkeypatch) -> None:
    """F44: respx intercepta httpx real → cuerpos _fetch_json/_fetch_xml cubiertos."""
    fresh = (date.today() - timedelta(days=1)).isoformat()
    submissions_url = "https://data.sec.gov/submissions/CIK0001652044.json"
    archive_url = "https://www.sec.gov/Archives/edgar/data/1652044/000123456000009/primary_doc.xml"
    respx.get(submissions_url).mock(
        return_value=httpx.Response(
            200,
            json={
                "filings": {
                    "recent": {
                        "form": ["4"],
                        "accessionNumber": ["0001234-56-000009"],
                        "primaryDocument": ["primary_doc.xml"],
                        "filingDate": [fresh],
                    }
                }
            },
        )
    )
    respx.get(archive_url).mock(return_value=httpx.Response(200, content=FORM4_XML))

    result = ingest_insiders("TEST")
    assert result["created"] == 1


def test_row_index_is_table_position_not_match_position() -> None:
    """F44/D1: el índice es la POSICIÓN EN LA TABLA (todos los tx), no la del
    subconjunto filtrado. Fija la semántica: cambiar el filtro mañana no debe
    reasignar índices de filas ya persistidas."""
    xml = (
        b"<ownershipDocument>"
        b"<reportingOwner><reportingOwnerId><reportingOwnerName>OWNER</reportingOwnerName>"
        b"</reportingOwnerId></reportingOwner>"
        b"<nonDerivativeTable>"
        # pos 0: venta S (filtrada)
        b"<nonDerivativeTransaction><transactionCode>S</transactionCode>"
        b"<transactionShares><value>100</value></transactionShares>"
        b"<pricePerShare><value>10</value></pricePerShare>"
        b"<transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>"
        b"<transactionDate><value>2026-08-01</value></transactionDate></nonDerivativeTransaction>"
        # pos 1: grant A a precio 0 (filtrada)
        b"<nonDerivativeTransaction><transactionCode>A</transactionCode>"
        b"<transactionShares><value>200</value></transactionShares>"
        b"<pricePerShare><value>0</value></pricePerShare>"
        b"<transactionDate><value>2026-08-02</value></transactionDate></nonDerivativeTransaction>"
        # pos 2: compra P válida
        b"<nonDerivativeTransaction><transactionCode>P</transactionCode>"
        b"<transactionShares><value>300</value></transactionShares>"
        b"<pricePerShare><value>11</value></pricePerShare>"
        b"<transactionDate><value>2026-08-03</value></transactionDate></nonDerivativeTransaction>"
        # pos 3: P con shares=0 (filtrada por materialidad)
        b"<nonDerivativeTransaction><transactionCode>P</transactionCode>"
        b"<transactionShares><value>0</value></transactionShares>"
        b"<pricePerShare><value>11</value></pricePerShare>"
        b"<transactionDate><value>2026-08-04</value></transactionDate></nonDerivativeTransaction>"
        b"</nonDerivativeTable></ownershipDocument>"
    )
    rows = parse_form4(xml)
    assert len(rows) == 1
    assert rows[0]["row_index"] == 2  # posición real en la tabla, no 0


def test_recent_form4s_skips_malformed_filing_date(company, monkeypatch) -> None:
    """F44/D4: filingDate basura → fila saltada sin reventar."""
    from apps.filings.services import insider as mod

    fresh = (date.today() - timedelta(days=2)).isoformat()

    def fake_json(url):
        return {
            "filings": {
                "recent": {
                    "form": ["4", "4"],
                    "accessionNumber": ["ok-1", "bad-2"],
                    "primaryDocument": ["a.xml", "b.xml"],
                    "filingDate": [fresh, "no-es-fecha"],
                }
            }
        }

    monkeypatch.setattr(mod, "_fetch_json", fake_json)
    out = mod._recent_form4s(company.cik, date.today())
    assert [e["accession"] for e in out] == ["ok-1"]
