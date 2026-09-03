"""F62 — servicio de sweep mensual: guard de créditos y contabilidad exacta.

Cubre los dos bugs del runner v2 (02-09): falso 402 por substring ("44020"
contiene "402") y shutdown(wait=True) que siguió gastando LLM tras el abort.
"""

from unittest.mock import patch

import pytest
from django.conf import settings
from django.test import Client

from apps.core.models import SystemEvent
from apps.supply_chain.services import sweep


@pytest.fixture
def _reset_state():
    with sweep._state_lock:
        sweep._state.clear()
        sweep._state["running"] = False
    yield
    with sweep._state_lock:
        sweep._state.clear()
        sweep._state["running"] = False


class BudgetBoomError(RuntimeError):
    pass


def test_is_budget_error_real_vs_false_positive() -> None:
    """402 real por status_code — JAMÁS substring (44020 contiene 402)."""
    import httpx

    from apps.supply_chain.services.llm import LLMError

    req = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    resp402 = httpx.Response(402, request=req)
    real = LLMError("LLM call failed after 3 attempts")
    real.__cause__ = httpx.HTTPStatusError("402", request=req, response=resp402)
    assert sweep._is_budget_error(real) is True

    # falso positivo: ValueError cuyo texto contiene "402" dentro de "44020"
    other = ValueError("shares implausibles (44020) — unidades mal escaladas")
    assert sweep._is_budget_error(other) is False

    # mensaje directo de OpenRouter
    assert sweep._is_budget_error(LLMError("Insufficient credits")) is True


@pytest.mark.django_db
@pytest.mark.usefixtures("_reset_state")
def test_start_sweep_single_flight_and_lifecycle(monkeypatch) -> None:
    """Doble arranque → started False; telemetría SystemEvent al cerrar."""
    monkeypatch.setattr(sweep, "_sweep_tickers", list)
    monkeypatch.setattr(sweep, "_credits_remaining", lambda: 9.0)
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", lambda text: True)

    # SyncThread: el "hilo" corre síncrono — determinista, sin race con
    # pytest-django (la transacción del test no es visible para hilos reales).
    class SyncThread:
        def __init__(self, target, kwargs=None, daemon=None):
            self._target, self._kwargs = target, kwargs or {}

        def start(self):
            self._target(**self._kwargs)

    monkeypatch.setattr(sweep.threading, "Thread", SyncThread)
    r = sweep.start_sweep()
    assert r["started"] is True
    assert sweep.sweep_status()["running"] is False  # el sync terminó
    # single-flight directo: con running=True el arranque se rechaza
    with sweep._state_lock:
        sweep._state["running"] = True
    r2 = sweep.start_sweep()
    assert r2["started"] is False
    # y tras liberar el flag, vuelve a arrancar
    with sweep._state_lock:
        sweep._state["running"] = False
    # espera el cierre del hilo (lista vacía → termina inmediatamente)
    for _ in range(50):
        if not sweep.sweep_status()["running"]:
            break
        import time

        time.sleep(0.1)
    assert sweep.sweep_status()["running"] is False
    assert SystemEvent.objects.filter(kind=SystemEvent.Kind.SWEEP).count() == 1


@pytest.mark.django_db
def test_run_sweep_counts_and_budget_stop(monkeypatch) -> None:
    """3 tickers: uno ok, uno 402 real (parada), uno no llega → contados."""
    calls: list[str] = []

    def fake_eval(ticker: str, model=None, *, source: str = "sweep") -> dict:
        calls.append(ticker)
        if ticker == "B402":
            exc = BudgetBoomError("LLM call failed after 3 attempts")
            import httpx

            req = httpx.Request("POST", "https://x")
            exc.__cause__ = httpx.HTTPStatusError(
                "402", request=req, response=httpx.Response(402, request=req)
            )
            raise exc
        return {"verdict": "BUY", "rationale": "r", "model": "m"}

    monkeypatch.setattr(sweep, "_sweep_tickers", lambda: ["A100", "B402", "C200"])
    monkeypatch.setattr("apps.supply_chain.services.tribunal.evaluate_and_record", fake_eval)
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", lambda text: True)

    with patch.object(sweep, "_credits_remaining", side_effect=[9.0, 9.0, 1.5, 1.5]):
        sweep._run_sweep(workers=3, reserve=2.0)

    status = sweep.sweep_status()
    assert status["running"] is False
    assert "presupuesto agotado (402)" in status["last_message"]
    assert SystemEvent.objects.filter(kind=SystemEvent.Kind.SWEEP).count() == 1
    ev = SystemEvent.objects.filter(kind=SystemEvent.Kind.SWEEP).first()
    assert ev is not None
    payload = ev.payload
    assert payload["stop_reason"] == "presupuesto agotado (402)"
    assert "A100:BUY" in payload["verdicts"]
    # el stop detiene la SUMISIÓN restante; lo in-flight se drena y se cuenta
    assert calls == ["A100", "B402", "C200"]
    assert payload["evaluated"] == 2
    assert payload["failed"] == 1


@pytest.mark.django_db
def test_run_sweep_credit_reserve_stop(monkeypatch) -> None:
    """Sin 402: la reserva de créditos para el sweep entre tandas."""
    monkeypatch.setattr(sweep, "_sweep_tickers", lambda: [f"T{i:03d}" for i in range(60)])
    monkeypatch.setattr(
        "apps.supply_chain.services.tribunal.evaluate_and_record",
        lambda ticker, model=None, *, source="sweep": {
            "verdict": "TOXIC",
            "rationale": "r",
            "model": "m",
        },
    )
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", lambda text: True)
    # saldos: inicial 9, luego 3.0 (≥ reserva en check 1), 1.5 (check 2 → stop)
    with patch.object(sweep, "_credits_remaining", side_effect=[9.0, 1.5, 1.5, 1.5]):
        sweep._run_sweep(workers=5, reserve=2.0)
    status = sweep.sweep_status()
    assert "reserva de créditos" in status["last_message"]
    assert status["done"] < 60  # paró antes de agotar la lista


@pytest.mark.django_db
def test_sweep_skips_recent_verdicts(monkeypatch) -> None:
    """Veredicto <7d → no se re-paga (skip por frescura)."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.filings.models import Company
    from apps.supply_chain.models import TribunalVerdict

    Company.objects.create(ticker="FRESH1", exchange="NASDAQ")
    TribunalVerdict.objects.create(
        company=Company.objects.get(ticker="FRESH1"),
        source="sweep",
        verdict="BUY",
        rationale="reciente",
        created_at=timezone.now() - timedelta(days=2),
    )
    monkeypatch.setattr(sweep, "_sweep_tickers", lambda: ["FRESH1", "OLD999"])
    calls: list[str] = []

    def fake_eval(ticker: str, model=None, *, source: str = "sweep") -> dict:
        calls.append(ticker)
        return {"verdict": "SELL", "rationale": "r", "model": "m"}

    monkeypatch.setattr("apps.supply_chain.services.tribunal.evaluate_and_record", fake_eval)
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", lambda text: True)
    monkeypatch.setattr(sweep, "_credits_remaining", lambda: 9.0)
    sweep._run_sweep(workers=2, reserve=2.0)
    assert calls == ["OLD999"]  # FRESH1 saltado por frescura


def test_sweep_api_endpoints(admin_client: Client, monkeypatch) -> None:
    """POST /sweep/start + GET /sweep/status: contract del endpoint."""
    monkeypatch.setattr(sweep, "start_sweep", lambda **kw: {"started": True})
    r = admin_client.post("/api/v1/sweep/start")
    assert r.status_code == 200
    assert r.json()["started"] is True
    r2 = admin_client.get("/api/v1/sweep/status")
    assert r2.status_code == 200
    assert "running" in r2.json()


@pytest.mark.django_db
def test_sweep_tickers_falls_back_on_partial_scrape(monkeypatch, tmp_path) -> None:
    """C2: scrape <300 → CRITICAL + fallback al universo persistido."""
    from django.conf import settings

    monkeypatch.setattr(
        "apps.market.management.commands.fetch_universe.build_universe",
        lambda: {"merged": ["AAP", "ABR", "ACHC"]},  # raspado parcial: 3
    )
    fallback = tmp_path / "universe_mid_small.txt"
    fallback.write_text("\n".join(f"T{i:03d}" for i in range(350)) + "\n")
    # el servicio lee settings.BASE_DIR/universe_mid_small.txt → tmp_path real
    monkeypatch.setattr(settings, "BASE_DIR", tmp_path)

    tickers = sweep._sweep_tickers()
    assert len(tickers) == 350
    assert "T000" in tickers


@pytest.mark.django_db
def test_sweep_tickers_healthy_scrape_no_fallback(monkeypatch) -> None:
    monkeypatch.setattr(
        "apps.market.management.commands.fetch_universe.build_universe",
        lambda: {"merged": [f"T{i:03d}" for i in range(400)]},
    )
    assert len(sweep._sweep_tickers()) == 400


@pytest.mark.django_db
def test_sweep_tickers_raises_when_no_fallback(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        "apps.market.management.commands.fetch_universe.build_universe",
        lambda: {"merged": ["AAP", "ABR"]},
    )
    monkeypatch.setattr(settings, "BASE_DIR", tmp_path)  # sin universe_mid_small.txt
    with pytest.raises(RuntimeError, match="no fiable"):
        sweep._sweep_tickers()
