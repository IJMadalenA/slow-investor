"""Tests del outcome tracking (Fase 40: veredictos vs mercado)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.utils import timezone as dj_timezone

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.supply_chain.services.outcomes import (
    add_months,
    benchmark_return,
    build_scorecard,
    ensure_outcomes,
    is_hit,
    miss_alert_text,
    run_daily_scoring,
)
from apps.supply_chain.services.tribunal import BUY_LEVELS, SELL_LEVELS


@pytest.fixture(autouse=True)
def _no_telegram(monkeypatch):
    """score_verdicts notifica por Telegram al terminar — jamás sale de tests.
    El test que verifica el comportamiento de alertas re-parchea encima."""
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", lambda text: True)


def _company(ticker: str = "MSFT") -> Company:
    return Company.objects.create(ticker=ticker)


def _verdict(company: Company, verdict: str = "BUY", days_ago: int = 300) -> TribunalVerdict:
    row = TribunalVerdict.objects.create(
        company=company,
        source="hunt",
        verdict=verdict,
        rationale="sentencia",
        model="deepseek/deepseek-v4-flash",
    )
    # created_at es auto_now_add: backdate vía queryset update.
    TribunalVerdict.objects.filter(pk=row.pk).update(
        created_at=dj_timezone.now() - timedelta(days=days_ago)
    )
    row.refresh_from_db()
    return row


@pytest.mark.django_db
def test_add_months_clamps_end_of_month() -> None:
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2026, 11, 30), 3) == date(2027, 2, 28)
    assert add_months(date(2026, 8, 24), 6) == date(2027, 2, 24)


@pytest.mark.django_db
def test_is_hit_asymmetric() -> None:
    assert is_hit("BUY", 5.0)
    assert not is_hit("BUY", -1.0)
    assert is_hit("SELL", -3.0)
    assert not is_hit("SELL", 2.0)
    for level in BUY_LEVELS:
        assert is_hit(level, 0.1)
    for level in SELL_LEVELS:
        assert is_hit(level, -0.1)
    assert not is_hit("UNPARSEABLE", 100.0)


@pytest.mark.django_db
def test_pending_horizon_not_matured_early() -> None:
    company = _company("SLOW")
    verdict = _verdict(company, days_ago=150)
    vdate = dj_timezone.now().date() - timedelta(days=150)
    DailyPrice.objects.create(company=company, trade_date=vdate, close=100.0)
    DailyPrice.objects.create(company=company, trade_date=dj_timezone.now().date(), close=110.0)

    ensure_outcomes(6)

    outcome = VerdictOutcome.objects.get(verdict=verdict)
    assert outcome.status == VerdictOutcome.Status.PENDING
    assert outcome.alpha_pct is None


@pytest.mark.django_db
def test_benchmark_return_median_of_universe() -> None:
    a = _company("AAA")
    b = _company("BBB")
    c = _company("CCC")
    start = date(2026, 1, 5)
    end = date(2026, 7, 5)
    for comp, base, final in ((a, 100.0, 110.0), (b, 200.0, 180.0), (c, 50.0, 55.0)):
        DailyPrice.objects.create(company=comp, trade_date=start, close=base)
        DailyPrice.objects.create(company=comp, trade_date=end, close=final)
    market = benchmark_return(start, end)
    assert market is not None
    # retornos +10%, -10%, +10% → mediana +10%
    assert pytest.approx(market, abs=1e-9) == 0.10


@pytest.mark.django_db
def test_benchmark_return_none_without_enough_data() -> None:
    a = _company("LONELY")
    start = date(2026, 1, 5)
    DailyPrice.objects.create(company=a, trade_date=start, close=100.0)
    DailyPrice.objects.create(company=a, trade_date=start + timedelta(days=180), close=120.0)
    assert benchmark_return(start, start + timedelta(days=180)) is None


@pytest.mark.django_db
def test_ensure_outcomes_measures_matured_buy_hit() -> None:
    """BUY con alpha positivo tras 6 meses → MATURED hit."""
    company = _company("WINNER")
    vdate = date(2026, 2, 24)
    verdict = _verdict(company, "BUY", days_ago=(date.today() - vdate).days)
    # Precio local: sube del doble que el "mercado" (otro ticker plano).
    flat = _company("MKTFLAT")
    for month in range(0, 13, 2):
        d = add_months(vdate, month)
        DailyPrice.objects.create(company=company, trade_date=d, close=100.0 * (1 + 0.02 * month))
        DailyPrice.objects.create(company=flat, trade_date=d, close=100.0)
    stats = ensure_outcomes(horizon_months=6)
    outcome = VerdictOutcome.objects.get(verdict=verdict)
    assert outcome.status == VerdictOutcome.Status.MATURED
    assert outcome.base_price == pytest.approx(100.0)
    assert outcome.final_price == pytest.approx(112.0)
    assert outcome.ticker_return_pct == pytest.approx(12.0)
    # mediana par promedia: mercado = (12% + 0%) / 2; alpha = retorno - mercado.
    assert outcome.market_return_pct is not None
    assert outcome.alpha_pct == pytest.approx(outcome.ticker_return_pct - outcome.market_return_pct)
    assert is_hit("BUY", float(outcome.alpha_pct))
    assert stats["measured"] == 1
    card = build_scorecard()
    assert card["n"] == 1
    assert card["by_verdict_level"]["BUY"]["hits"] == 1
    assert card["hit_rate_pct"] == 100.0


@pytest.mark.django_db
def test_ensure_outcomes_idempotent() -> None:
    company = _company("IDEM")
    _verdict(company, "TOXIC", days_ago=400)
    first = ensure_outcomes(horizon_months=6)
    second = ensure_outcomes(horizon_months=6)
    assert first["created"] == 1
    assert first["unmeasurable"] == 1  # sin precios y vencido: inmedible a la primera
    assert second["created"] == 0
    assert second["measured"] == 0
    assert second["events"] == []  # ya medido en la primera pasada: sin eventos nuevos


@pytest.mark.django_db
def test_unparseable_verdict_gets_no_outcome() -> None:
    company = _company("GARBAGE")
    _verdict(company, "UNPARSEABLE", days_ago=400)
    stats = ensure_outcomes(horizon_months=6)
    assert stats["created"] == 0
    assert VerdictOutcome.objects.count() == 0


@pytest.mark.django_db
def test_recent_verdict_stays_pending() -> None:
    company = _company("FRESH")
    _verdict(company, "STRONG_BUY", days_ago=30)
    stats = ensure_outcomes(horizon_months=6)
    outcome = VerdictOutcome.objects.get()
    assert outcome.status == VerdictOutcome.Status.PENDING
    assert stats["pending"] == 1


@pytest.mark.django_db
def test_benchmark_return_ignores_peer_without_final_price() -> None:
    """Peer con precio inicial pero sin precio final: se ignora, no rompe la mediana."""
    full_a = _company("FULLA")
    full_b = _company("FULLB")
    half = _company("HALF")
    start = date(2026, 1, 5)
    end = date(2026, 7, 5)
    for comp in (full_a, full_b):
        DailyPrice.objects.create(company=comp, trade_date=start, close=100.0)
        DailyPrice.objects.create(company=comp, trade_date=end, close=110.0)
    DailyPrice.objects.create(company=half, trade_date=start, close=999.0)  # sin final
    market = benchmark_return(start, end)
    assert market is not None
    assert pytest.approx(market, abs=1e-9) == 0.10  # solo FULLA/FULLB cuentan


@pytest.mark.django_db
def test_verdict_with_base_but_not_yet_due_stays_pending() -> None:
    """Precio base presente, horizonte aún lejos: PENDING (no UNMEASURABLE)."""
    company = _company("YOUNG")
    _verdict(company, "BUY", days_ago=100)
    vdate = date.today() - timedelta(days=100)
    DailyPrice.objects.create(company=company, trade_date=vdate, close=90.0)
    stats = ensure_outcomes(horizon_months=6)
    outcome = VerdictOutcome.objects.get()
    assert outcome.status == VerdictOutcome.Status.PENDING
    # El precio base solo se persiste al madurar: PENDING no escribe métricas.
    assert outcome.base_price is None
    assert stats["pending"] == 1


@pytest.mark.django_db
def test_delisted_ticker_becomes_unmeasurable() -> None:
    """Precio base sí, pero sin precios cerca del horizonte → UNMEASURABLE."""
    company = _company("DEADCO")
    _verdict(company, "WEAK_SELL", days_ago=400)
    vdate = date.today() - timedelta(days=400)
    DailyPrice.objects.create(company=company, trade_date=vdate, close=80.0)
    DailyPrice.objects.create(company=company, trade_date=vdate + timedelta(days=40), close=78.0)
    stats = ensure_outcomes(horizon_months=6)
    outcome = VerdictOutcome.objects.get()
    assert outcome.status == VerdictOutcome.Status.UNMEASURABLE
    assert stats["unmeasurable"] == 1


@pytest.mark.django_db
def test_score_verdicts_command_reports_counts_and_scorecard() -> None:
    """CLI score_verdicts (Fase 40): crea, mide y muestra el scorecard rápido."""
    from io import StringIO

    from django.core.management import call_command

    company = _company("CMDOK")
    _verdict(company, "BUY", days_ago=200)
    start = date.today() - timedelta(days=200)
    end = date.today() - timedelta(days=17)
    DailyPrice.objects.create(company=company, trade_date=start, close=100.0)
    DailyPrice.objects.create(company=company, trade_date=end, close=130.0)
    flat = _company("CMDFLAT")
    DailyPrice.objects.create(company=flat, trade_date=start, close=100.0)
    DailyPrice.objects.create(company=flat, trade_date=end, close=100.0)

    out = StringIO()
    call_command("score_verdicts", stdout=out)
    text = out.getvalue()
    assert "creados=1" in text
    assert "medidos=1" in text
    assert "Scorecard rápido" in text
    # Idempotente: segunda pasada no crea ni mide nada nuevo.
    out2 = StringIO()
    call_command("score_verdicts", stdout=out2)
    assert "creados=0 medidos=0" in out2.getvalue()


@pytest.mark.django_db
def test_ensure_outcomes_reports_miss_event() -> None:
    """F43: BUY vencido con alpha negativo → evento con hit=False para alerta."""
    company = _company("MISSR")
    _verdict(company, "BUY", days_ago=200)
    start = date.today() - timedelta(days=200)
    end = date.today() - timedelta(days=17)
    DailyPrice.objects.create(company=company, trade_date=start, close=100.0)
    DailyPrice.objects.create(company=company, trade_date=end, close=85.0)
    flat = _company("MKT2")
    DailyPrice.objects.create(company=flat, trade_date=start, close=100.0)
    DailyPrice.objects.create(company=flat, trade_date=end, close=100.0)

    stats = ensure_outcomes(horizon_months=6)
    assert len(stats["events"]) == 1
    event = stats["events"][0]
    assert event["ticker"] == "MISSR"
    assert event["verdict"] == "BUY"
    assert event["hit"] is False
    assert event["alpha_pct"] < 0

    text = miss_alert_text(stats["events"])
    assert "1 miss" in text
    assert "❌ MISSR BUY" in text


@pytest.mark.django_db
def test_miss_alert_text_caps_lines_and_counts_header() -> None:
    events = [
        {
            "ticker": f"T{i}",
            "verdict": "BUY",
            "source": "hunt",
            "alpha_pct": -float(i),
            "hit": False,
        }
        for i in range(12)
    ] + [{"ticker": "WIN", "verdict": "SELL", "source": "monitor", "alpha_pct": -5.0, "hit": True}]
    text = miss_alert_text(events)
    assert "Vencidos hoy: 13 (1 hits · 12 misses)" in text
    assert "...y" in text  # cap de detalle a 10 líneas


@pytest.mark.django_db
def test_run_daily_scoring_sends_only_when_events(monkeypatch) -> None:
    company = _company("SCOR")
    _verdict(company, "SELL", days_ago=200)
    start = date.today() - timedelta(days=200)
    end = date.today() - timedelta(days=17)
    # SELL acertado: alpha negativo → hit, sin ❌ en el mensaje.
    DailyPrice.objects.create(company=company, trade_date=start, close=100.0)
    DailyPrice.objects.create(company=company, trade_date=end, close=80.0)
    flat = _company("MKT3")
    DailyPrice.objects.create(company=flat, trade_date=start, close=100.0)
    DailyPrice.objects.create(company=flat, trade_date=end, close=100.0)

    sent: list[str] = []

    from apps.core.services import alerts

    monkeypatch.setattr(alerts, "send_telegram_alert", lambda text: sent.append(text) or True)

    result = run_daily_scoring(horizon_months=6)
    assert result["alerted"] is True
    assert len(sent) == 1
    assert "❌" not in sent[0]  # SELL con alpha negativo es HIT
    assert "Vencidos hoy: 1 (1 hits · 0 misses)" in sent[0]

    # Segunda corrida: nada nuevo → ni mensaje ni envío.
    result2 = run_daily_scoring(horizon_months=6)
    assert result2["message"] == ""
    assert result2["alerted"] is False
    assert len(sent) == 1
