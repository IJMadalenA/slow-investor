"""Compuertas del Juez (Fase LLM): la flota de 3 modelos bajo TDD.

Compuerta A: incertidumbre epistémica del CIO (Intelecto Operativo) →
Kimi K3 (Juez de Última Instancia) re-dictamina. Compuerta B: posición
> 15% del buying power libre → auditoría de segunda instancia del
veredicto fundacional. Doctrina bajo prueba: el sistema prefiere no
operar antes que saltarse la compuerta.
"""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest
import respx
from django.conf import settings

from apps.core.models import SystemEvent
from apps.supply_chain.models import VerdictOutcome
from apps.supply_chain.services import tribunal as tvl
from apps.tactics.models import TradeBlueprint
from apps.tactics.services import blueprint as bp_mod
from tests.tactics_helpers import (
    make_anchor,
    make_company,
    make_prices,
    make_verdict,
)
from tests.test_tribunal import LLM_SETTINGS, _patch_tribunal_data, _role_router

pytestmark = pytest.mark.django_db


@pytest.fixture
def company(db):
    from apps.filings.models import Company

    return Company.objects.create(ticker="MSFT", name="Microsoft Corporation")


# ------------------------------------------------------------- vocabulario


def test_uncertain_verdict_is_canonical() -> None:
    """Fase LLM: UNCERTAIN entra al set canónico (y su adyacencia es única)."""
    assert tvl._parse_cio_output("VERDICT: UNCERTAIN\nRATIONALE: x") == ("UNCERTAIN", "x")
    assert "UNCERTAIN" in tvl.CANONICAL_VERDICTS
    assert tvl.ADJACENCY["UNCERTAIN"] == {"UNCERTAIN"}


def test_uncertain_is_excluded_from_outcomes(company) -> None:
    """La indecisión auditable jamás se mide como HIT/MISS: no mancha el hit-rate."""
    from apps.filings.models import Company
    from apps.supply_chain.models import TribunalVerdict
    from apps.supply_chain.services.outcomes import _parseable_verdicts

    c = Company.objects.get(ticker=company.ticker)
    TribunalVerdict.objects.create(company=c, source="hunt", verdict="UNCERTAIN", rationale="r")
    tickers = {v.company.ticker for v in _parseable_verdicts()}
    assert c.ticker not in tickers


# ------------------------------------------------------- compuerta A (Tribunal)


@LLM_SETTINGS
@pytest.mark.django_db(transaction=True)
def test_gate_a_judge_resolves_uncertainty(company, monkeypatch) -> None:
    """CIO en UNCERTAIN → el Juez dicta BUY: su veredicto manda y queda auditado."""
    _patch_tribunal_data(monkeypatch)
    with respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(
            side_effect=_role_router(
                cio_output="VERDICT: UNCERTAIN\nRATIONALE: informes irreconciliables",
                frontier_cio_output="VERDICT: BUY\nRATIONALE: el juez dicta",
            )
        )
        result = tvl.run_tribunal("msft")

    assert route.call_count == 6  # 5 roles del Intelecto + re-dictamen del Juez
    assert result.verdict == "BUY"
    assert result.rationale == "el juez dicta"
    assert result.model == settings.OPENROUTER_MODEL_FRONTIER
    assert SystemEvent.objects.filter(
        kind=SystemEvent.Kind.LLM, message__icontains="el Juez dicta BUY"
    ).exists()


@LLM_SETTINGS
@pytest.mark.django_db(transaction=True)
def test_gate_a_judge_ratifies_uncertainty(company, monkeypatch) -> None:
    """Kimi también duda → candidato descartado: UNCERTAIN persiste, sin orden."""
    _patch_tribunal_data(monkeypatch)
    with respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(
            side_effect=_role_router(
                cio_output="VERDICT: UNCERTAIN\nRATIONALE: informes irreconciliables",
                frontier_cio_output="VERDICT: UNCERTAIN\nRATIONALE: ratificado: sigo sin resolver",
            )
        )
        result = tvl.run_tribunal("msft")

    assert route.call_count == 6
    assert result.verdict == "UNCERTAIN"
    assert result.model == settings.OPENROUTER_MODEL_FRONTIER
    assert SystemEvent.objects.filter(
        kind=SystemEvent.Kind.LLM, message__icontains="ratifica la incertidumbre"
    ).exists()


@LLM_SETTINGS
@pytest.mark.django_db(transaction=True)
def test_gate_a_judge_unreachable_prefers_not_operating(company, monkeypatch) -> None:
    """Juez caído → incertidumbre conservada + evento ERROR: no se opera."""
    _patch_tribunal_data(monkeypatch)
    intellect = _role_router(cio_output="VERDICT: UNCERTAIN\nRATIONALE: irreconciliable")

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("model") == settings.OPENROUTER_MODEL_FRONTIER:
            return httpx.Response(503, json={"error": "juez caído"})
        return intellect(request)

    with respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(side_effect=respond)
        result = tvl.run_tribunal("msft")

    assert route.call_count == 8  # 5 roles + 3 intentos del Juez (reintentos del cliente)
    assert result.verdict == "UNCERTAIN"
    assert SystemEvent.objects.filter(
        kind=SystemEvent.Kind.ERROR, message__icontains="Juez inaccesible"
    ).exists()


# ------------------------------------------------------- compuerta B (Blueprint)


def _setup_outcome(ticker: str, verdict: str = "STRONG_BUY") -> VerdictOutcome:
    make_company(ticker)
    make_prices(ticker, 10.0)
    make_anchor(ticker, 20.0)
    return make_verdict(ticker, verdict)


def _big_broker(monkeypatch, buying_power: str) -> None:
    class _TinyAlpaca:
        def get_account(self) -> dict[str, str]:
            return {"equity": buying_power, "cash": buying_power, "buying_power": buying_power}

    monkeypatch.setattr(bp_mod, "AlpacaService", _TinyAlpaca)


def _judge(monkeypatch, verdict: str, rationale: str = "dictamen del juez") -> dict[str, int]:
    calls = {"n": 0}

    def fake_ruling(ticker, quant, supply, geo, devil):
        calls["n"] += 1
        return verdict, rationale

    monkeypatch.setattr(tvl, "frontier_ruling", fake_ruling)
    return calls


def test_gate_b_judge_ratifies_big_position(monkeypatch) -> None:
    """Posición > 15% BP → el Juez ratifica STRONG_BUY: la póliza nace."""
    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base",
        lambda: (Decimal("10000"), "test"),
    )
    _big_broker(monkeypatch, "1000")  # umbral 15% = 150; la posición ~500 lo supera
    outcome = _setup_outcome("JUDGE1")
    calls = _judge(monkeypatch, "STRONG_BUY")

    bp = bp_mod.generate_blueprint(outcome)

    assert bp is not None
    assert calls["n"] == 1
    assert SystemEvent.objects.filter(
        kind=SystemEvent.Kind.LLM, message__icontains="el Juez ratifica"
    ).exists()


def test_gate_b_judge_vetoes(monkeypatch) -> None:
    """El Juez dicta SELL sobre una posición grande → veto: no se opera."""
    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base",
        lambda: (Decimal("10000"), "test"),
    )
    _big_broker(monkeypatch, "1000")
    outcome = _setup_outcome("JUDGE2")
    calls = _judge(monkeypatch, "SELL")
    sent = {"telegram": False}

    def _telegram(text: str) -> bool:
        sent["telegram"] = True
        return True

    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", _telegram)
    bp = bp_mod.generate_blueprint(outcome)

    assert bp is None
    assert calls["n"] == 1
    assert TradeBlueprint.objects.count() == 0
    assert SystemEvent.objects.filter(
        kind=SystemEvent.Kind.TACTICS, message__icontains="VETO del Juez"
    ).exists()
    assert sent["telegram"], "el veto debe notificar por Telegram"


def test_gate_b_judge_unreachable_prefers_not_operating(monkeypatch) -> None:
    """Juez caído con posición > 15% BP → aborto: jamás se salta la compuerta."""
    from apps.supply_chain.services.llm import LLMError

    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base",
        lambda: (Decimal("10000"), "test"),
    )
    _big_broker(monkeypatch, "1000")
    outcome = _setup_outcome("JUDGE3")

    def judge_down(*_a, **_kw):
        raise LLMError("juez caído")

    monkeypatch.setattr(tvl, "frontier_ruling", judge_down)
    bp = bp_mod.generate_blueprint(outcome)

    assert bp is None
    assert TradeBlueprint.objects.count() == 0
    assert SystemEvent.objects.filter(
        kind=SystemEvent.Kind.ERROR, message__icontains="Juez inaccesible"
    ).exists()


def test_gate_b_without_buying_power_fails_safe(monkeypatch) -> None:
    """Sin BP legible → aborto fail-safe: la compuerta no puede auditar."""
    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base",
        lambda: (Decimal("10000"), "test"),
    )

    class _DeadAlpaca:
        def get_account(self) -> dict[str, str]:
            raise RuntimeError("broker down")

    monkeypatch.setattr(bp_mod, "AlpacaService", _DeadAlpaca)
    outcome = _setup_outcome("JUDGE4")
    calls = _judge(monkeypatch, "STRONG_BUY")

    bp = bp_mod.generate_blueprint(outcome)

    assert bp is None
    assert calls["n"] == 0  # el Juez ni se despierta: no hay BP que audite
    assert TradeBlueprint.objects.count() == 0


def test_gate_b_silent_under_15_percent(monkeypatch) -> None:
    """Posición bajo el 15% BP → el Juez no despierta (mundo sano)."""
    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base",
        lambda: (Decimal("10000"), "test"),
    )
    outcome = _setup_outcome("JUDGE5")  # conftest autouse: BP 10_000 → umbral 1_500
    calls = _judge(monkeypatch, "STRONG_BUY")

    bp = bp_mod.generate_blueprint(outcome)

    assert bp is not None
    assert calls["n"] == 0
    assert not SystemEvent.objects.filter(kind=SystemEvent.Kind.LLM).exists()
