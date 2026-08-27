"""Tests del backfill de insiders (F56.a)."""

from __future__ import annotations

import pytest
from django.core.management import call_command

from apps.core.services.margin_watch import WATCHLIST_PATH
from apps.filings.models import Company, InsiderTransaction

INGEST_OK = {"created": 3, "updated": 1, "filings_seen": 5}


@pytest.fixture
def universe(db) -> tuple[Company, Company]:
    with_cik = Company.objects.create(ticker="INSA", cik="0000000701", name="Alpha")
    no_cik = Company.objects.create(ticker="INSC", cik="", name="Ghost")
    return with_cik, no_cik


def _run(options: dict | None = None) -> None:
    original = WATCHLIST_PATH.read_text(encoding="utf-8")
    WATCHLIST_PATH.write_text('{"tickers": ["INSA", "INSC"]}', encoding="utf-8")
    try:
        call_command(
            "insider_backfill",
            sleep=0,
            **(options or {}),
            stdout=type("O", (), {"write": staticmethod(lambda *_: None)})(),
        )
    finally:
        WATCHLIST_PATH.write_text(original, encoding="utf-8")


@pytest.mark.django_db
def test_backfill_ingests_pending_and_skips_no_cik(universe, monkeypatch) -> None:
    """Procesa las del universo con CIK; las sin CIK se saltan con contador."""
    calls: list[str] = []

    def fake_ingest(symbol: str):
        calls.append(symbol)
        return INGEST_OK

    monkeypatch.setattr(
        "apps.filings.management.commands.insider_backfill.ingest_insiders", fake_ingest
    )
    _run()

    assert calls == ["INSA"]  # INSC sin CIK fuera
    InsiderTransaction.objects.create(
        company=universe[0],
        reporter_name="r",
        accession_number="0000000-00-000099",
        row_index=0,
        transaction_date="2026-08-01",
    )


@pytest.mark.django_db
def test_backfill_checkpoint_skips_companies_with_rows(universe, monkeypatch) -> None:
    """Empresas con transacciones existentes no se re-ingestan sin --force."""
    InsiderTransaction.objects.create(
        company=universe[0],
        reporter_name="r",
        accession_number="0000000-00-000099",
        row_index=0,
        transaction_date="2026-08-01",
    )
    calls: list[str] = []

    monkeypatch.setattr(
        "apps.filings.management.commands.insider_backfill.ingest_insiders",
        lambda symbol: calls.append(symbol) or INGEST_OK,
    )
    _run()
    assert calls == []  # INSA ya tiene filas → checkpoint la salta


@pytest.mark.django_db
def test_backfill_force_reingests_everything(universe, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        "apps.filings.management.commands.insider_backfill.ingest_insiders",
        lambda symbol: calls.append(symbol) or INGEST_OK,
    )
    _run({"force": True})
    assert calls == ["INSA"]  # --force ignora el checkpoint


@pytest.mark.django_db
def test_backfill_respects_limit(universe, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        "apps.filings.management.commands.insider_backfill.ingest_insiders",
        lambda symbol: calls.append(symbol) or INGEST_OK,
    )
    _run({"limit": 1})
    assert len(calls) == 1


@pytest.mark.django_db
def test_backfill_survives_ingest_failure(universe, monkeypatch) -> None:
    def boom(symbol: str):
        raise RuntimeError("SEC caída")

    monkeypatch.setattr("apps.filings.management.commands.insider_backfill.ingest_insiders", boom)
    _run()  # no debe explotar aunque ingest falle


@pytest.mark.django_db
def test_backfill_updated_only_does_not_count_as_purchase(universe, monkeypatch) -> None:
    """C1: re-ingesta idempotente (solo updated) no infla 'empresas con compras'."""
    import io

    buffer = io.StringIO()

    def fake_ingest(symbol: str):
        return {"created": 0, "updated": 4, "filings_seen": 6}

    monkeypatch.setattr(
        "apps.filings.management.commands.insider_backfill.ingest_insiders", fake_ingest
    )
    original = WATCHLIST_PATH.read_text(encoding="utf-8")
    WATCHLIST_PATH.write_text('{"tickers": ["INSA"]}', encoding="utf-8")
    try:
        call_command(
            "insider_backfill",
            sleep=0,
            stdout=buffer,
        )
    finally:
        WATCHLIST_PATH.write_text(original, encoding="utf-8")

    joined = buffer.getvalue()
    assert "0 empresas con compras" in joined
    assert "4 actualizadas" in joined
