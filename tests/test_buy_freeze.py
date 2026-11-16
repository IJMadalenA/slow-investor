"""El flag de congelación bloquea compras nuevas, no la gestión de salidas."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.test import override_settings

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.tactics.services.blueprint import generate_blueprint


def _outcome(ticker: str = "FREEZE") -> VerdictOutcome:
    company = Company.objects.create(ticker=ticker)
    DailyPrice.objects.create(company=company, trade_date="2026-11-10", close=50.0)
    verdict = TribunalVerdict.objects.create(
        company=company,
        source="evaluate",
        verdict="BUY",
        rationale="r",
        model="m",
    )
    return VerdictOutcome.objects.create(verdict=verdict)


@pytest.mark.django_db
@override_settings(TACTICAL_BUY_PAUSED=True)
def test_generate_blueprint_blocked_when_paused() -> None:
    with patch(
        "apps.tactics.services.blueprint.latest_price",
        side_effect=AssertionError("el guard debe cortar antes de leer precios"),
    ):
        assert generate_blueprint(_outcome()) is None


@pytest.mark.django_db
@override_settings(TACTICAL_BUY_PAUSED=True)
def test_emit_orders_blocked_when_paused(monkeypatch) -> None:
    from apps.broker.management.commands import emit_orders as module

    class NoAlpaca:
        def __init__(self):
            raise AssertionError("emit_orders no debe tocar Alpaca con la compra congelada")

    monkeypatch.setattr(module, "AlpacaService", NoAlpaca)
    call_command("emit_orders")
