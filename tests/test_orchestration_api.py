"""Tests de los endpoints de orquestación n8n (entrega al orquestador)."""

from __future__ import annotations

from datetime import UTC

import pytest
from django.test import Client

from apps.filings.models import Company
from apps.fundamentals.services import intrinsic as intrinsic_mod
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome


@pytest.fixture(autouse=True)
def _no_telegram(monkeypatch):
    """Los endpoints notifican vía _notify al terminar — jamás sale de tests.
    Los tests que prueban el comportamiento de Telegram re-parchean encima."""
    monkeypatch.setattr("apps.core.api_orchestration.send_telegram_alert", lambda text: True)


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="ORCH", cik="0009988776", sic="3571")


def _seed(company: Company, monkeypatch) -> None:
    from apps.fundamentals.models import Statement

    monkeypatch.setattr(
        intrinsic_mod,
        "fair_value_fn",
        lambda ticker: {"fair_price": 120.0, "warnings": []},
        raising=False,
    )
    verdict = TribunalVerdict.objects.create(
        company=company, source="hunt", verdict="BUY", rationale="r"
    )
    VerdictOutcome.objects.create(verdict=verdict, thesis_state="VIGENTE")
    for stype, data in (
        ("income", {"weighted_ave_diluted_shares_os": 40_000_000, "diluted_eps": 4.0}),
        (
            "balance",
            {
                "total_equity": 8_000_000_000,
                "goodwill": 500_000_000,
                "intangible_assets": 100_000_000,
                "long_term_debt": 800_000_000,
                "cash_and_equivalents": 300_000_000,
            },
        ),
        (
            "cash",
            {
                "net_cash_from_operating_activities": 900_000_000,
                "purchase_of_plant_property_and_equipment": -100_000_000,
            },
        ),
    ):
        Statement.objects.get_or_create(
            company=company,
            statement_type=stype,
            period_end="2025-12-31",
            defaults={"fiscal_year": 2025, "fiscal_period": "FY", "data": data},
        )
    for i in range(16):
        base = 90.0 + i
        DailyPrice.objects.get_or_create(
            company=company,
            trade_date=f"2026-08-{10 + i:02d}",
            defaults={
                "open": base,
                "high": base + 2.0,
                "low": base - 1.0,
                "close": base + 1.0,
                "volume": 1000,
            },
        )


@pytest.mark.django_db
def test_ingest_anchors_endpoint(company: Company, monkeypatch, settings) -> None:
    settings.TACTICAL_NOMINAL_EQUITY = 10000
    _seed(company, monkeypatch)
    response = Client().post("/api/v1/fundamentals/ingest-anchors")
    assert response.status_code == 200
    body = response.json()
    assert body["computed"] == 1


@pytest.mark.django_db
def test_generate_blueprints_endpoint(company: Company, monkeypatch, settings) -> None:
    settings.TACTICAL_NOMINAL_EQUITY = 10000
    _seed(company, monkeypatch)
    assert intrinsic_mod.upsert_valuation_fact(company) is not None
    response = Client().post("/api/v1/tactics/generate-blueprints")
    assert response.status_code == 200
    body = response.json()
    assert body["resting"] == 1  # Reapertura Táctica: la entrada nace en reposo
    # segunda corrida: idempotente
    response = Client().post("/api/v1/tactics/generate-blueprints")
    assert response.json()["skipped"] == 1


@pytest.mark.django_db
def test_process_discovery_endpoint(company: Company) -> None:
    response = Client().post("/api/v1/supply-chain/process-discovery")
    assert response.status_code == 200
    assert "evaluated" in response.json()


@pytest.mark.django_db
def test_prudence_monitor_endpoint(company: Company, monkeypatch, settings) -> None:
    settings.TACTICAL_NOMINAL_EQUITY = 10000
    _seed(company, monkeypatch)
    # ingesta trimestral (SEC real + backoff) y Telegram (saldría al chat del
    # operador): fuera del alcance de este test — solo se verifica el shape.
    monkeypatch.setattr(
        "apps.supply_chain.services.inflections._ensure_quarterly_statements",
        lambda tickers: None,
    )
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", lambda text: False)
    response = Client().post("/api/v1/supply-chain/prudence-monitor")
    assert response.status_code == 200
    body = response.json()
    assert "inflections" in body
    assert "alerted" in body


@pytest.mark.django_db
def test_endpoints_survive_service_failure(company: Company, monkeypatch) -> None:
    """Un servicio caído → 500 limpio (el Error Trigger de n8n lo captura)."""

    def boom(*a, **k):
        raise RuntimeError("db down")

    from apps.core import api_orchestration

    monkeypatch.setattr(api_orchestration, "run_anchor_ingestion", boom)
    response = Client().post("/api/v1/fundamentals/ingest-anchors")
    assert response.status_code == 500


@pytest.mark.django_db
def test_endpoint_blueprint_500_on_failure(monkeypatch) -> None:
    def boom(*a, **k):
        raise RuntimeError("boom")

    from apps.core import api_orchestration

    monkeypatch.setattr(
        api_orchestration,
        "blueprint_svc",
        type("m", (), {"run_blueprint_engine": staticmethod(boom)}),
    )
    response = Client().post("/api/v1/tactics/generate-blueprints")
    assert response.status_code == 500


# --- consolidación Telegram (silencio doctrinal) -----------------------------


@pytest.mark.django_db
def test_anchors_telegram_only_when_new(company: Company, monkeypatch, settings) -> None:
    from apps.core import api_orchestration

    sent = []
    monkeypatch.setattr(
        api_orchestration, "send_telegram_alert", lambda text: sent.append(text) or True
    )
    _seed(company, monkeypatch)
    settings.TACTICAL_NOMINAL_EQUITY = 10000
    Client().post("/api/v1/fundamentals/ingest-anchors")
    assert len(sent) == 1
    assert "ANCLAS" in sent[0]
    Client().post("/api/v1/fundamentals/ingest-anchors")
    assert len(sent) == 1  # segunda corrida sin novedad: silencio


@pytest.mark.django_db
def test_blueprints_telegram_only_when_new(company: Company, monkeypatch, settings) -> None:
    from apps.core import api_orchestration

    sent = []
    monkeypatch.setattr(
        api_orchestration, "send_telegram_alert", lambda text: sent.append(text) or True
    )
    _seed(company, monkeypatch)
    settings.TACTICAL_NOMINAL_EQUITY = 10000
    assert intrinsic_mod.upsert_valuation_fact(company) is not None
    Client().post("/api/v1/tactics/generate-blueprints")
    assert len(sent) == 1
    assert "TÁCTICA" in sent[0]
    Client().post("/api/v1/tactics/generate-blueprints")
    assert len(sent) == 1  # sin blueprints nuevos: silencio


# --- remediación review entrega orquestador ----------------------------------


@pytest.mark.django_db
def test_process_discovery_500_on_failure(monkeypatch) -> None:
    from apps.core import api_orchestration

    def boom(*a, **k):
        raise RuntimeError("queue down")

    monkeypatch.setattr(api_orchestration.discovery, "process_discovery_queue", boom)
    response = Client().post("/api/v1/supply-chain/process-discovery")
    assert response.status_code == 500


@pytest.mark.django_db
def test_prudence_monitor_500_on_failure(monkeypatch) -> None:
    from apps.core import api_orchestration

    def boom(*a, **k):
        raise RuntimeError("scoring down")

    monkeypatch.setattr(api_orchestration, "run_prudence_monitor", boom)
    response = Client().post("/api/v1/supply-chain/prudence-monitor")
    assert response.status_code == 500


@pytest.mark.django_db
def test_telegram_failure_never_kills_the_work(company: Company, monkeypatch, settings) -> None:
    """Contrato crítico: el digest es best-effort; si Telegram revienta el
    trabajo ya persistido sobrevive y el endpoint responde 200."""
    from apps.core import api_orchestration

    def explode(text):
        raise RuntimeError("telegram down")

    monkeypatch.setattr(api_orchestration, "send_telegram_alert", explode)
    _seed(company, monkeypatch)
    settings.TACTICAL_NOMINAL_EQUITY = 10000
    response = Client().post("/api/v1/fundamentals/ingest-anchors")
    assert response.status_code == 200
    assert response.json()["computed"] == 1


def test_iso_week_gate_canonical_algorithm() -> None:
    """Espejo Python del jsCode del WF 10 (semana ISO canónica, jueves+UTC).

    La fórmula previa (miércoles + ceil contra el 4 de enero) erraba la
    paridad en el 67% de los miércoles (review entrega orquestador).
    """
    from datetime import date, datetime, timedelta

    def iso_week(day: date) -> int:
        t = datetime(day.year, day.month, day.day, tzinfo=UTC)
        day_nr = (t.weekday() + 0) % 7  # Monday=0 (weekday ya es lunes=0)
        t = t + timedelta(days=3 - day_nr)  # jueves de la semana ISO
        first_thursday = datetime(t.year, 1, 4, tzinfo=UTC)
        return 1 + round((t - first_thursday).days / 7)

    # fechas clave validadas contra el algoritmo canónico en JS
    assert iso_week(date(2026, 8, 26)) == 35  # impar → dispara
    assert iso_week(date(2026, 12, 30)) == 53  # frontera de año: impar
    assert iso_week(date(2027, 1, 6)) == 1  # semana 1 del año siguiente
    assert iso_week(date(2025, 1, 1)) == 1

    # propiedad: TODOS los miércoles 2025-2027 coinciden con isocalendar()
    day = date(2025, 1, 1)
    total = mismatches = 0
    while day.year < 2028:
        if day.weekday() == 2:  # miércoles
            total += 1
            if iso_week(day) != day.isocalendar()[1]:
                mismatches += 1
        day += timedelta(days=1)
    assert total > 150
    assert mismatches == 0


# --- Fase F (F-1/F-2): single-flight de operaciones orquestadas ---------------


@pytest.mark.django_db(transaction=True)
def test_single_flight_blocks_second_worker() -> None:
    """El 2º invocante con la misma clave espera: sin doble LLM ni Telegram."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connections

    from apps.core.services.singleflight import single_flight

    order: list[str] = []
    first_in = threading.Event()
    second_trying = threading.Event()
    release_first = threading.Event()

    def first() -> None:
        try:
            with single_flight(4242):
                order.append("first-in")
                first_in.set()
                release_first.wait(timeout=10)
            order.append("first-out")
        finally:
            connections.close_all()

    def second() -> None:
        try:
            first_in.wait(timeout=10)
            second_trying.set()  # anunciamos el intento: quedará bloqueado
            with single_flight(4242):
                order.append("second-in")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(first), pool.submit(second)]
        second_trying.wait(timeout=10)
        release_first.set()
        for future in futures:
            future.result(timeout=15)

    assert order == ["first-in", "first-out", "second-in"]


@pytest.mark.django_db
def test_discovery_and_anchors_run_under_single_flight(monkeypatch) -> None:
    """F-1/F-2: las dos operaciones con coste real corren bajo SU clave."""
    from apps.core.services import singleflight
    from apps.supply_chain.services import discovery as discovery_svc

    used: list[int] = []
    real_single_flight = singleflight.single_flight

    def spy(key: int):  # type: ignore[no-untyped-def]
        used.append(key)
        return real_single_flight(key)

    monkeypatch.setattr(discovery_svc, "single_flight", spy)
    from apps.supply_chain.services import tribunal as tribunal_svc

    monkeypatch.setattr(tribunal_svc, "evaluate_and_record", lambda ticker, **kw: {})
    result = discovery_svc.process_discovery_queue()
    assert result["evaluated"] == []
    assert used == [singleflight.SINGLE_FLIGHT_DISCOVERY]

    from apps.fundamentals.services import intrinsic

    used.clear()
    monkeypatch.setattr(intrinsic, "single_flight", spy)
    monkeypatch.setattr(intrinsic, "watched_companies", list)
    stats = intrinsic.run_anchor_ingestion()
    assert stats == {"computed": 0, "skipped": 0, "failed": 0, "ingested": 0}
    assert used == [singleflight.SINGLE_FLIGHT_ANCHORS]
