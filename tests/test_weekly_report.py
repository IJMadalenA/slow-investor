"""Tests del informe semanal (Fase 47: digest pasivo → Telegram)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone as dj_timezone

from apps.core.services.weekly_report import (
    build_weekly_report,
    format_weekly_text,
)
from apps.filings.models import Company
from apps.market.models import DailyPrice, SweepSurvivor
from apps.portfolio.models import Position
from apps.supply_chain.models import TribunalVerdict


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="KO", cik="0000021344", exchange="NYSE")


@pytest.fixture(autouse=True)
def telegram_capture(monkeypatch) -> list[str]:
    sent: list[str] = []
    import apps.core.services.alerts as alerts_mod

    monkeypatch.setattr(alerts_mod, "send_telegram_alert", lambda text: sent.append(text) or True)
    return sent


def _verdict(company: Company, verdict: str, *, days_ago: int) -> None:
    row = TribunalVerdict.objects.create(
        company=company,
        source="hunt",
        verdict=verdict,
        rationale="r",
        model="deepseek/deepseek-v4-flash",
    )
    TribunalVerdict.objects.filter(pk=row.pk).update(
        created_at=dj_timezone.now() - timedelta(days=days_ago)
    )


@pytest.mark.django_db
def test_weekly_report_detects_drift_and_joyas(company: Company) -> None:
    # Drift: BUY hace 10 días → SELL hace 2 días.
    _verdict(company, "BUY", days_ago=10)
    _verdict(company, "SELL", days_ago=2)
    # Joya de la semana.
    SweepSurvivor.objects.create(
        company=company,
        swept_at=dj_timezone.now().date(),
        fcf_yield=0.156,
        debt_to_equity=0.46,
        revenue_growth=0.215,
        gross_margin=0.772,
    )

    payload = build_weekly_report()
    assert payload["verdicts"]["total"] == 1  # solo el de dentro de la ventana
    assert payload["verdicts"]["by_level"] == {"SELL": 1}
    assert payload["verdicts"]["drift"] == [{"ticker": company.ticker, "old": "BUY", "new": "SELL"}]
    assert payload["joyas"][0]["ticker"] == company.ticker
    assert payload["joyas"][0]["fcf_yield_pct"] == pytest.approx(15.6)

    text = format_weekly_text(payload)
    assert "INFORME SEMANAL" in text
    assert f"🔀 {company.ticker}: BUY → SELL" in text
    assert "💎 Joyas de la semana:" in text


@pytest.mark.django_db
def test_weekly_report_empty_week_is_quiet_but_complete(db) -> None:
    payload = build_weekly_report()
    assert payload["verdicts"] == {"total": 0, "by_level": {}, "drift": []}
    assert payload["joyas"] == []
    text = format_weekly_text(payload)
    assert "Tribunal: 0 veredictos [—]" in text
    assert "💎" not in text
    assert "💼" not in text


@pytest.mark.django_db
def test_weekly_report_includes_stress_section(company: Company, monkeypatch) -> None:
    """F50: bloque compacto de cartera con breach de cap y cheap en cartera."""
    import apps.portfolio.services.stress as stress_mod

    monkeypatch.setattr(
        stress_mod,
        "fair_value",
        lambda ticker: {"fair_price": 80.0, "upside_pct": 31.0, "warnings": []},
    )
    _verdict(company, "BUY", days_ago=1)
    DailyPrice.objects.create(company=company, trade_date=dj_timezone.now().date(), close=50.0)
    Position.objects.create(
        company=company,
        average_buy_price=40,
        shares=1000,
        entry_date=dj_timezone.now().date(),
    )

    payload = build_weekly_report()
    assert payload["stress"]["totals"]["tickers"] == 1
    assert payload["stress"]["breaches"][0]["ticker"] == company.ticker

    text = format_weekly_text(payload)
    assert "💼 CARTERA: 1 tickers · $50,000.00 · P/L latente +25.0%" in text
    assert f"⚠️ {company.ticker} sobre cap (100.0% > 3.0%)" in text
    assert f"💎 Cheap en cartera: {company.ticker} (+31.0% vs ancla)" in text


@pytest.mark.django_db
def test_weekly_report_flags_distress_holdings(company: Company, monkeypatch) -> None:
    """F50: línea 🚨 cuando una posición activa cae en zona Altman distress."""
    from types import SimpleNamespace

    import apps.portfolio.services.stress as stress_mod

    snapshot = SimpleNamespace(current={}, market_cap=400_000_000_000)
    monkeypatch.setattr(stress_mod, "scoring_snapshot", lambda c: snapshot)
    monkeypatch.setattr(stress_mod, "calculate_altman_z_score", lambda current, mcap: 1.0)
    monkeypatch.setattr(stress_mod, "altman_zone", lambda z: "distress")
    monkeypatch.setattr(
        stress_mod,
        "fair_value",
        lambda ticker: {"fair_price": None, "upside_pct": None, "warnings": []},
    )
    DailyPrice.objects.create(company=company, trade_date=dj_timezone.now().date(), close=50.0)
    Position.objects.create(
        company=company,
        average_buy_price=40,
        shares=1000,
        entry_date=dj_timezone.now().date(),
    )

    payload = build_weekly_report()
    assert payload["stress"]["distress_zones"] == [company.ticker]

    text = format_weekly_text(payload)
    assert f"🚨 Altman distress: {company.ticker}" in text


@pytest.mark.django_db
def test_weekly_report_flags_non_buy_holdings(company: Company) -> None:
    """F50: línea 🚫 cuando una posición activa queda bajo veredicto no-BUY."""
    DailyPrice.objects.create(company=company, trade_date=dj_timezone.now().date(), close=50.0)
    Position.objects.create(
        company=company,
        average_buy_price=40,
        shares=1000,
        entry_date=dj_timezone.now().date(),
    )
    _verdict(company, "SELL", days_ago=1)

    payload = build_weekly_report()
    assert payload["stress"]["non_buy_holdings"] == [{"ticker": company.ticker, "verdict": "SELL"}]

    text = format_weekly_text(payload)
    assert f"🚫 {company.ticker} en cartera con veredicto SELL" in text


@pytest.mark.django_db
def test_run_weekly_report_sends_via_telegram(company: Company, telegram_capture) -> None:
    from apps.core.services.weekly_report import run_weekly_report

    SweepSurvivor.objects.create(company=company, swept_at=dj_timezone.now().date(), fcf_yield=0.11)
    result = run_weekly_report()
    assert result["alerted"] is True
    assert len(telegram_capture) == 1
    assert "INFORME SEMANAL" in telegram_capture[0]


@pytest.mark.django_db
def test_weekly_endpoint(company: Company, telegram_capture) -> None:
    client = Client()
    response = client.post("/api/v1/reports/weekly")
    assert response.status_code == 200
    body = response.json()
    assert body["alerted"] is True
    assert "funnel" in body["payload"]
    assert len(telegram_capture) == 1


@pytest.mark.django_db
def test_sweep_writes_sweep_survivor(tmp_path, monkeypatch) -> None:
    """F47: sweep_sec persiste la joya en DB además del JSONL."""
    from tests.test_sweep import _patch_ingest_ok, _run, _seed_joya

    _patch_ingest_ok(monkeypatch)
    _seed_joya("JOYA")
    output = tmp_path / "surv.jsonl"

    _run(output=str(output))

    survivor = SweepSurvivor.objects.get(company__ticker="JOYA")
    assert survivor.fcf_yield == pytest.approx(0.20)
    # Re-barrida el mismo día: actualiza, no duplica (unique company+swept_at).
    _run(output=str(output))
    assert SweepSurvivor.objects.count() == 1


@pytest.mark.django_db
def test_weekly_report_full_sections_miss_scorecard_and_skip(company) -> None:
    """F47: miss semanal con líneas ❌, precisión acumulada, drift vacío,
    segundo veredicto de la misma empresa saltado y joya sin FCF formateada."""
    from apps.supply_chain.models import VerdictOutcome

    _verdict(company, "BUY", days_ago=200)  # fuera de ventana: sin drift
    _verdict(company, "SELL", days_ago=3)  # dentro de ventana, misma empresa: skip
    row = TribunalVerdict.objects.order_by("-created_at").first()
    # SELL con alpha POSITIVO = miss (el stock subió pese a la condena).
    outcome = VerdictOutcome.objects.create(verdict=row, alpha_pct=4.0)
    VerdictOutcome.objects.filter(pk=outcome.pk).update(status="MATURED")

    SweepSurvivor.objects.create(company=company, swept_at=dj_timezone.now().date(), fcf_yield=None)

    payload = build_weekly_report()
    assert payload["verdicts"]["total"] == 1  # solo el SELL reciente
    assert payload["verdicts"]["drift"] == [{"ticker": company.ticker, "old": "BUY", "new": "SELL"}]
    o = payload["outcomes"]
    assert o["matured_this_week"] == 1
    assert o["misses"] == 1
    assert o["miss_lines"] == [f"❌ {company.ticker} SELL +4.0%"]
    assert o["global_hit_rate_pct"] == 0.0
    assert o["global_n"] == 1

    text = format_weekly_text(payload)
    assert "Precisión acumulada: 0.0% sobre 1 medidos" in text
    assert "❌" in text
    assert "[hunt] hit 0.0% · n=1" in text
    assert "💎 Joyas de la semana:" in text
