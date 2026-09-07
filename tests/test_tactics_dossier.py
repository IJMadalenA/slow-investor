"""Tests del dossier táctico (Fase T): servicios por-ticker, endpoints y pantallas."""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.test import Client
from django.test.utils import override_settings

from apps.core.models import SystemEvent
from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.supply_chain.services.tribunal import TribunalResult
from apps.supply_chain.services.verdict_store import record_verdict
from apps.tactics.models import TradeBlueprint
from apps.tactics.services import blueprint as mod

D = Decimal


# --- fixtures (patrón test_tactics_blueprint) --------------------------------


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="TACT", sic="3571")


@pytest.fixture
def outcome(company: Company) -> VerdictOutcome:
    record_verdict(
        TribunalResult(
            ticker="TACT",
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="BUY",
            rationale="sentencia",
            model="test-model",
        ),
        source="hunt",
    )
    verdict = TribunalVerdict.objects.get(company=company)
    return VerdictOutcome.objects.create(verdict=verdict, thesis_state="VIGENTE")


@pytest.fixture
def prices(company: Company) -> None:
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


@pytest.fixture
def fair_value_ok(monkeypatch):
    monkeypatch.setattr(mod, "fair_value_fn", lambda _ticker: {"fair_price": D("200.00")})


@pytest.fixture(autouse=True)
def nominal_equity(settings):
    settings.TACTICAL_NOMINAL_EQUITY = 100_000


@pytest.fixture
def admin_client(client: Client, admin_user, db) -> Client:
    client.force_login(admin_user)
    return client


# --- T-1: ensure_blueprint / last_abort_reason --------------------------------


def test_ensure_blueprint_generates_and_returns_existing(
    outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    bp = mod.ensure_blueprint("tact")
    assert bp is not None
    assert bp.status == TradeBlueprint.Status.RESTING  # la ley nueva nace en reposo
    again = mod.ensure_blueprint("TACT")
    assert again is not None
    assert again.pk == bp.pk


def test_ensure_blueprint_creates_missing_outcome_same_day(
    company: Company, prices, fair_value_ok
) -> None:
    """U-3: EVALUAR → Blueprint sin esperar al cron de las 10:00.

    Veredicto BUY sin outcome (gap de cadencia): ensure_blueprint lo crea
    idempotente (nace VIGENTE) y genera la póliza en la misma llamada.
    """
    from apps.supply_chain.services.verdict_store import record_verdict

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
        source="evaluate",
    )
    assert VerdictOutcome.objects.count() == 0  # sin outcome: caso TSM real
    bp = mod.ensure_blueprint("tact")
    assert bp is not None
    assert VerdictOutcome.objects.count() == 1
    row = VerdictOutcome.objects.first()
    assert row is not None
    assert row.thesis_state == "VIGENTE"
    # Idempotencia: segunda llamada devuelve la misma póliza sin duplicar.
    again = mod.ensure_blueprint("TACT")
    assert again is not None
    assert again.pk == bp.pk
    assert VerdictOutcome.objects.count() == 1


def test_ensure_blueprint_respects_terminal_outcome(
    company: Company, outcome: VerdictOutcome
) -> None:
    """U-3: un outcome terminal (CUMPLIDA) jamás se reabre ni se duplica."""
    outcome.thesis_state = "CUMPLIDA"
    outcome.save(update_fields=["thesis_state"])
    with pytest.raises(mod.BlueprintError, match="sin veredicto de compra"):
        mod.ensure_blueprint("TACT")
    assert VerdictOutcome.objects.count() == 1


def test_ensure_blueprint_unknown_ticker_raises(db) -> None:
    with pytest.raises(mod.BlueprintError, match="no ingerido"):
        mod.ensure_blueprint("ZZZZ")


def test_ensure_blueprint_without_buy_verdict_raises(company: Company) -> None:
    with pytest.raises(mod.BlueprintError, match="sin veredicto de compra"):
        mod.ensure_blueprint("TACT")


def test_ensure_blueprint_returns_none_and_reason_on_abort(outcome: VerdictOutcome, prices) -> None:
    # Sin fair_value stubbed → el sizing aborta por "sin ancla fundamental".
    assert mod.ensure_blueprint("TACT") is None
    reason = mod.last_abort_reason("tact")
    assert reason is not None
    assert "sin ancla fundamental" in reason


# --- T-2: endpoints -----------------------------------------------------------


@override_settings(TACTICAL_NOMINAL_EQUITY=100_000)
def test_endpoint_trade_blueprint_happy_path(
    admin_client: Client, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    r = admin_client.post("/api/v1/companies/tact/trade-blueprint")
    assert r.status_code == 200
    body = r.json()
    assert body["ticker"] == "TACT"
    assert body["status"] == "RESTING"
    assert body["sl_price"] < body["entry_price"] < body["tp_price"]


def test_endpoint_trade_blueprint_409_with_reason(
    admin_client: Client, outcome: VerdictOutcome, prices
) -> None:
    r = admin_client.post("/api/v1/companies/TACT/trade-blueprint")
    assert r.status_code == 409
    assert "sin ancla fundamental" in r.json()["detail"]


def test_endpoint_recalc_anchor_404_unknown(admin_client: Client, db) -> None:
    assert admin_client.post("/api/v1/companies/ZZZZ/recalc-anchor").status_code == 404


def test_endpoint_recalc_anchor_409_sin_estados(
    admin_client: Client, company: Company, monkeypatch
) -> None:
    from apps.fundamentals.services import intrinsic as intrinsic_svc

    monkeypatch.setattr(intrinsic_svc, "recalc_anchor", lambda _t: None)
    r = admin_client.post("/api/v1/companies/TACT/recalc-anchor")
    assert r.status_code == 409
    assert "sin estados" in r.json()["detail"]


# --- T-3/T-4: pantallas y botones ---------------------------------------------


def test_polizas_view_lists_and_links(
    admin_client: Client, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    mod.ensure_blueprint("TACT")
    r = admin_client.get("/admin/polizas/")
    assert r.status_code == 200
    content = r.content.decode()
    assert "TACT" in content
    assert "/admin/tactica/empresa/TACT/" in content
    assert "CALOR" in content
    # Fase N-Deep: mercado y brecha vs entrada visibles en el libro
    assert "Mercado" in content
    assert "Brecha" in content
    # TACT cierra a 106.00 (fixture prices): el LIMIT de RESTING queda debajo
    # -> brecha negativa renderizada
    assert "%" in content


@pytest.mark.django_db
def test_tactica_anchor_human_money_and_kpis(
    admin_client: Client, db, outcome: VerdictOutcome, prices
) -> None:
    """v2.1: ancla con flotantes XBRL crudos → formato humano; fila KPI presente."""
    from datetime import date as d

    from apps.fundamentals.models import ValuationFact

    company = outcome.verdict.company
    ValuationFact.objects.create(
        company=company,
        period_end=d(2026, 8, 31),
        currency="USD",
        source="test",
        fcf=D("-47218000000.0000"),
        net_debt=D("-164259000000.0000"),
        dcf_value=None,
        graham_value=D("655.4931"),
        fair_value=D("655.4931"),
        model_used="graham",
    )

    r = admin_client.get("/admin/tactica/empresa/TACT/")
    assert r.status_code == 200
    content = r.content.decode()
    # flotantes crudos fuera; formato humano dentro
    assert "-47218000000.0000" not in content
    assert "-$47.22B" in content
    assert "-$164.26B" in content
    # fila KPI conciliada
    assert "UPSIDE VS ANCLA" in content
    assert "CALOR" in content
    assert "TECHO" in content
    # fecha del ancla en ISO, no locale inglés
    assert "2026-08-31" in content


@pytest.mark.django_db
def test_polizas_view_abort_audit_and_vivas(
    admin_client: Client, db, prices, fair_value_ok
) -> None:
    """v2: KPI VIVAS y auditoría de ABORTS — por qué el libro está vacío."""
    from apps.core.models import SystemEvent
    from apps.filings.models import Company

    company = Company.objects.create(ticker="ABRT", name="Abort Corp", exchange="NASDAQ")
    SystemEvent.objects.create(
        kind=SystemEvent.Kind.TACTICS,
        company=company,
        dedup_key="TACTICS:ABRT:ABORT:abc123",
        message="ABRT: falta de margen de seguridad: TP técnico 42.40 supera fair value 28.51",
    )

    r = admin_client.get("/admin/polizas/")
    assert r.status_code == 200
    content = r.content.decode()
    assert r.context["vivas_n"] == 0
    assert r.context["abort_n"] == 1
    assert "ABORTS — POR QUÉ NO HAY PÓLIZA" in content
    assert "falta de margen de seguridad: TP técnico 42.40 supera fair value 28.51" in content
    assert "Libro vacío — la protección del capital abortó" in content
    assert "CAP 200" in content


def test_tactica_view_with_blueprint(
    admin_client: Client, outcome: VerdictOutcome, prices, fair_value_ok
) -> None:
    mod.ensure_blueprint("TACT")
    r = admin_client.get("/admin/tactica/empresa/tact/")
    assert r.status_code == 200
    content = r.content.decode()
    assert "PÓLIZA DE RIESGO" in content
    assert "ESPECIFICACIÓN OCO" in content
    assert "entry_leg" in content
    assert "GENERADA" in content or "OPERATIVA" in content


def test_tactica_view_shows_abort_reason_not_silence(
    admin_client: Client, outcome: VerdictOutcome, prices
) -> None:
    mod.ensure_blueprint("TACT")  # aborta: sin ancla
    r = admin_client.get("/admin/tactica/empresa/TACT/")
    content = r.content.decode()
    assert "ERROR //" in content
    assert "sin ancla fundamental" in content


def test_tactica_view_warns_when_price_over_anchor(
    admin_client: Client, company: Company, outcome: VerdictOutcome, monkeypatch
) -> None:
    """Caso DT: veredicto BUY, sin póliza, ancla bajo el precio → WARNING grande."""
    from apps.fundamentals.models import ValuationFact

    ValuationFact.objects.create(
        company=company,
        period_end="2026-03-31",
        model_used="graham",
        fair_value=D("7.0381"),
        dcf_value=D("28.3265"),
        eps_diluted=D("0.54"),
        fcf=D("529677000"),
    )
    DailyPrice.objects.create(
        company=company,
        trade_date="2026-08-28",
        open=53,
        high=54,
        low=52,
        close=D("53.67"),
        volume=1000,
    )
    r = admin_client.get("/admin/tactica/empresa/DT".replace("DT", "TACT") + "/")
    content = r.content.decode()
    assert "WARNING //" in content
    assert "PRECIO SOBRE EL ANCLA" in content
    assert "empresa correcta, precio incorrecto" in content


def test_tactica_view_error_without_verdict(admin_client: Client, company: Company) -> None:
    r = admin_client.get("/admin/tactica/empresa/TACT/")
    content = r.content.decode()
    assert "ERROR //" in content
    assert "sin veredicto de compra" in content


def test_tactica_recalc_action_redirects_with_message(
    admin_client: Client, company: Company, monkeypatch
) -> None:
    from apps.fundamentals.services import intrinsic as intrinsic_svc

    fact = type("F", (), {"fair_value": D("28.33"), "model_used": "dcf"})()
    monkeypatch.setattr(intrinsic_svc, "recalc_anchor", lambda _t: fact)
    r = admin_client.post("/admin/tactica/empresa/TACT/recalcular/")
    assert r.status_code == 302
    assert r["Location"] == "/admin/tactica/empresa/TACT/"


def test_tactica_generate_action_surfaces_abort(
    admin_client: Client, outcome: VerdictOutcome, prices
) -> None:
    r = admin_client.post("/admin/tactica/empresa/TACT/generar/")
    assert r.status_code == 302
    assert r["Location"] == "/admin/tactica/empresa/TACT/"


def test_evaluate_verdict_cell_links_blueprint_for_buy(
    client: Client, db, admin_user, monkeypatch
) -> None:
    fake = {
        "ticker": "MAGI",
        "company_name": "Magi",
        "verdict": "BUY",
        "rationale": "r",
        "model": "m",
        "estimated_cost": 0.001,
        "modules": [],
        "duration_ms": 5,
    }
    monkeypatch.setattr("config.admin_views.evaluate_now", staticmethod(lambda t, model=None: fake))
    client.force_login(admin_user)
    content = client.post("/admin/evaluate/", {"ticker": "magi"}).content.decode()
    assert "/admin/tactica/empresa/MAGI/" in content
    assert "BLUEPRINT" in content


def test_evaluate_verdict_cell_hides_blueprint_for_sell(
    client: Client, db, admin_user, monkeypatch
) -> None:
    fake = {
        "ticker": "MAGI",
        "company_name": "Magi",
        "verdict": "SELL",
        "rationale": "r",
        "model": "m",
        "estimated_cost": 0.001,
        "modules": [],
        "duration_ms": 5,
    }
    monkeypatch.setattr("config.admin_views.evaluate_now", staticmethod(lambda t, model=None: fake))
    client.force_login(admin_user)
    content = client.post("/admin/evaluate/", {"ticker": "magi"}).content.decode()
    assert "/admin/tactica/empresa/MAGI/" not in content


def test_panorama_links_tactica(admin_client: Client, company: Company) -> None:
    content = admin_client.get(f"/admin/panorama/empresa/{company.ticker}/").content.decode()
    assert "/admin/tactica/empresa/TACT/" in content
    assert "TÁCTICA" in content


def test_index_panel_links_polizas(admin_client: Client, db) -> None:
    content = admin_client.get("/admin/").content.decode()
    assert "/admin/polizas/" in content


def test_sidebar_links_resolve(admin_client: Client, db) -> None:
    """Sidebar completa: pólizas y todos los changelists registrados responden 200."""
    from django.conf import settings

    sidebar = settings.UNFOLD["SIDEBAR"]["navigation"]
    links = [item["link"] for section in sidebar for item in section["items"]]
    assert "/admin/polizas/" in links
    assert len([link for link in links if "changelist" not in link]) >= 9
    for link in links:
        assert admin_client.get(link).status_code == 200, link


def test_blueprint_events_are_audited(outcome: VerdictOutcome, prices, fair_value_ok) -> None:
    mod.ensure_blueprint("TACT")
    assert SystemEvent.objects.filter(kind=SystemEvent.Kind.TACTICS).exists()
