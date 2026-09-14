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

    assert route.call_count == 7  # 5 roles + 2 intentos del Juez (JUDGE_RETRIES)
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

    def fake_ruling(ticker, quant, supply, geo, devil, *, memory: str = ""):
        calls["n"] += 1
        return verdict, rationale

    monkeypatch.setattr(tvl, "frontier_ruling", fake_ruling)
    return calls


@pytest.mark.django_db
def test_gate_b_judge_receives_memory(monkeypatch) -> None:
    """Fase 74-bis: el Juez de compuerta B dictamina con la memoria del comité
    (mismos inputs que la compuerta A)."""
    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base",
        lambda: (Decimal("10000"), "test"),
    )
    _big_broker(monkeypatch, "1000")
    outcome = _setup_outcome("JUDGE7")
    captured: dict[str, str] = {}

    def fake_ruling(ticker, quant, supply, geo, devil, *, memory: str = ""):
        captured["memory"] = memory
        return "STRONG_BUY", "dictamen"

    monkeypatch.setattr(tvl, "frontier_ruling", fake_ruling)
    monkeypatch.setattr(
        "apps.supply_chain.services.lessons.past_lessons", lambda t: "MEMORIA-MARCADOR"
    )
    bp_mod.generate_blueprint(outcome)
    assert captured["memory"] == "MEMORIA-MARCADOR"


@pytest.mark.django_db
def test_gate_b_no_reports_vetoes(monkeypatch) -> None:
    """Posición >15% BP sin informes completos → veto sin despertar al Juez."""
    from apps.supply_chain.models import TribunalVerdict

    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base",
        lambda: (Decimal("10000"), "test"),
    )
    _big_broker(monkeypatch, "1000")
    outcome = _setup_outcome("JUDGE8")
    TribunalVerdict.objects.filter(outcome=outcome.pk).update(supply_report="")
    calls = _judge(monkeypatch, "STRONG_BUY")

    bp = bp_mod.generate_blueprint(outcome)

    assert bp is None
    assert calls["n"] == 0  # el Juez jamás se despierta sin informes que auditar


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


# --------------------------------------------------- blindaje (Cura 3: huecos)


@LLM_SETTINGS
@pytest.mark.django_db(transaction=True)
def test_gate_a_kimi_alucinates_non_canonical(company, monkeypatch) -> None:
    """Kimi alucina HOLD → TribunalError interceptado: descarte + evento ERROR."""
    _patch_tribunal_data(monkeypatch)
    with respx.mock(base_url="http://llm.test") as router:
        route = router.post("/chat/completions").mock(
            side_effect=_role_router(
                cio_output="VERDICT: UNCERTAIN\nRATIONALE: informes irreconciliables",
                frontier_cio_output="VERDICT: HOLD\nRATIONALE: alucinación del Juez",
            )
        )
        result = tvl.run_tribunal("msft")

    # 5 roles + 1 llamada del Juez: la alucinación es una respuesta 200 válida,
    # el TribunalError de parseo no es transportable — jamás re-intenta.
    assert route.call_count == 6
    assert result.verdict == "UNCERTAIN"
    assert result.model == settings.OPENROUTER_MODEL_OPERATIVE  # el Juez no decidió
    assert SystemEvent.objects.filter(
        kind=SystemEvent.Kind.ERROR, message__icontains="Juez inaccesible"
    ).exists()


@pytest.mark.django_db
def test_gate_b_kimi_alucinates_non_canonical(monkeypatch) -> None:
    """Kimi alucina HOLD en compuerta B → veto fail-safe + evento ERROR."""
    from apps.supply_chain.services.tribunal import TribunalError

    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base",
        lambda: (Decimal("10000"), "test"),
    )
    _big_broker(monkeypatch, "1000")
    outcome = _setup_outcome("JUDGE6")

    def judge_delusional(*_a, **_kw):
        raise TribunalError("veredicto del CIO no canónico: HOLD")

    monkeypatch.setattr(tvl, "frontier_ruling", judge_delusional)
    bp = bp_mod.generate_blueprint(outcome)

    assert bp is None
    assert TradeBlueprint.objects.count() == 0
    assert SystemEvent.objects.filter(
        kind=SystemEvent.Kind.ERROR, message__icontains="Juez inaccesible"
    ).exists()


@LLM_SETTINGS
@pytest.mark.django_db(transaction=True)
def test_evaluate_and_record_persists_uncertain_verdict(company, monkeypatch) -> None:
    """Flujo completo: Pro duda, Kimi ratifica → veredicto UNCERTAIN persistido
    con model=frontier, excluido del ciclo de outcomes."""
    _patch_tribunal_data(monkeypatch)
    monkeypatch.setattr("apps.core.services.pipeline.ensure_data", lambda ticker: [])
    with respx.mock(base_url="http://llm.test") as router:
        router.post("/chat/completions").mock(
            side_effect=_role_router(
                cio_output="VERDICT: UNCERTAIN\nRATIONALE: irreconciliable",
                frontier_cio_output="VERDICT: UNCERTAIN\nRATIONALE: ratificado",
            )
        )
        result = tvl.evaluate_and_record("msft", source="mcp")

    assert result["verdict"] == "UNCERTAIN"
    assert result["model"] == settings.OPENROUTER_MODEL_FRONTIER
    assert result["persisted"] is True
    from apps.supply_chain.models import TribunalVerdict

    row = TribunalVerdict.objects.get(company=company, verdict="UNCERTAIN")
    assert row.model == settings.OPENROUTER_MODEL_FRONTIER


@pytest.mark.django_db
def test_ensure_outcomes_never_creates_row_for_uncertain(company) -> None:
    """End-to-end: un UNCERTAIN no genera fila de outcome (ni HIT ni MISS)."""
    from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
    from apps.supply_chain.services.outcomes import ensure_outcomes

    TribunalVerdict.objects.create(
        company=company, source="hunt", verdict="UNCERTAIN", rationale="duda"
    )
    stats = ensure_outcomes()
    assert stats["created"] == 0
    assert VerdictOutcome.objects.count() == 0


@pytest.mark.django_db
def test_position_proposal_returns_none_for_uncertain(company) -> None:
    """El motor de sizing nunca propone orden sobre una indecisión."""
    from apps.portfolio.services.proposal import position_proposal
    from apps.supply_chain.models import TribunalVerdict

    TribunalVerdict.objects.create(
        company=company, source="hunt", verdict="UNCERTAIN", rationale="duda"
    )
    proposal = position_proposal(company.ticker)
    assert proposal["action"] == "NONE"
    assert proposal["suggested_weight_pct"] == 0.0


@pytest.mark.django_db
def test_gate_b_also_gates_resting_blueprints(monkeypatch) -> None:
    """Pin de diseño: una póliza RESTING (reposo, no consume cash aún) se
    audita igual — cuando el mercado cruce el LIMIT el dinero saldrá."""
    monkeypatch.setattr(
        "apps.tactics.services.blueprint.equity_base",
        lambda: (Decimal("30000"), "test"),
    )
    _big_broker(monkeypatch, "1000")  # umbral 15% = 150; la posición ~500 lo supera
    make_company("JUDGE7")
    make_prices("JUDGE7", 10.0)
    # Ley 3: el FV debe superar el TP (close + 2.5xATR ≈ 20.75) → ancla 22
    make_anchor("JUDGE7", 22.0)  # RESTING con margen real para el Juez auditar
    outcome = make_verdict("JUDGE7", "STRONG_BUY")
    calls = _judge(monkeypatch, "STRONG_BUY")

    bp = bp_mod.generate_blueprint(outcome)

    assert bp is not None
    assert bp.status == TradeBlueprint.Status.RESTING
    assert calls["n"] == 1
    assert SystemEvent.objects.filter(
        kind=SystemEvent.Kind.LLM, message__icontains="el Juez ratifica"
    ).exists()


def test_frontier_ruling_uses_tight_judge_budget(monkeypatch) -> None:
    """Cura H1 fijada: el Juez llama con retries=2/timeout=120 — jamás agota
    el time-to-live de los flujos n8n."""
    from django.conf import settings as dj_settings

    captured: dict = {}

    def fake_complete_json(system, user, *, model=None, retries=3, timeout=300, **_kw):
        captured.update({"model": model, "retries": retries, "timeout": timeout})
        return {"output": "VERDICT: BUY\nRATIONALE: ok"}

    monkeypatch.setattr(tvl, "complete_json", fake_complete_json)
    verdict, _ = tvl.frontier_ruling("MSFT", "q", "s", "g", "d")

    assert verdict == "BUY"
    assert captured == {
        "model": dj_settings.OPENROUTER_MODEL_FRONTIER,
        "retries": tvl.JUDGE_RETRIES,
        "timeout": tvl.JUDGE_TIMEOUT_S,
    }
    assert (tvl.JUDGE_RETRIES, tvl.JUDGE_TIMEOUT_S) == (2, 120)
