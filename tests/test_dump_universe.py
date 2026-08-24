"""Tests del extractor del Universo Local (F34.3): dump_universe sin FMP."""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.market.management.commands.dump_universe import _eligible, build_local_universe


def test_eligible_predicate() -> None:
    assert _eligible("MSFT", "Nasdaq")
    assert _eligible("MSFT", "NASDAQ")  # case-insensitive
    assert _eligible("KO", "NYSE")
    assert _eligible("LOW", "NYSE")  # Lowe's: termina en W pero es legítimo
    assert _eligible("W", "NYSE")  # Wayfair
    assert _eligible("ROKU", "Nasdaq")  # F34.9: sufijo literal U no mata common stocks
    assert _eligible("BIDU", "Nasdaq")
    assert _eligible("ORLY", "Nasdaq")
    assert _eligible("CARR", "NYSE")
    assert not _eligible("FOO", "OTC")
    assert not _eligible("FOO", "")
    assert not _eligible("FOO", "NYSE American")  # fuera del coto a propósito
    assert not _eligible("BRK-B", "NYSE")  # clases duales exóticas
    assert not _eligible("FOO.PR", "NYSE")  # preferentes
    assert not _eligible("BCCQW", "Nasdaq")  # warrants (5ª posición)
    assert not _eligible("OPENW", "Nasdaq")  # warrants
    assert not _eligible("ABCQU", "NYSE")  # units
    assert not _eligible("BCDER", "Nasdaq")  # rights
    assert not _eligible("XYZQQ", "NYSE")  # quiebra
    assert not _eligible("BCDEY", "Nasdaq")  # ADR/estructura
    assert not _eligible("BCCQWS", "Nasdaq")  # doble sufijo WS


@pytest.mark.django_db
def test_build_local_universe_samples_from_db() -> None:
    from apps.filings.models import Company

    for ticker in ("AAA", "BBB", "CCC", "DDD", "EEE"):
        Company.objects.create(ticker=ticker, cik=f"000{ticker}", exchange="NYSE")
    tickers, from_db, from_map = build_local_universe(3, seed=7)
    assert len(tickers) == 3
    assert from_db == 3
    assert from_map == 0
    assert set(tickers) <= {"AAA", "BBB", "CCC", "DDD", "EEE"}
    # Reproducible con la misma semilla.
    again, _, _ = build_local_universe(3, seed=7)
    assert again == tickers


@pytest.mark.django_db
def test_build_local_universe_excludes_otc_and_exotics(monkeypatch) -> None:
    from apps.filings.models import Company

    monkeypatch.setattr("apps.filings.services.sec_tickers.fetch_entity_map", dict)
    for ticker, exchange in (
        ("OTC1", "OTC"),
        ("OTC2", "NASDAQ OTC"),
        ("EXOT", "NYSE American"),
        ("BRK-B", "NYSE"),
        ("FOO.PR", "NYSE"),
        ("BLANK", ""),
    ):
        Company.objects.create(ticker=ticker, cik=f"000{ticker}", exchange=exchange)
    tickers, from_db, from_map = build_local_universe(10, seed=1)
    assert tickers == []
    assert from_db == 0
    assert from_map == 0


@pytest.mark.django_db
def test_build_local_universe_filters_structural_suffixes_from_db(monkeypatch) -> None:
    """F34.9: la vía DB también purga morralla de quinta posición."""
    from apps.filings.models import Company

    monkeypatch.setattr("apps.filings.services.sec_tickers.fetch_entity_map", dict)
    for ticker in ("OPENW", "ABCQU", "BCDEY"):
        Company.objects.create(ticker=ticker, cik=f"000{ticker}", exchange="NYSE")
    Company.objects.create(ticker="ROKU", cik="000ROKU", exchange="Nasdaq")
    tickers, from_db, from_map = build_local_universe(10, seed=1)
    assert tickers == ["ROKU"]
    assert from_db == 1
    assert from_map == 0


@pytest.mark.django_db
def test_build_local_universe_map_fallback_filters_otc(monkeypatch) -> None:
    from apps.filings.services import sec_tickers as sec

    monkeypatch.setattr(
        "apps.filings.services.sec_tickers.fetch_entity_map",
        lambda: {
            "GOOD": sec.EntityEntry(name="Good Co", cik="0002", exchange="NYSE"),
            "OTCX": sec.EntityEntry(name="OTC Co", cik="0003", exchange="OTC"),
            "PREF-A": sec.EntityEntry(name="Pref Co", cik="0004", exchange="NYSE"),
        },
    )
    tickers, from_db, from_map = build_local_universe(3, seed=7)
    assert tickers == ["GOOD"]
    assert from_db == 0
    assert from_map == 1


@pytest.mark.django_db
def test_build_local_universe_falls_back_to_sec_map(monkeypatch) -> None:
    from apps.filings.models import Company
    from apps.filings.services import sec_tickers as sec

    Company.objects.create(ticker="AAA", cik="0001", exchange="NYSE")
    monkeypatch.setattr(
        "apps.filings.services.sec_tickers.fetch_entity_map",
        lambda: {
            "BBB": sec.EntityEntry(name="B Corp", cik="0002", exchange="NYSE"),
            "CCC": sec.EntityEntry(name="C Corp", cik="0003", exchange="NASDAQ"),
        },
    )
    tickers, from_db, from_map = build_local_universe(3, seed=7)
    assert set(tickers) == {"AAA", "BBB", "CCC"}
    assert from_db == 1
    assert from_map == 2


@pytest.mark.django_db
def test_build_local_universe_empty(monkeypatch) -> None:
    monkeypatch.setattr("apps.filings.services.sec_tickers.fetch_entity_map", dict)
    assert build_local_universe(5, seed=None) == ([], 0, 0)


@pytest.mark.django_db
def test_dump_universe_command_writes_txt(tmp_path) -> None:
    from apps.filings.models import Company

    for ticker in ("AAA", "BBB", "CCC"):
        Company.objects.create(ticker=ticker, cik=f"000{ticker}", exchange="Nasdaq")
    out = tmp_path / "local.txt"
    call_command(
        "dump_universe", "--count", "2", "--seed", "7", "--output", str(out), stdout=StringIO()
    )
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert set(lines) <= {"AAA", "BBB", "CCC"}


@pytest.mark.django_db
def test_dump_universe_command_writes_json(tmp_path) -> None:
    from apps.filings.models import Company

    for ticker in ("AAA", "BBB", "CCC"):
        Company.objects.create(ticker=ticker, cik=f"000{ticker}", exchange="Nasdaq")
    out = tmp_path / "local.json"
    call_command(
        "dump_universe", "--count", "2", "--seed", "7", "--output", str(out), stdout=StringIO()
    )
    data = json.loads(out.read_text(encoding="utf-8"))
    assert isinstance(data, list)
    assert len(data) == 2
    assert set(data) <= {"AAA", "BBB", "CCC"}


@pytest.mark.django_db
def test_dump_universe_command_empty_raises(monkeypatch) -> None:
    monkeypatch.setattr("apps.filings.services.sec_tickers.fetch_entity_map", dict)
    with pytest.raises(CommandError):
        call_command("dump_universe", "--count", "5", stdout=StringIO())


@pytest.mark.django_db
def test_build_local_universe_survives_sec_map_outage(monkeypatch) -> None:
    """F42/F6: mapa SEC caído → universo limitado a DB, sin reventar."""
    from apps.filings.models import Company

    def boom():
        raise RuntimeError("SEC down")

    monkeypatch.setattr("apps.filings.services.sec_tickers.fetch_entity_map", boom)
    for ticker in ("AAA", "BBB"):
        Company.objects.create(ticker=ticker, cik=f"000{ticker}", exchange="Nasdaq")
    tickers, from_db, from_map = build_local_universe(5, seed=1)
    assert tickers == ["AAA", "BBB"]
    assert from_db == 2
    assert from_map == 0  # déficit asumido con gracia: la barrida continúa
