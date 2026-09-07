"""Tests de las superficies tácticas (Fase 58): API, comando, MCP y admin."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.contrib import admin as django_admin
from django.core.management import call_command
from django.test import Client

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.supply_chain.services.tribunal import TribunalResult
from apps.supply_chain.services.verdict_store import record_verdict
from apps.tactics.models import TradeBlueprint
from apps.tactics.services import blueprint as mod

D = Decimal


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="TACT", sic="3571")


@pytest.fixture
def blueprint(company: Company, monkeypatch, settings) -> TradeBlueprint:
    """Blueprint GENERATED listo: 16 velas + ancla 120 + equity nominal.

    Compuerta B (Fase LLM): el fixture inyecta un buying power de $10000 —
    la posición (~$1-2k) queda bajo el 15% ($1500) y el Juez no despierta.
    """
    settings.TACTICAL_NOMINAL_EQUITY = 10000
    monkeypatch.setattr(mod, "fair_value_fn", lambda ticker: {"fair_price": 120.0, "warnings": []})
    record_verdict(
        TribunalResult(
            ticker="TACT",
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="BUY",
            rationale="r",
            model="m",
        ),
        source="hunt",
    )
    outcome = VerdictOutcome.objects.create(
        verdict=TribunalVerdict.objects.get(company=company), thesis_state="VIGENTE"
    )
    for i in range(16):
        base = 90.0 + i
        DailyPrice.objects.create(
            company=company,
            trade_date=f"2026-08-{10 + i:02d}",
            open=base,
            high=base + 2.0,
            low=base - 1.0,
            close=base + 1.0,
            volume=1000,
        )
    bp = mod.generate_blueprint(outcome)
    assert bp is not None
    return bp


# --- API --------------------------------------------------------------------


@pytest.mark.django_db
def test_api_lists_blueprints(blueprint: TradeBlueprint) -> None:
    response = Client().get("/api/v1/tactics/blueprints")
    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 1
    assert rows[0]["ticker"] == "TACT"
    assert rows[0]["entry_tif"] == "GTC"
    assert rows[0]["oco_tif"] == "GTC"
    assert rows[0]["oco_spec"]["stop_leg"]["tif"] == "GTC"
    assert rows[0]["equity_source"] == "nominal"


@pytest.mark.django_db
def test_api_blueprint_by_ticker(blueprint: TradeBlueprint) -> None:
    response = Client().get("/api/v1/companies/TACT/trade-blueprint")
    assert response.status_code == 200
    assert response.json()["sl_price"] == float(blueprint.sl_price)


@pytest.mark.django_db
def test_api_blueprint_404_without_one(company: Company) -> None:
    response = Client().get("/api/v1/companies/TACT/trade-blueprint")
    assert response.status_code == 404


# --- comando ----------------------------------------------------------------


@pytest.mark.django_db
def test_command_reports_counts(blueprint: TradeBlueprint, capsys) -> None:
    call_command("generate_trade_blueprints")
    out = capsys.readouterr().out
    assert "generados=0" in out
    assert "omitidos=1" in out


@pytest.mark.django_db
def test_command_generates_from_scratch(company: Company, monkeypatch, settings, capsys) -> None:
    settings.TACTICAL_NOMINAL_EQUITY = 10000
    monkeypatch.setattr(mod, "fair_value_fn", lambda ticker: {"fair_price": 120.0, "warnings": []})
    record_verdict(
        TribunalResult(
            ticker="TACT",
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="BUY",
            rationale="r",
            model="m",
        ),
        source="hunt",
    )
    VerdictOutcome.objects.create(
        verdict=TribunalVerdict.objects.get(company=company), thesis_state="VIGENTE"
    )
    for i in range(16):
        base = 90.0 + i
        DailyPrice.objects.create(
            company=company,
            trade_date=f"2026-08-{10 + i:02d}",
            open=base,
            high=base + 2.0,
            low=base - 1.0,
            close=base + 1.0,
            volume=1000,
        )
    call_command("generate_trade_blueprints")
    # Reapertura Táctica: la póliza nace en REPOSO (LIMIT = precio - 0.5xATR)
    assert "reposos=1" in capsys.readouterr().out
    assert TradeBlueprint.objects.count() == 1


# --- admin ------------------------------------------------------------------


@pytest.mark.django_db
def test_admin_order_status_is_the_only_editable_field(blueprint: TradeBlueprint) -> None:
    from apps.tactics.admin import TradeBlueprintAdmin

    admin = TradeBlueprintAdmin(TradeBlueprint, django_admin.site)
    readonly = admin.get_readonly_fields(None, blueprint)
    assert "order_status" not in readonly
    assert "sl_price" in readonly
    assert "shares" in readonly
    assert admin.has_add_permission(None) is False


# --- MCP --------------------------------------------------------------------


@pytest.mark.django_db
def test_mcp_tool_returns_blueprint(blueprint: TradeBlueprint) -> None:
    import mcp_server

    out = mcp_server.get_trade_blueprint("tact")
    assert out.ticker == "TACT"
    assert out.entry_tif == "GTC"
    assert out.oco_spec["limit_leg"]["tif"] == "GTC"


@pytest.mark.django_db
def test_mcp_tool_raises_value_error_without_blueprint(company: Company) -> None:
    import mcp_server

    with pytest.raises(ValueError, match="sin blueprint táctico"):
        mcp_server.get_trade_blueprint("TACT")


@pytest.mark.django_db
def test_mcp_tool_unknown_ticker_raises_value_error(db) -> None:
    import mcp_server

    with pytest.raises(ValueError, match="sin blueprint táctico"):
        mcp_server.get_trade_blueprint("ZZZZ")


@pytest.mark.django_db
def test_race_guard_returns_existing_blueprint(blueprint: TradeBlueprint, monkeypatch) -> None:
    """La constraint es la última palabra: create en carrera devuelve el existente."""
    from django.db import IntegrityError

    def boom(*args, **kwargs):
        raise IntegrityError("uniq")

    monkeypatch.setattr(TradeBlueprint.objects, "create", boom)
    outcome = blueprint.outcome
    winner = mod.generate_blueprint(outcome)
    if winner is None:  # debug: qué abort ocurrió
        from apps.core.models import SystemEvent

        print(
            "EVENTOS:",
            list(SystemEvent.objects.filter(kind="tactics").values_list("message", flat=True)),
        )
    assert winner is not None
    assert winner.pk == blueprint.pk
    assert TradeBlueprint.objects.count() == 1


@pytest.mark.django_db
def test_admin_display_methods(blueprint: TradeBlueprint) -> None:
    from apps.tactics.admin import TradeBlueprintAdmin

    assert TradeBlueprintAdmin.ticker(blueprint) == "TACT"
    assert TradeBlueprintAdmin.verdict_level(blueprint) == "BUY"
