"""Tests del extractor del Universo Local (F34.3): dump_universe sin FMP."""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.market.management.commands.dump_universe import build_local_universe


@pytest.mark.django_db
def test_build_local_universe_samples_from_db() -> None:
    from apps.filings.models import Company

    for ticker in ("AAA", "BBB", "CCC", "DDD", "EEE"):
        Company.objects.create(ticker=ticker, cik=f"000{ticker}")
    tickers, from_db, from_map = build_local_universe(3, seed=7)
    assert len(tickers) == 3
    assert from_db == 3
    assert from_map == 0
    assert set(tickers) <= {"AAA", "BBB", "CCC", "DDD", "EEE"}
    # Reproducible con la misma semilla.
    again, _, _ = build_local_universe(3, seed=7)
    assert again == tickers


@pytest.mark.django_db
def test_build_local_universe_falls_back_to_sec_map(monkeypatch) -> None:
    from apps.filings.models import Company
    from apps.filings.services import sec_tickers as sec

    Company.objects.create(ticker="AAA", cik="0001")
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
        Company.objects.create(ticker=ticker, cik=f"000{ticker}")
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
        Company.objects.create(ticker=ticker, cik=f"000{ticker}")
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
