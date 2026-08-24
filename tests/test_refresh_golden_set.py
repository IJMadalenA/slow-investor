"""Tests del golden set dinámico (Fase 40: casos validados por el mercado)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone as dj_timezone

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict
from apps.supply_chain.services.outcomes import ensure_outcomes


def _seed_hit(ticker: str, verdict: str = "BUY", alpha_target: float = 0.30) -> None:
    """Veredicto hace ~200 días con alpha ≈ +30% (mercado plano de referencia)."""
    company = Company.objects.create(ticker=ticker)
    verdict_row = TribunalVerdict.objects.create(
        company=company,
        source="hunt",
        verdict=verdict,
        rationale="sentencia",
        model="deepseek/deepseek-v4-flash",
    )
    TribunalVerdict.objects.filter(pk=verdict_row.pk).update(
        created_at=dj_timezone.now() - timedelta(days=200)
    )
    start = date.today() - timedelta(days=200)
    end = date.today() - timedelta(days=17)
    DailyPrice.objects.create(company=company, trade_date=start, close=100.0)
    DailyPrice.objects.create(company=company, trade_date=end, close=100.0 * (1 + alpha_target))
    flat = Company.objects.create(ticker=f"{ticker}F"[:16])
    DailyPrice.objects.create(company=flat, trade_date=start, close=100.0)
    DailyPrice.objects.create(company=flat, trade_date=end, close=100.0)


@pytest.mark.django_db
def test_refresh_golden_set_preview_and_write(tmp_path) -> None:
    _seed_hit("WINR")
    ensure_outcomes(horizon_months=6)

    active = tmp_path / "golden_set.json"
    fixture = {
        "name": "test",
        "version": 2,
        "tickers": [{"ticker": "MSFT", "expected": ["STRONG_BUY", "BUY"], "category": "bunker"}],
    }
    active.write_text(json.dumps(fixture))

    # Preview: no toca el archivo.
    out = StringIO()
    call_command("refresh_golden_set", path=str(active), stdout=out)
    data = json.loads(active.read_text())
    assert len(data["tickers"]) == 1

    # Write: añade el candidato validado.
    call_command("refresh_golden_set", path=str(active), write=True, stdout=out)
    data = json.loads(active.read_text())
    assert [t["ticker"] for t in data["tickers"]] == ["MSFT", "WINR"]
    added = data["tickers"][1]
    assert added["expected"] == ["BUY"]
    assert added["category"] == "outcome_validated"


@pytest.mark.django_db
def test_refresh_golden_set_without_candidates(tmp_path) -> None:
    """Ningún outcome supera el umbral: mensaje y cero escritura."""
    active = tmp_path / "golden_set.json"
    active.write_text(json.dumps({"name": "t", "version": 2, "tickers": []}))
    out = StringIO()
    call_command("refresh_golden_set", path=str(active), min_alpha=99, stdout=out)
    assert "Sin candidatos" in out.getvalue()
    assert json.loads(active.read_text())["tickers"] == []


@pytest.mark.django_db
def test_refresh_golden_set_threshold_and_dedup(tmp_path) -> None:
    _seed_hit("SMALL", alpha_target=0.02)  # bajo el umbral default del 15%
    _seed_hit("DUP", alpha_target=0.40)
    ensure_outcomes(horizon_months=6)

    active = tmp_path / "golden_set.json"
    active.write_text(json.dumps({"name": "t", "version": 2, "tickers": []}))

    out = StringIO()
    call_command("refresh_golden_set", path=str(active), min_alpha=15, top=5, stdout=out)
    assert "DUP" in out.getvalue()  # preview lista el candidato
    data = json.loads(active.read_text())
    assert data["tickers"] == []  # preview no escribe

    call_command(
        "refresh_golden_set", path=str(active), min_alpha=15, top=5, write=True, stdout=out
    )
    data = json.loads(active.read_text())
    tickers = [t["ticker"] for t in data["tickers"]]
    assert tickers == ["DUP"]  # SMALL filtrado por umbral; DUP una sola vez
