"""Tests del Portfolio Monitor (F30.A): alertas Telegram y comando monitor."""

from __future__ import annotations

from io import StringIO

import httpx
import pytest
import respx
from django.core.management import call_command
from django.test import override_settings

from apps.core.services import alerts
from apps.filings.models import Company
from apps.nlp.models import CompanySentiment, Polarity
from apps.supply_chain.services.tribunal import TribunalResult


@override_settings(
    TELEGRAM_BOT_TOKEN="test-token",
    TELEGRAM_CHAT_ID="12345",
)
@respx.mock
def test_send_telegram_alert_delivers() -> None:
    route = respx.post("https://api.telegram.org/bottest-token/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    assert alerts.send_telegram_alert("ALERTA: SELL") is True
    assert route.called
    payload = route.calls[0].request.content.decode()
    assert "chat_id" in payload
    assert "12345" in payload


@override_settings(TELEGRAM_BOT_TOKEN="", TELEGRAM_CHAT_ID="")
def test_send_telegram_alert_silent_without_token() -> None:
    assert alerts.send_telegram_alert("nada") is False


@override_settings(
    TELEGRAM_BOT_TOKEN="test-token",
    TELEGRAM_CHAT_ID="12345",
)
@respx.mock
def test_send_telegram_alert_rejected_by_api() -> None:
    respx.post("https://api.telegram.org/bottest-token/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": False, "description": "chat not found"})
    )
    assert alerts.send_telegram_alert("nada") is False


def _fake_tribunal(verdict: str) -> TribunalResult:
    return TribunalResult(
        ticker="AAPL",
        quant="q",
        supply="s",
        geopolitical="g",
        devil="d",
        verdict=verdict,
        rationale="rationale de prueba",
    )


@pytest.mark.django_db
@override_settings(
    TELEGRAM_BOT_TOKEN="test-token",
    TELEGRAM_CHAT_ID="12345",
)
@respx.mock
def test_monitor_alerts_on_sell(monkeypatch) -> None:
    Company.objects.create(ticker="AAPL", name="Apple Inc.")
    monkeypatch.setattr("apps.core.management.commands.monitor._load_watchlist", lambda: ["AAPL"])
    monkeypatch.setattr("apps.core.services.pipeline.ensure_data", lambda t: [])
    monkeypatch.setattr(
        "apps.core.management.commands.monitor.run_tribunal",
        lambda t, model=None: _fake_tribunal("TOXIC"),
    )
    route = respx.post("https://api.telegram.org/bottest-token/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    out = StringIO()
    call_command("monitor", stdout=out)
    text = out.getvalue()
    assert route.called
    assert "Alertas entregadas: 1" in text
    assert "veredicto TOXIC" in text
    from apps.supply_chain.models import TribunalVerdict

    assert TribunalVerdict.objects.get(source="monitor", company__ticker="AAPL").verdict == "TOXIC"


@pytest.mark.django_db
@override_settings(
    TELEGRAM_BOT_TOKEN="test-token",
    TELEGRAM_CHAT_ID="12345",
)
@respx.mock
def test_monitor_alerts_on_verdict_change(monkeypatch) -> None:
    """Fase 36 paso 5: cambio de veredicto vs historial dispara alerta sin ser SELL."""
    from apps.supply_chain.models import TribunalVerdict

    company = Company.objects.create(ticker="AAPL", name="Apple Inc.")
    TribunalVerdict.objects.create(
        company=company, source="hunt", verdict="SELL", rationale="antes"
    )
    monkeypatch.setattr("apps.core.management.commands.monitor._load_watchlist", lambda: ["AAPL"])
    monkeypatch.setattr("apps.core.services.pipeline.ensure_data", lambda t: [])
    monkeypatch.setattr(
        "apps.core.management.commands.monitor.run_tribunal",
        lambda t, model=None: _fake_tribunal("SPECULATIVE_BUY"),
    )
    route = respx.post("https://api.telegram.org/bottest-token/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    out = StringIO()
    call_command("monitor", stdout=out)
    text = out.getvalue()
    payload = route.calls[0].request.content.decode()
    assert "cambio de veredicto: SELL → SPECULATIVE_BUY" in text
    assert "cambio de veredicto" in payload


@pytest.mark.django_db
@override_settings(
    TELEGRAM_BOT_TOKEN="test-token",
    TELEGRAM_CHAT_ID="12345",
)
@respx.mock
def test_monitor_alerts_on_extreme_sentiment_divergence(monkeypatch) -> None:
    company = Company.objects.create(ticker="O", name="Realty Income")
    CompanySentiment.objects.create(
        company=company, sentiment_score=-0.6, polarity=Polarity.BEARISH, headline_count=8
    )
    monkeypatch.setattr("apps.core.management.commands.monitor._load_watchlist", lambda: ["O"])
    monkeypatch.setattr("apps.core.services.pipeline.ensure_data", lambda t: [])
    monkeypatch.setattr(
        "apps.core.management.commands.monitor.run_tribunal",
        lambda t, model=None: _fake_tribunal("BUY"),
    )
    route = respx.post("https://api.telegram.org/bottest-token/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    out = StringIO()
    call_command("monitor", stdout=out)
    text = out.getvalue()
    assert route.called
    assert "divergencia de sentimiento extremo" in text
    assert "Alertas entregadas: 1" in text


@pytest.mark.django_db
@override_settings(
    TELEGRAM_BOT_TOKEN="test-token",
    TELEGRAM_CHAT_ID="12345",
)
@respx.mock
def test_monitor_silent_on_buy_without_extreme_sentiment(monkeypatch) -> None:
    company = Company.objects.create(ticker="MSFT", name="Microsoft")
    CompanySentiment.objects.create(
        company=company, sentiment_score=0.1, polarity=Polarity.NEUTRAL, headline_count=5
    )
    monkeypatch.setattr("apps.core.management.commands.monitor._load_watchlist", lambda: ["MSFT"])
    monkeypatch.setattr("apps.core.services.pipeline.ensure_data", lambda t: [])
    monkeypatch.setattr(
        "apps.core.management.commands.monitor.run_tribunal",
        lambda t, model=None: _fake_tribunal("BUY"),
    )
    route = respx.post("https://api.telegram.org/bottest-token/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    out = StringIO()
    call_command("monitor", stdout=out)
    assert not route.called
    assert "Alertas entregadas: 0" in out.getvalue()
