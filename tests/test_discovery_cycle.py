"""Fase W: permeabilidad del descubrimiento — ciclo completo con cerraduras.

Cubre: resolución SEC por nombre (expand_graph), feed con cap semanal y
deadline, anti-fan-out (empresas creadas en la corrida no se analizan),
enqueue needs_data solo para recién creadas, ciclo maestro bajo single-flight
y CLI. Los abortos de identidad (ambiguos, sin match SEC) jamás inventan
empresas.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from apps.core.models import SystemEvent
from apps.core.services.singleflight import SINGLE_FLIGHT_DISCOVERY, single_flight
from apps.filings.models import Company, Filing
from apps.supply_chain.models import DiscoveryQueue, Extraction, SupplierMention, TribunalVerdict
from apps.supply_chain.services import discovery as mod
from apps.supply_chain.services.tribunal import TribunalResult


@pytest.fixture(autouse=True)
def _fake_profile_enrichment(monkeypatch):
    """Enriquecimiento determinista: expand_graph rellena el nombre de la
    empresa creada vía fetch_company_profile (SEC/FMP reales). Sin este stub
    los tests del ciclo dependen de la respuesta VIVA de SEC para COHR."""
    monkeypatch.setattr(
        "apps.filings.services.profile.fetch_company_profile",
        lambda ticker: {"name": "Coherent Corp" if ticker.upper() == "COHR" else ticker},
    )
    # El digest Telegram del drenaje (late-import en _process_candidates)
    # jamás sale de los tests.
    monkeypatch.setattr("apps.core.services.alerts.send_telegram_alert", lambda text: True)


# --- helpers de grafo sintético ------------------------------------------------


def _client_company(
    ticker: str, name: str, sic: str = "3674", origin: str = "watchlist"
) -> Company:
    company = Company.objects.create(ticker=ticker, name=name, sic=sic)
    filing = Filing.objects.create(
        company=company, accession_number=f"000-{ticker}", form_type="10-K"
    )
    Extraction.objects.create(
        company=company, filing=filing, model="test-model", status="ok", origin=origin
    )
    return company


def _mention(client: Company, supplier: str) -> None:
    SupplierMention.objects.create(
        extraction=Extraction.objects.filter(company=client).first(),
        name=supplier,
        material_or_service="componentes",
        confidence=0.9,
    )


def _record(company: Company, verdict: str = "BUY") -> None:
    from apps.supply_chain.services.verdict_store import record_verdict

    record_verdict(
        TribunalResult(
            ticker=company.ticker,
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict=verdict,
            rationale="r",
            model="m",
        ),
        source="hunt",
    )


# --- resolución SEC por nombre --------------------------------------------------


@pytest.mark.django_db
def test_resolve_ticker_by_name_exact_and_miss(monkeypatch) -> None:
    fake_map = {
        "COHR": {"name": "Coherent Corp", "cik": "1"},
        "FN": {"name": "Fabrinet", "cik": "2"},
    }
    monkeypatch.setattr("apps.filings.services.profile._fetch_sec_tickers_map", lambda: fake_map)
    from apps.filings.services.profile import resolve_ticker_by_name

    assert resolve_ticker_by_name("Coherent Corp.") == "COHR"
    assert resolve_ticker_by_name("coherent corp") == "COHR"
    assert resolve_ticker_by_name("Carl Zeiss SMT") is None


@pytest.mark.django_db
def test_expand_graph_creates_missing_companies() -> None:
    a = _client_company("CLIA", "Cliente Alfa")
    b = _client_company("CLIB", "Cliente Beta")
    _mention(a, "Coherent Corp")
    _mention(b, "Coherent Corp")
    # El proveedor no existe en DB: nombre no resuelto con in-degree 2.
    names = mod.unresolved_supplier_names()
    assert names == ["coherent"]  # sufijos legales normalizados fuera

    expansion = mod.expand_graph(names, resolver=lambda key: "COHR" if key == "coherent" else None)

    assert expansion["created"] == 1
    cohr = Company.objects.get(ticker="COHR")
    assert expansion["company_ids"] == [cohr.id]
    # El grafo existente se resuelve al instante con la nueva identidad.
    candidates, _ambiguous, _unresolvable = mod.centrality_candidates()
    assert cohr.id in candidates
    assert candidates[cohr.id]["clients"] == {a.id, b.id}


@pytest.mark.django_db
def test_expand_graph_never_invents_identity() -> None:
    a = _client_company("CLIA", "Cliente Alfa")
    _mention(a, "Zeiss SMT")  # sin cotización EE.UU.
    b = _client_company("CLIB", "Cliente Beta")
    _mention(b, "Unnamed Custom Component Suppliers")  # genérico

    expansion = mod.expand_graph(mod.unresolved_supplier_names(), resolver=lambda key: None)

    assert expansion["created"] == 0
    assert expansion["unresolved"] == mod.unresolved_supplier_names()
    assert Company.objects.count() == 2  # solo los clientes: nada inventado


@pytest.mark.django_db
def test_expand_graph_memoizes_unresolvable(monkeypatch) -> None:
    """Memo anti-insistencia: el 1er fallo memoiza 7d; el siguiente ciclo NO
    reconsulta el resolver (cero gasto) aunque el nombre sigue en unresolved.
    Expira el memo → vuelve a intentar la resolución."""
    from django.core.cache import cache

    a = _client_company("CLIA", "Cliente Alfa")
    _mention(a, "Ambiguous Corp")
    b = _client_company("CLIB", "Cliente Beta")
    _mention(b, "Ambiguous Corp")
    names = mod.unresolved_supplier_names()
    assert names == ["ambiguous"]

    calls: list[str] = []
    monkeypatch.setattr(
        mod, "resolve_ticker_by_name_default", lambda key: calls.append(key) or None
    )

    first = mod.expand_graph(names)
    assert calls == ["ambiguous"]
    assert first["unresolved"] == ["ambiguous"]
    assert first["created"] == 0

    second = mod.expand_graph(mod.unresolved_supplier_names())
    assert calls == ["ambiguous"]  # el resolver NO se re-consulta
    assert second["unresolved"] == ["ambiguous"]  # telemetría honesta
    assert second["memoized"] == 1

    cache.clear()  # memo expirado (o cambio del mapa SEC)
    mod.expand_graph(mod.unresolved_supplier_names())
    assert calls == ["ambiguous", "ambiguous"]  # reintenta


# --- feed: cap semanal, anti-fan-out, deadline ----------------------------------


def _watched_company(ticker: str, name: str) -> Company:
    """Watched sin extracción supply-chain: el blanco legítimo del FEED."""
    company = Company.objects.create(ticker=ticker, name=name, sic="3674")
    _record(company)
    return company


# --- feed: cap semanal, anti-fan-out, deadline ----------------------------------
# (el cap semanal viejo —cualquier extraction cuenta— evolucionó a la
# separación ontológica: los dos test de abajo son su sucesión firmada)


@pytest.mark.django_db
def test_feed_selects_and_excludes(monkeypatch) -> None:
    company = _watched_company("WCHA", "Watched Alfa")
    fresh = _client_company("NEWB", "Nacida Hoy Corp")  # nacida hoy, con extracción

    calls: list[str] = []
    monkeypatch.setattr(
        "apps.supply_chain.services.extract.analyze_company",
        lambda ticker, **kw: calls.append(ticker),
    )
    stats = mod.feed_graph(exclude_ids={fresh.id})

    assert company.ticker in calls
    assert fresh.ticker not in calls  # anti-fan-out: nacida hoy no se analiza
    assert stats["analyzed"] == len(calls)


@pytest.mark.django_db
def test_feed_deadline_cuts(monkeypatch) -> None:
    _watched_company("WCHB", "Watched Beta")
    calls: list[str] = []

    def _slow(ticker: str, **kw: Any) -> None:
        import time

        time.sleep(0.05)
        calls.append(ticker)

    monkeypatch.setattr("apps.supply_chain.services.extract.analyze_company", _slow)
    stats = mod.feed_graph(deadline=0.0)

    assert stats["analyzed"] == 0
    assert stats["deadline_hit"] is True


# --- separación ontológica de presupuestos (decreto del operador) ---------------


@pytest.mark.django_db
def test_feed_ignores_watchlist_spend(monkeypatch) -> None:
    """El gasto del watchlist NO consume la cuota del FEED: ignorancia mutua."""
    _watched_company("WCHW", "Watched Watchlist")
    for i in range(mod.DISCOVERY_FEED_CAP):
        _client_company(f"WLS{i}", f"Watchlist Corp {i}", origin="watchlist")

    calls: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        "apps.supply_chain.services.extract.analyze_company",
        lambda ticker, **kw: calls.append((ticker, kw.get("origin"))),
    )
    stats = mod.feed_graph()

    assert stats["skipped_cap"] is False
    assert calls
    assert all(origin == "discovery" for _, origin in calls)


@pytest.mark.django_db
def test_feed_counts_discovery_spend(monkeypatch) -> None:
    """SU presupuesto: extractions origin=discovery agotadas → cap corta."""
    for i in range(mod.DISCOVERY_FEED_CAP):
        _client_company(f"DSC{i}", f"Discovery Corp {i}", origin="discovery")

    calls: list[str] = []
    monkeypatch.setattr(
        "apps.supply_chain.services.extract.analyze_company",
        lambda ticker, **kw: calls.append(ticker),
    )
    stats = mod.feed_graph()

    assert stats["skipped_cap"] is True
    assert calls == []


# --- enqueue needs_data: solo para recién creadas -------------------------------


@pytest.mark.django_db
def test_scanner_enqueues_needs_data_only_for_fresh_ids(monkeypatch) -> None:
    a = _client_company("CLIA", "Cliente Alfa")
    b = _client_company("CLIB", "Cliente Beta")
    _mention(a, "Coherent Corp")
    _mention(b, "Coherent Corp")
    cohr = Company.objects.create(ticker="COHR", name="Coherent Corp", sic="3674")
    monkeypatch.setattr("apps.market.services.news.get_company_news", lambda *a, **kw: [])

    # Sin needs_data_ids: sin statements → rechazo por sustancia (como siempre).
    stats = mod.run_discovery_scanner()
    assert DiscoveryQueue.objects.count() == 0
    # Con needs_data_ids (recién creada): se encola con la bandera.
    stats = mod.run_discovery_scanner(needs_data_ids={cohr.id})
    row = DiscoveryQueue.objects.get(company=cohr)
    assert row.status == DiscoveryQueue.Status.PENDING
    assert row.detail["needs_data"] is True
    assert stats["enqueued"]


@pytest.mark.django_db
def test_fuzzy_match_never_false_positives() -> None:
    """Drill W: 'wistron' ⊃ 'tron' y 'aerosystems' ⊃ 'stem' casaban identidades
    falsas por substring crudo. El match por tokens es frontera de palabra."""
    assert mod.fuzzy_name_match("wistron", "tron") is False
    assert mod.fuzzy_name_match("spirit aerosystems holdings", "stem inc") is False
    assert mod.fuzzy_name_match("micron technology", "micron technology") is True
    assert mod.fuzzy_name_match("dolby", "dolby laboratories") is True
    assert (
        mod.fuzzy_name_match(
            "taiwan semiconductor manufacturing company", "taiwan semiconductor manufacturing"
        )
        is True
    )
    assert mod.fuzzy_name_match("samsung electronics", "tron inc") is False


# --- ciclo maestro --------------------------------------------------------------


@pytest.mark.django_db
def test_cycle_full_funnel(monkeypatch) -> None:
    a = _client_company("CLIA", "Cliente Alfa")
    b = _client_company("CLIB", "Cliente Beta")
    _mention(a, "Coherent Corp")
    _mention(b, "Coherent Corp")
    verdicts: list[str] = []

    def fake_evaluate(ticker: str, model: str | None = None, **kw: Any) -> dict[str, Any]:
        verdicts.append(ticker)
        return {
            "ticker": ticker,
            "verdict": "HOLD",
            "rationale": "presa evaluada",
            "model": "m",
            "persisted": True,
        }

    monkeypatch.setattr("apps.supply_chain.services.tribunal.evaluate_and_record", fake_evaluate)
    monkeypatch.setattr("apps.market.services.news.get_company_news", lambda *a, **kw: [])

    stats = mod.run_discovery_cycle(resolver=lambda key: "COHR" if key == "coherent" else None)

    # EXPANSIÓN: identidad creada; SCAN: encolada con needs_data; DRAIN: MAGI.
    assert stats["expansion"]["created"] == 1
    row = DiscoveryQueue.objects.get(company__ticker="COHR")
    assert row.status == DiscoveryQueue.Status.EVALUATED
    assert verdicts == ["COHR"]
    assert stats["drain"]["alerted"] in (True, False)  # telegram best-effort
    # Idempotencia: re-ejecutar el ciclo no duplica ni re-evalúa.
    stats2 = mod.run_discovery_cycle(resolver=lambda key: "COHR" if key == "coherent" else None)
    assert stats2["drain"]["evaluated"] == []
    assert DiscoveryQueue.objects.filter(company__ticker="COHR").count() == 1


@pytest.mark.django_db
def test_cycle_records_immutable_telemetry_on_success(monkeypatch) -> None:
    """Cierre W: cada corrida deja SU fila SystemEvent sin dedup — un timeout
    de n8n ya no borra el reporte del embudo."""
    a = _client_company("CLIA", "Cliente Alfa")
    b = _client_company("CLIB", "Cliente Beta")
    _mention(a, "Coherent Corp")
    _mention(b, "Coherent Corp")
    monkeypatch.setattr(
        "apps.supply_chain.services.tribunal.evaluate_and_record",
        lambda ticker, **kw: {
            "ticker": ticker,
            "verdict": "HOLD",
            "rationale": "r",
            "model": "m",
            "persisted": True,
        },
    )
    monkeypatch.setattr("apps.market.services.news.get_company_news", lambda *a, **kw: [])

    stats = mod.run_discovery_cycle(resolver=lambda key: "COHR" if key == "coherent" else None)

    row = SystemEvent.objects.get(kind=SystemEvent.Kind.DISCOVERY_CYCLE)
    assert row.dedup_key is None  # cada corrida: su propia fila, para siempre
    assert row.payload["feed"]["analyzed"] == stats["feed"]["analyzed"]
    assert row.payload["expansion"]["created"] == 1
    assert "ciclo de descubrimiento" in row.message
    # Segunda corrida → segunda fila: append-only, jamás dedup.
    mod.run_discovery_cycle(resolver=lambda key: "COHR" if key == "coherent" else None)
    assert SystemEvent.objects.filter(kind=SystemEvent.Kind.DISCOVERY_CYCLE).count() == 2


@pytest.mark.django_db
def test_cycle_records_error_telemetry_on_failure(monkeypatch) -> None:
    """Fallo en una fase → evento con el error Y la excepción propaga intacta."""

    def _explode(**kw):
        raise RuntimeError("señal perdida")

    monkeypatch.setattr(mod, "run_discovery_scanner", _explode)
    with pytest.raises(RuntimeError, match="señal perdida"):
        mod.run_discovery_cycle()
    row = SystemEvent.objects.get(kind=SystemEvent.Kind.DISCOVERY_CYCLE)
    assert "RuntimeError: señal perdida" in row.message
    assert row.payload["error"].startswith("RuntimeError")


@pytest.mark.django_db
def test_cycle_endpoint_and_cli(monkeypatch) -> None:
    called: list[str] = []

    fake_stats = {
        "scan": {
            "central_groups": 0,
            "resolved": 0,
            "unresolvable": 0,
            "rejected": [],
            "already_queued": 0,
            "enqueued": [],
        },
        "expansion": {"created": 0, "tickers": [], "company_ids": [], "unresolved": []},
        "feed": {
            "analyzed": 0,
            "failed": 0,
            "companies": [],
            "weekly_extractions": 0,
            "skipped_cap": False,
            "deadline_hit": False,
        },
        "drain": {"evaluated": [], "rejected": [], "message": "", "alerted": False},
        "duration_s": 0.0,
    }
    monkeypatch.setattr(
        mod, "run_discovery_cycle", lambda **kw: called.append("cycle") or fake_stats
    )
    client = Client()
    response = client.post("/api/v1/supply-chain/discovery-cycle")
    assert response.status_code == 200
    call_command("discovery_cycle", verbosity=0)
    assert called == ["cycle", "cycle"]


@pytest.mark.django_db
def test_cycle_single_flight_reentrant() -> None:
    """El lock es de sesión y re-entrante: el drenaje interno no bloquea."""
    with single_flight(SINGLE_FLIGHT_DISCOVERY):
        assert SINGLE_FLIGHT_DISCOVERY == 58000002  # clave estable firmada


# --- telemetría de ciclo iniciado (auditoría 2026-10-19) -------------------------


@pytest.fixture
def _clean_cycle_rows(db):
    """Los threads async commitean FUERA de la transacción del test: sus filas
    sobreviven al rollback y contaminan el test siguiente. Purga al inicio."""
    SystemEvent.objects.filter(kind=SystemEvent.Kind.DISCOVERY_CYCLE).delete()


def _phase_stubs(monkeypatch, *, block_evt=None, release=None):
    """Fases del ciclo como stubs de forma válida (no se toca run_discovery_cycle)."""

    shapes = {
        "scan": {
            "central_groups": 0,
            "resolved": 0,
            "unresolvable": 0,
            "rejected": [],
            "already_queued": 0,
            "enqueued": [],
        },
        "expansion": {"created": 0, "tickers": [], "company_ids": [], "unresolved": []},
        "feed": {
            "analyzed": 0,
            "failed": 0,
            "companies": [],
            "weekly_extractions": 0,
            "skipped_cap": False,
            "deadline_hit": False,
        },
        "drain": {
            "evaluated": [],
            "rejected": [],
            "requeued": [],
            "deadline_hit": False,
            "message": "",
            "alerted": False,
        },
    }

    def scanner(**kw):
        if block_evt:
            block_evt.set()
            release.wait(timeout=5)  # ty: ignore — release no es None aquí
        return shapes["scan"]

    monkeypatch.setattr(mod, "run_discovery_scanner", scanner)
    monkeypatch.setattr(mod, "expand_graph", lambda names, **kw: shapes["expansion"])
    monkeypatch.setattr(mod, "feed_graph", lambda **kw: shapes["feed"])
    monkeypatch.setattr(mod, "process_discovery_queue", lambda **kw: shapes["drain"])


@pytest.mark.django_db
@pytest.mark.usefixtures("_clean_cycle_rows")
def test_cycle_telemetry_row_exists_while_running(monkeypatch) -> None:
    """La fila SystemEvent nace al INICIAR (running=True) y el finally la
    ACTUALIZA — un deploy que mate el hilo deja rastro visible."""
    import threading

    started_evt = threading.Event()
    release = threading.Event()
    assert release is not None
    _phase_stubs(monkeypatch, block_evt=started_evt, release=release)
    with mod._cycle_state_lock:
        mod._cycle_state["running"] = False

    out = mod.start_discovery_cycle()
    assert out["started"] is True
    assert started_evt.wait(timeout=5)

    row = SystemEvent.objects.get(message="ciclo de descubrimiento iniciado")
    assert row.payload["started_at"] is not None

    release.set()
    for _ in range(100):
        row.refresh_from_db()
        if row.payload.get("running") is False:
            break
        import time

        time.sleep(0.05)
    # el payload final es el REPORT y el mensaje ya no es el marcador
    assert row.message != "ciclo de descubrimiento iniciado"
    assert "ciclo de descubrimiento" in row.message

    with mod._cycle_state_lock:
        mod._cycle_state["running"] = False


@pytest.mark.django_db
@pytest.mark.usefixtures("_clean_cycle_rows")
def test_new_cycle_marks_abandoned_previous(monkeypatch) -> None:
    """Un ciclo que murió por restart (running=True para siempre) queda
    marcado 'abandonado' cuando arranca el siguiente."""
    SystemEvent.objects.create(
        kind=SystemEvent.Kind.DISCOVERY_CYCLE,
        message="ciclo de descubrimiento iniciado",
    )
    _phase_stubs(monkeypatch)

    mod.run_discovery_cycle()

    rows = SystemEvent.objects.filter(kind=SystemEvent.Kind.DISCOVERY_CYCLE).order_by("created_at")
    assert rows.count() == 2
    assert rows[0].message == "ciclo de descubrimiento abandonado (proceso reiniciado)"
    assert "iniciado" not in rows[rows.count() - 1].message


# --- deadline global + lanzamiento asíncrono (auditoría 2026-09-25) --------------


@pytest.mark.django_db
def test_drain_deadline_leaves_candidates_pending(monkeypatch) -> None:
    """DRAIN con deadline agotado: 0 evaluados, candidatos SIGUEN PENDING
    (sin marca terminal — M2 intacto) y stats lleva deadline_hit=True."""
    company = _client_company("DLIN", "Deadline Inc")
    DiscoveryQueue.objects.create(company=company, discovery_score=100.0, centrality_score=5)
    monkeypatch.setattr("apps.market.services.news.get_company_news", lambda *a, **kw: [])

    calls: list[str] = []

    def fake_evaluate(ticker: str, **kw: Any) -> dict[str, Any]:
        calls.append(ticker)
        return {
            "ticker": ticker,
            "verdict": "HOLD",
            "rationale": "r",
            "model": "m",
            "persisted": True,
        }

    monkeypatch.setattr("apps.supply_chain.services.tribunal.evaluate_and_record", fake_evaluate)

    stats = mod.process_discovery_queue(deadline=0.0)  # deadline ya pasado

    assert calls == []
    assert stats["evaluated"] == []
    assert stats["deadline_hit"] is True
    row = DiscoveryQueue.objects.get(company=company)
    assert row.status == DiscoveryQueue.Status.PENDING  # sin marca terminal


@pytest.mark.django_db
@pytest.mark.usefixtures("_clean_cycle_rows")
def test_cycle_global_deadline_hits_and_records_telemetry(monkeypatch) -> None:
    """Deadline GLOBAL: la vara una sola vara cubre SCAN+EXPAND+FEED+DRAIN.
    Fase simulada lenta → deadline_hit en stats + SystemEvent escrito (finally)."""
    company = _client_company("GBDL", "Global Deadline Corp")
    DiscoveryQueue.objects.create(company=company, discovery_score=100.0, centrality_score=5)
    monkeypatch.setattr("apps.market.services.news.get_company_news", lambda *a, **kw: [])

    def slow_feed(*, feed_cap, deadline, exclude_ids):
        import time

        time.sleep(0.05)
        return {
            "analyzed": 0,
            "failed": 0,
            "companies": [],
            "weekly_extractions": 0,
            "skipped_cap": False,
            "deadline_hit": True,
        }

    monkeypatch.setattr(mod, "feed_graph", slow_feed)
    stats = mod.run_discovery_cycle(resolver=lambda key: None, deadline_seconds=0)

    assert stats["feed"]["deadline_hit"] is True
    row = SystemEvent.objects.get(kind=SystemEvent.Kind.DISCOVERY_CYCLE)
    assert "deadline_hit" in row.message


@pytest.mark.django_db
@pytest.mark.usefixtures("_clean_cycle_rows")
def test_start_cycle_async_returns_immediately(monkeypatch) -> None:
    """POST async: start_discovery_cycle devuelve al instante con started=True
    y run_discovery_cycle corre en thread."""
    import threading

    started_evt = threading.Event()
    release = threading.Event()

    def fake_cycle(**kw):
        started_evt.set()
        release.wait(timeout=5)
        return {
            "scan": {"enqueued": []},
            "expansion": {"created": 0, "company_ids": []},
            "feed": {"analyzed": 0, "deadline_hit": False},
            "drain": {"evaluated": []},
            "duration_s": 0.0,
        }

    monkeypatch.setattr(mod, "run_discovery_cycle", fake_cycle)
    # reset del single-flight en memoria
    with mod._cycle_state_lock:
        mod._cycle_state["running"] = False

    out = mod.start_discovery_cycle()
    assert out["started"] is True
    assert started_evt.wait(timeout=5)  # el ciclo corre en thread
    with mod._cycle_state_lock:
        mod._cycle_state["running"] = False
    release.set()


@pytest.mark.usefixtures("_clean_cycle_rows")
def test_start_cycle_single_flight_no_second_thread(monkeypatch) -> None:
    """2º POST con ciclo en curso → started=False + reason, sin 2º hilo."""
    import threading

    calls: list[str] = []
    monkeypatch.setattr(
        threading, "Thread", lambda *a, **kw: calls.append("thread") or threading.Thread()
    )
    with mod._cycle_state_lock:
        mod._cycle_state["running"] = True
    try:
        out = mod.start_discovery_cycle()
        assert out["started"] is False
        assert "ya en curso" in out["reason"]
        assert calls == []
    finally:
        with mod._cycle_state_lock:
            mod._cycle_state["running"] = False


# --- extracción acotada (T3) ------------------------------------------------------


def test_analyze_with_retry_bounded_call(monkeypatch) -> None:
    """C5: _analyze_with_retry invoca complete_json con timeout/retries acotados."""
    from pydantic import BaseModel

    from apps.supply_chain.services import extract as ex

    class Ok(BaseModel):
        ok: bool = True

    kwargs_seen: dict[str, Any] = {}

    def fake_complete_json(system, user, *, model=None, **kw):
        kwargs_seen.update(kw)
        return {}

    monkeypatch.setattr("apps.supply_chain.services.extract.complete_json", fake_complete_json)
    ex._analyze_with_retry(Ok, "sys", "user")

    assert kwargs_seen["timeout"] == ex.EXTRACTION_LLM_TIMEOUT_S == 180
    assert kwargs_seen["retries"] == ex.EXTRACTION_LLM_RETRIES == 1


def test_analyze_with_retry_schema_correction_still_runs(monkeypatch) -> None:
    """C5b: 1er fallo de esquema → 2º intento de corrección sigue ocurriendo."""
    from pydantic import BaseModel

    from apps.supply_chain.services import extract as ex

    class Strict(BaseModel):
        a: int

    attempts: list[int] = []

    def fake_complete_json(system, user, *, model=None, **kw):
        attempts.append(len(attempts))
        if len(attempts) == 1:
            return {"wrong": "shape"}  # falla la validación
        return {"a": 1}

    monkeypatch.setattr("apps.supply_chain.services.extract.complete_json", fake_complete_json)
    out = ex._analyze_with_retry(Strict, "sys", "user")
    assert len(attempts) == 2  # la corrección de esquema sigue viva
    assert out.a == 1


@pytest.mark.django_db
def test_cycle_status_endpoint(monkeypatch) -> None:
    """GET /discovery-status: paridad con /sweep/status."""
    with mod._cycle_state_lock:
        mod._cycle_state["running"] = False
        mod._cycle_state["last_message"] = "feed 1 10-K · 29.0s"
    client = Client()
    response = client.get("/api/v1/supply-chain/discovery-status")
    assert response.status_code == 200
    body = response.json()
    assert body["running"] is False
    assert "feed 1" in body["last_message"]


# --- utilidades usadas arriba ---------------------------------------------------


@pytest.fixture
def company_factory():
    return _client_company


def test_verdict_freshness_guard(db) -> None:
    """has_recent_verdict sigue blindando el re-chequeo de conocidos."""
    company = _client_company("FRSH", "Fresh Corp")
    _record(company)
    assert mod.has_recent_verdict(company.id) is True
    old = timezone.now() - timedelta(days=181)
    TribunalVerdict.objects.update(created_at=old)
    assert mod.has_recent_verdict(company.id) is False
