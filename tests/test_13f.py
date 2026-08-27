"""Tests de la ingesta 13F (F56.b)."""

from __future__ import annotations

import json

import httpx
import pytest
from django.core.management import call_command

from apps.whales.models import Filer13FHolding, WatchedFiler

# Fixture real: estructura exacta del infoTable de Berkshire Q2 2026 (namespace incluido).
INFOTABLE_XML = """<?xml version="1.0"?>
<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
  <infoTable>
    <nameOfIssuer>ALLY FINL INC</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>02005N100</cusip>
    <value>577211815</value>
    <shrsOrPrnAmt><sshPrnamt>12561737</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
    <investmentDiscretion>DFND</investmentDiscretion>
    <votingAuthority><Sole>12561737</Sole></votingAuthority>
  </infoTable>
  <infoTable>
    <nameOfIssuer>APPLE INC</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>037833100</cusip>
    <value>300000000000</value>
    <shrsOrPrnAmt><sshPrnamt>300000000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
  <infoTable>
    <nameOfIssuer>PRINCIPAL EXCLUIDA</nameOfIssuer>
    <cusip>000000500</cusip>
    <value>999999</value>
    <shrsOrPrnAmt><sshPrnamt>1000</sshPrnamt><sshPrnamtType>PRN</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
</informationTable>
"""

INDEX_JSON = json.dumps(
    {
        "directory": {
            "item": [
                {"name": "primary_doc.xml"},
                {"name": "56757.xml"},
            ]
        }
    }
)

SUBMISSIONS = {
    "filings": {
        "recent": {
            "form": ["13F-HR", "13F-HR/A", "4"],
            "accessionNumber": [
                "0000000001-26-000001",
                "0000000001-26-000002",
                "0000000000-00-000001",
            ],
            "primaryDocument": ["xslForm13F_X02/primary_doc.xml"] * 3,
            "filingDate": ["2026-08-14", "2026-08-20", "2026-08-01"],
            "reportDate": ["2026-06-30", "2026-06-30", "2026-08-01"],
        }
    }
}


@pytest.fixture(autouse=True)
def _cache_clear():
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def filer(db) -> WatchedFiler:
    # La migración 0002 ya seedea Berkshire en la BD de test — se reutiliza.
    return WatchedFiler.objects.get(cik="0001067983", kind=WatchedFiler.KIND_SUPERINVESTOR)


def _patch_network(monkeypatch, *, index_json: str = INDEX_JSON) -> dict[str, int]:
    calls = {"submissions": 0}

    def fake_json(url: str) -> dict:
        assert "submissions" in url
        calls["submissions"] += 1
        return SUBMISSIONS

    def fake_text(url: str) -> str:
        assert url.endswith("/index.json")
        return index_json

    def fake_bytes(url: str) -> bytes:
        return INFOTABLE_XML.encode()

    import apps.whales.services.ingest_13f as mod

    monkeypatch.setattr(mod, "_fetch_json", fake_json)
    monkeypatch.setattr(mod, "_fetch_text", fake_text)
    monkeypatch.setattr(mod, "_fetch_bytes", fake_bytes)
    return calls


def test_quarter_helpers() -> None:
    from apps.whales.services.ingest_13f import previous_quarter, quarter_of

    assert quarter_of("2026-06-30") == "2026Q2"
    assert quarter_of("2025-12-31") == "2025Q4"
    assert previous_quarter("2026Q1") == "2025Q4"
    assert previous_quarter("2025Q4") == "2025Q3"


def test_latest_accessions_dedupe_amendments(filer, monkeypatch) -> None:
    """HR y HR/A del mismo reportDate → UNA entrada (gana la enmienda más tardía)."""
    _patch_network(monkeypatch)
    from apps.whales.services.ingest_13f import latest_13f_accessions

    targets = latest_13f_accessions(filer.cik, quarters=2)
    assert len(targets) == 1  # solo hay un reportDate en el fixture
    assert targets[0]["accession"] == "0000000001-26-000002"  # HR/A del 2026-08-20 gana
    assert targets[0]["quarter"] == "2026Q2"


def test_parse_info_table_namespace_units_and_prn_filter() -> None:
    from apps.whales.services.ingest_13f import parse_info_table

    rows = parse_info_table(INFOTABLE_XML.encode())
    assert len(rows) == 2  # la PRN queda excluida
    ally = next(r for r in rows if r["cusip"] == "02005N100")
    assert ally["issuer_name"] == "ALLY FINL INC"
    assert ally["shares"] == 12_561_737
    assert ally["value_usd"] == 577_211_815  # USD enteros (SEC 2023, sin x1000)


def test_parse_corrupt_returns_empty() -> None:
    from apps.whales.services.ingest_13f import parse_info_table

    assert parse_info_table(b"<infoTable><unclosed>") == []


def test_ingest_filer_idempotent(filer, monkeypatch) -> None:
    from apps.whales.services.ingest_13f import ingest_filer

    _patch_network(monkeypatch)
    first = ingest_filer(filer, quarters=2)
    assert first == {"created": 2, "updated": 0}
    second = ingest_filer(filer, quarters=2)
    assert second == {"created": 0, "updated": 2}
    assert Filer13FHolding.objects.filter(filer=filer, quarter="2026Q2").count() == 2


def test_quarters_delta_full_matrix(filer, monkeypatch) -> None:
    """NEW · ADDED · REDUCED · EXITED — la matriz completa."""
    from apps.whales.services.ingest_13f import quarters_delta

    Filer13FHolding.objects.create(
        filer=filer,
        quarter="2026Q1",
        issuer_name="HELD SAME",
        cusip="111",
        shares=100,
        value_usd=1000,
    )
    Filer13FHolding.objects.create(
        filer=filer, quarter="2026Q1", issuer_name="BUILDER", cusip="222", shares=50, value_usd=500
    )
    Filer13FHolding.objects.create(
        filer=filer, quarter="2026Q1", issuer_name="ESCAPED", cusip="333", shares=70, value_usd=700
    )
    Filer13FHolding.objects.create(
        filer=filer, quarter="2026Q1", issuer_name="TRIMMER", cusip="444", shares=50, value_usd=500
    )
    Filer13FHolding.objects.create(
        filer=filer,
        quarter="2026Q2",
        issuer_name="HELD SAME",
        cusip="111",
        shares=100,
        value_usd=1000,
    )
    Filer13FHolding.objects.create(
        filer=filer,
        quarter="2026Q2",
        issuer_name="BUILDER",
        cusip="222",
        shares=120,
        value_usd=1200,
    )
    Filer13FHolding.objects.create(
        filer=filer, quarter="2026Q2", issuer_name="TRIMMER", cusip="444", shares=10, value_usd=100
    )
    Filer13FHolding.objects.create(
        filer=filer, quarter="2026Q2", issuer_name="NEWCOMER", cusip="555", shares=80, value_usd=800
    )

    deltas = quarters_delta(filer)
    by_action = {
        d["action"]: {d["issuer_name"] for d in deltas if d["action"] == d["action"]}
        for d in deltas
    }
    actions = {(d["issuer_name"], d["action"]) for d in deltas}
    assert ("NEWCOMER", "NEW") in actions
    assert ("BUILDER", "ADDED") in actions
    assert ("TRIMMER", "REDUCED") in actions
    assert ("ESCAPED", "EXITED") in actions
    assert ("HELD SAME", "SIN CAMBIO") not in actions
    added = next(d for d in deltas if d["issuer_name"] == "BUILDER")
    assert added["shares_prev"] == 50
    assert added["shares"] == 120
    exited = next(d for d in deltas if d["issuer_name"] == "ESCAPED")
    assert exited["shares"] == 0
    assert exited["shares_prev"] == 70
    assert by_action


def test_quarters_delta_empty_filer(filer) -> None:
    from apps.whales.services.ingest_13f import quarters_delta

    assert quarters_delta(filer) == []


# --- comando ---


@pytest.mark.django_db
def test_command_ingest_all(filer, monkeypatch) -> None:
    """ALL procesa el roster completo seedeado (13 filers de la migración)."""
    _patch_network(monkeypatch)
    called = {"n": 0}
    cmd_mod = "apps.whales.management.commands.ingest_13f"

    def counting(f, quarters=2):
        called["n"] += 1
        return {"created": 0, "updated": 0}

    monkeypatch.setattr(f"{cmd_mod}.ingest_filer", counting)
    buffer = io_string()
    call_command("ingest_13f", sleep=0, stdout=buffer)
    assert called["n"] == 13
    assert "[OK] Berkshire Hathaway" in buffer.getvalue()


@pytest.mark.django_db
def test_command_filter_by_name_fragment(filer, monkeypatch) -> None:
    _patch_network(monkeypatch)
    from apps.whales.management.commands import ingest_13f as cmd

    seen: list[str] = []
    monkeypatch.setattr(
        cmd,
        "ingest_filer",
        lambda f, quarters=2: seen.append(f.name) or {"created": 0, "updated": 0},
    )
    buffer = io_string()
    call_command("ingest_13f", filer="Berkshire", sleep=0, stdout=buffer)
    assert seen == ["Berkshire Hathaway"]

    from django.core.management.base import CommandError

    with pytest.raises(CommandError, match="ningún filer"):
        call_command("ingest_13f", filer="INEXISTENTE", sleep=0, stdout=buffer)


def io_string():
    import io

    return io.StringIO()


# --- Cobertura de wrappers HTTP, rutas de fallo y modelos (barra 56.b) ---


def test_http_wrappers(monkeypatch) -> None:
    """_fetch_json/_fetch_text/_fetch_bytes con httpx real mockeado."""
    import apps.whales.services.ingest_13f as mod

    class FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

        text = '{"a": 1}'
        content = b"<xml/>"

    monkeypatch.setattr(mod.httpx, "get", lambda url, **kw: FakeResp({"ok": True}))
    assert mod._fetch_json("http://x") == {"ok": True}
    assert mod._fetch_text("http://x") == '{"a": 1}'
    assert mod._fetch_bytes("http://x") == b"<xml/>"


def test_resolve_info_tables_skips_primary_doc(filer, monkeypatch) -> None:
    """primary_doc.xml fuera; los .xml restantes entran en orden."""
    from apps.whales.services.ingest_13f import resolve_info_tables

    _patch_network(monkeypatch)  # index.json fixture: primary_doc + 56757.xml
    urls = resolve_info_tables(filer.cik, "0001193125-26-352200")
    assert len(urls) == 1
    assert urls[0].endswith("/56757.xml")
    assert "xslF" not in urls[0]
    assert "primary_doc" not in urls[0]


def test_resolve_info_tables_index_down_returns_empty(filer, monkeypatch) -> None:
    import apps.whales.services.ingest_13f as mod
    from apps.whales.services.ingest_13f import resolve_info_tables

    def boom(url):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(mod, "_fetch_text", boom)
    assert resolve_info_tables(filer.cik, "0001-26-1") == []


def test_ingest_filer_table_unreachable_continues(filer, monkeypatch) -> None:
    """Tabla inaccesible: warning + skip, contadores a cero, sin excepción."""
    from apps.core.services.client import UpstreamError
    from apps.whales.services import ingest_13f as mod

    _patch_network(monkeypatch)

    def dead_table(key, fetcher, **kw):
        raise UpstreamError("SEC rate limit")

    monkeypatch.setattr(mod, "fetch_cached", dead_table)
    result = mod.ingest_filer(filer, quarters=2)
    assert result == {"created": 0, "updated": 0}
    assert Filer13FHolding.objects.count() == 0


def test_parse_info_table_bad_values_skipped() -> None:
    """shares/value no numéricos → fila descartada sin explotar."""
    from apps.whales.services.ingest_13f import parse_info_table

    xml = (
        '<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">'
        "<infoTable><nameOfIssuer>X</nameOfIssuer><cusip>1</cusip>"
        "<value>N/A</value>"
        "<shrsOrPrnAmt><sshPrnamt>?</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>"
        "</infoTable></informationTable>"
    )
    assert parse_info_table(xml.encode()) == []


def test_filer_model_pad_and_str(db) -> None:
    """CIK se normaliza a 10 dígitos en save(); __str__ con kind."""
    f = WatchedFiler.objects.create(cik="999", name="Small Filer")
    f.refresh_from_db()
    assert f.cik == "0000000999"
    assert "superinvestor" in str(f)


@pytest.mark.django_db
def test_filer_invalid_cik_rejected() -> None:
    from django.core.exceptions import ValidationError

    dirty = WatchedFiler(cik="12AB", name="Basura")
    with pytest.raises(ValidationError):
        dirty.full_clean()


@pytest.mark.django_db
def test_command_filter_by_cik(filer, monkeypatch) -> None:
    """--filer con CIK (sin padding) filtra por cik normalizado."""
    from apps.whales.management.commands import ingest_13f as cmd

    seen: list[str] = []
    monkeypatch.setattr(
        cmd,
        "ingest_filer",
        lambda f, quarters=2: seen.append(f.name) or {"created": 0, "updated": 0},
    )
    buffer = io_string()
    call_command("ingest_13f", filer="1067983", sleep=0, stdout=buffer)
    assert seen == ["Berkshire Hathaway"]


def test_holding_str(filer) -> None:
    Filer13FHolding.objects.create(
        filer=filer,
        quarter="2026Q2",
        issuer_name="ALLY FINL INC",
        cusip="02005N100",
        shares=1,
        value_usd=1,
    )
    row = Filer13FHolding.objects.first()
    assert "Berkshire Hathaway" in str(row)
    assert "ALLY FINL INC" in str(row)


# --- Mini-lote post-auditoría 56.b ---


def test_dedupe_amendment_wins_even_with_earlier_filing_date(filer, monkeypatch) -> None:
    """B5: HR/A SIEMPRE gana sobre HR, aunque su filing sea anterior."""
    import apps.whales.services.ingest_13f as mod

    submissions = {
        "filings": {
            "recent": {
                "form": ["13F-HR", "13F-HR/A"],
                "accessionNumber": ["0000000001-26-000010", "0000000001-26-000011"],
                "primaryDocument": ["xslForm13F_X02/primary_doc.xml"] * 2,
                "filingDate": ["2026-08-20", "2026-08-15"],  # A anterior al HR
                "reportDate": ["2026-06-30", "2026-06-30"],
            }
        }
    }
    monkeypatch.setattr(mod, "_fetch_json", lambda url: submissions)
    targets = mod.latest_13f_accessions(filer.cik, quarters=2)
    assert targets[0]["accession"] == "0000000001-26-000011"  # la enmienda


def test_latest_accessions_skips_empty_report_date(filer, monkeypatch) -> None:
    """B6: filas sin reportDate se ignoran sin explotar."""
    import apps.whales.services.ingest_13f as mod

    submissions = {
        "filings": {
            "recent": {
                "form": ["13F-HR", "13F-HR"],
                "accessionNumber": ["0000000001-26-000001", "0000000001-26-000002"],
                "primaryDocument": ["x"] * 2,
                "filingDate": ["2026-08-14", "2026-05-14"],
                "reportDate": ["", "2026-03-31"],
            }
        }
    }
    monkeypatch.setattr(mod, "_fetch_json", lambda url: submissions)
    targets = mod.latest_13f_accessions(filer.cik, quarters=2)
    assert [t["report_date"] for t in targets] == ["2026-03-31"]


def test_ingest_table_fetch_failure_hits_ingest_except(filer, monkeypatch) -> None:
    """B6: index OK pero la TABLA cae → el except de ingest_filer actúa."""
    import apps.whales.services.ingest_13f as mod
    from apps.core.services.client import UpstreamError

    _patch_network(monkeypatch)
    table_calls = {"n": 0}

    def key_aware_cache(key, fetcher, **kw):
        if key.startswith("sec:13ftable:"):
            table_calls["n"] += 1
            raise UpstreamError("tabla inaccesible")
        return fetcher()  # submissions/index OK

    monkeypatch.setattr(mod, "fetch_cached", key_aware_cache)
    result = mod.ingest_filer(filer, quarters=2)
    assert result == {"created": 0, "updated": 0}
    assert table_calls["n"] >= 1  # el except de la tabla sí se ejecutó
    assert Filer13FHolding.objects.count() == 0


def test_resolve_rejects_traversal_and_bad_accession(filer, monkeypatch) -> None:
    """B2: frontera dura en el 13F también — hermética, cero red real."""
    import apps.whales.services.ingest_13f as mod
    from apps.whales.services.ingest_13f import resolve_info_tables

    evil_index = json.dumps(
        {"directory": {"item": [{"name": "../../evil.xml"}, {"name": "ok.xml"}]}}
    )
    monkeypatch.setattr(mod, "_fetch_text", lambda url: evil_index)

    # accession malformado → frontera, sin siquiera consultar index.
    assert resolve_info_tables(filer.cik, "0000000001/26/000001") == []

    # accession válido + index con traversal → el nombre evil se filtra.
    urls = resolve_info_tables(filer.cik, "0000000001-26-000001")
    assert urls
    assert all("evil" not in u for u in urls)
    assert all("ok.xml" in u for u in urls)
