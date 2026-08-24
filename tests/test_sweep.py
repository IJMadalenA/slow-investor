"""Tests de la Caza Total (Fase 42: barrido SEC completo y reanudable)."""

from __future__ import annotations

import json
from io import StringIO

import pytest
from django.core.management import call_command

from apps.core.utils.universe import full_local_universe
from apps.filings.models import Company, IngestionBlock


def _company(ticker: str, *, exchange: str = "Nasdaq", cik: str = "0000000001") -> Company:
    return Company.objects.create(ticker=ticker, exchange=exchange, cik=cik)


@pytest.mark.django_db
def test_full_local_universe_enumerates_ordered_eligible_only() -> None:
    _company("ZZ")
    _company("AA")
    _company("BBW")  # sufijo estructural en 3 letras: VÁLIDO (solo regla de 5)
    _company("OPENW")  # 5ª posición W: fuera
    _company("DUAL-PC")  # guion: fuera
    _company("PREF.P")  # punto: fuera
    _company("OTCX", exchange="OTC")  # bolsa no elegible: fuera
    _company("NOCK", cik="")  # sin CIK: fuera
    assert full_local_universe() == ["AA", "BBW", "ZZ"]


def _patch_ingest_ok(monkeypatch) -> None:
    """Todos los pasos de ingesta exitosos sin red.

    El seam es el namespace del comando (imports module-top desde F42):
    parchear los módulos fuente no afectaría a las referencias ya ligadas.
    """
    from apps.market.management.commands import sweep_sec as cmd

    monkeypatch.setattr(cmd, "ingest_company", lambda symbol: None)
    monkeypatch.setattr(cmd, "ingest_statements", lambda symbol, kind, period: None)
    monkeypatch.setattr(cmd, "ingest_prices", lambda symbol: None)


def _seed_joya(ticker: str) -> Company:
    """Fundamentales que pasan el firewall completo (FCF 20%, D/E 0.25, growth 100%)."""
    from apps.fundamentals.models import Statement
    from apps.market.models import DailyPrice

    company = Company.objects.filter(ticker=ticker).first() or _company(ticker)
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={
            "total_revenue": 200_000_000.0,
            "total_gross_profit": 100_000_000.0,
            "weighted_ave_diluted_shares_os": 10_000_000.0,
        },
    )
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end="2024-12-31",
        fiscal_period="FY",
        data={"total_revenue": 100_000_000.0},
    )
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={"total_liabilities": 50_000_000.0, "total_equity": 200_000_000.0},
    )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={
            "net_cash_from_operating_activities": 120_000_000.0,
            "purchase_of_plant_property_and_equipment": 20_000_000.0,
        },
    )
    DailyPrice.objects.create(company=company, trade_date="2026-08-20", close=50.0)
    return company


def _run(**options) -> str:
    out = StringIO()
    call_command("sweep_sec", stdout=out, **options)
    return out.getvalue()


@pytest.mark.django_db
def test_sweep_survivor_written_to_jsonl(tmp_path, monkeypatch) -> None:
    _patch_ingest_ok(monkeypatch)
    _seed_joya("JOYA")
    _company("MORRALLA")  # procesado OK pero sin fundamentales: no sobrevive
    output = tmp_path / "surv.jsonl"

    text = _run(output=str(output))

    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert [r["symbol"] for r in rows] == ["JOYA"]
    assert rows[0]["fcfYieldTTM"] == pytest.approx(0.20)
    assert "supervivientes=1" in text
    assert "Procesados=2 fallidos=0" in text
    assert "Siguiente offset:" in text
    assert "(campaña completa)" in text


@pytest.mark.django_db
def test_sweep_skips_blocked_without_ingesting(tmp_path, monkeypatch) -> None:
    _patch_ingest_ok(monkeypatch)
    company = _company("BLOQ")
    IngestionBlock.objects.create(ticker="BLOQ", reason="SEC_VACIO", detail="trust sin estados")

    called: list[str] = []

    from apps.market.management.commands import sweep_sec as cmd

    def spy(symbol):
        called.append(symbol)
        return None

    monkeypatch.setattr(cmd, "ingest_company", spy)

    text = _run()

    assert called == []  # short-circuit: ni una llamada de red al bloqueado
    assert "bloqueados_skip=1" in text
    assert company.ticker in IngestionBlock.objects.values_list("ticker", flat=True)


@pytest.mark.django_db
def test_sweep_fresh_days_skips_recent_ok_runs(monkeypatch) -> None:
    _patch_ingest_ok(monkeypatch)
    _company("FRESCO")
    from apps.core.models import IngestionRun

    IngestionRun.objects.create(ticker="FRESCO", ok_steps=5, total_steps=5)

    text = _run(fresh_days=7)
    assert "frescos_skip=1" in text

    # Con fresh_days=0 se re-barre: vuelve a procesar.
    text2 = _run(fresh_days=0)
    assert "Procesados=1" in text2


@pytest.mark.django_db
def test_sweep_offset_chunk_slice(monkeypatch) -> None:
    _patch_ingest_ok(monkeypatch)
    for t in ("AAA", "BBB", "CCC", "DDD"):
        _company(t)

    text = _run(offset=1, chunk=2)

    assert "lote=[1:3)" in text
    assert "Procesados=2" in text
    assert "--offset 3" in text
    assert "(campaña completa)" not in text.split("Siguiente offset")[1]


@pytest.mark.django_db
def test_sweep_survivors_file_for_hunt_pipe(tmp_path, monkeypatch) -> None:
    _patch_ingest_ok(monkeypatch)
    _seed_joya("JOYA")
    survivors_file = tmp_path / "joyas.txt"

    _run(survivors_file=str(survivors_file))

    assert survivors_file.read_text() == "JOYA\n"


@pytest.mark.django_db
def test_sweep_offset_beyond_universe_returns_clean(monkeypatch) -> None:
    _patch_ingest_ok(monkeypatch)
    _company("AAA")
    text = _run(offset=50)
    assert "lote=[50:" in text
    assert "Procesados" not in text  # retorno temprano: sin resumen ni trabajo


@pytest.mark.django_db
def test_sweep_failed_ingestion_counted_not_survivor(tmp_path, monkeypatch) -> None:
    """Ingesta rota → contador de fallos, cero superviviente, la barrida sigue."""
    from apps.market.management.commands import sweep_sec as cmd

    def boom(symbol):
        raise RuntimeError("yahoo caído")

    _patch_ingest_ok(monkeypatch)
    monkeypatch.setattr(cmd, "ingest_prices", boom)
    _seed_joya("ROTA")

    text = _run(output=str(tmp_path / "s.jsonl"))

    assert "fallidos=1" in text
    assert "supervivientes=0" in text


@pytest.mark.django_db
def test_sweep_default_output_timestamped(tmp_path, monkeypatch) -> None:
    """F1/F2: sin --output, cada corrida escribe su JSONL timestamped (crash-safe)."""
    from apps.market.management.commands import sweep_sec as cmd

    _patch_ingest_ok(monkeypatch)
    _seed_joya("JOYA")
    sweeps_dir = tmp_path / "sweeps"
    monkeypatch.setattr(cmd, "SWEEPS_DIR", sweeps_dir)

    out1 = StringIO()
    call_command("sweep_sec", stdout=out1)
    files = list(sweeps_dir.glob("sweep_*.jsonl"))
    assert len(files) == 1
    assert "JOYA" in files[0].read_text()
    assert "Supervivientes →" in out1.getvalue()

    # Segunda corrida: archivo nuevo, sin append sobre el anterior.
    call_command("sweep_sec", stdout=StringIO())
    assert len(list(sweeps_dir.glob("sweep_*.jsonl"))) == 2
