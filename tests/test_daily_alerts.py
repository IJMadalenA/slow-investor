"""F54 — alertas diarias proactivas (ex-div de posiciones, ventanas de
resultados, BUY caducados). Vía única CLI/endpoint n8n."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone

from apps.core.services import daily_alerts as svc
from apps.supply_chain.services.tribunal import stale_buys


def _company(ticker: str):
    from apps.filings.models import Company

    return Company.objects.create(ticker=ticker, name=f"{ticker} Corp", sector="Tech")


def _verdict(company, verdict: str, days_ago: int):
    from apps.supply_chain.models import TribunalVerdict

    row = TribunalVerdict.objects.create(
        company=company, source="hunt", verdict=verdict, rationale="test"
    )
    # created_at es auto_now_add: la edad se fija post-creación
    TribunalVerdict.objects.filter(pk=row.pk).update(
        created_at=timezone.now() - timedelta(days=days_ago)
    )
    return row


def _events_stub(**overrides):
    base = {"dividends": [], "filings": []}
    base.update(overrides)
    return base


class TestStaleBuys:
    @pytest.mark.django_db
    def test_buy_over_threshold_flagged_with_age(self, db) -> None:
        c = _company("STALE")
        _verdict(c, "BUY", days_ago=45)
        buys = stale_buys(stale_days=30)
        assert len(buys) == 1
        assert buys[0]["ticker"] == "STALE"
        assert buys[0]["age_days"] == 45

    @pytest.mark.django_db
    def test_fresh_buy_not_flagged(self, db) -> None:
        _verdict(_company("FRESH"), "BUY", days_ago=5)
        assert stale_buys(stale_days=30) == []

    @pytest.mark.django_db
    def test_sell_never_flagged(self, db) -> None:
        # el lado de venta ya lo cubre el avisador de poseedores del semanal
        _verdict(_company("SELLR"), "SELL", days_ago=200)
        assert stale_buys(stale_days=30) == []

    @pytest.mark.django_db
    def test_only_latest_verdict_counts(self, db) -> None:
        # SELL antiguo + BUY reciente → no alerta; BUY antiguo + SELL reciente → tampoco
        replaced = _company("REPLC")
        _verdict(replaced, "SELL", days_ago=100)
        _verdict(replaced, "BUY", days_ago=3)
        other = _company("OTHR")
        _verdict(other, "BUY", days_ago=100)
        _verdict(other, "SPECULATIVE_BUY", days_ago=2)
        assert stale_buys(stale_days=30) == []

    @pytest.mark.django_db
    def test_sorted_by_age_desc(self, db) -> None:
        _verdict(_company("OLD1"), "BUY", days_ago=90)
        _verdict(_company("OLD2"), "BUY", days_ago=120)
        buys = stale_buys(stale_days=30)
        assert [b["ticker"] for b in buys] == ["OLD2", "OLD1"]


class TestBuildAndFormat:
    @pytest.mark.django_db
    def test_dividends_filtered_to_positions(self, db, monkeypatch) -> None:
        # ex-div de watchlist sin posición no es actionable → fuera
        monkeypatch.setattr(
            svc,
            "upcoming_events",
            lambda days_ahead: _events_stub(
                dividends=[
                    {"ticker": "HELD", "has_position": True, "estimated_ex_date": "2026-09-01"},
                    {"ticker": "WATCH", "has_position": False, "estimated_ex_date": "2026-09-01"},
                ]
            ),
        )
        payload = svc.build_daily_alerts()
        assert [d["ticker"] for d in payload["dividends"]] == ["HELD"]

    @pytest.mark.django_db
    def test_empty_sections_silent_message(self, db, monkeypatch) -> None:
        monkeypatch.setattr(svc, "upcoming_events", lambda days_ahead: _events_stub())
        payload = svc.build_daily_alerts()
        assert svc.daily_alerts_text(payload) == ""

    @pytest.mark.django_db
    def test_text_sections_rendered(self, db, monkeypatch) -> None:
        monkeypatch.setattr(
            svc,
            "upcoming_events",
            lambda days_ahead: _events_stub(
                dividends=[
                    {
                        "ticker": "HELD",
                        "has_position": True,
                        "estimated_ex_date": "2026-09-01",
                        "median_annual_gap_days": 91,
                    }
                ],
                filings=[
                    {
                        "ticker": "HELD",
                        "form_type": "10-K",
                        "expected_window_start": "2026-09-02",
                        "expected_window_end": "2026-10-02",
                    }
                ],
            ),
        )
        _verdict(_company("OLDBUY"), "BUY", days_ago=60)
        text = svc.daily_alerts_text(svc.build_daily_alerts())
        assert "📅 EX-DIV · HELD · est. 2026-09-01 · gap medio 91d" in text
        assert "📊 RESULTADOS · HELD 10-K · ventana 2026-09-02 → 2026-10-02" in text
        assert "♻️ RE-EVALUAR · OLDBUY · BUY hace 60d sin refresh" in text

    @pytest.mark.django_db
    def test_cap_lines_per_section(self, db, monkeypatch) -> None:
        dividends = [
            {"ticker": f"T{i}", "has_position": True, "estimated_ex_date": "2026-09-01"}
            for i in range(15)
        ]
        monkeypatch.setattr(
            svc, "upcoming_events", lambda days_ahead: _events_stub(dividends=dividends)
        )
        text = svc.daily_alerts_text(svc.build_daily_alerts())
        assert "…+5 más" in text
        assert "EX-DIV · T14" not in text  # el 15º queda fuera


class TestRun:
    @pytest.mark.django_db
    def test_run_sends_and_reports(self, db, monkeypatch) -> None:
        sent: list[str] = []
        monkeypatch.setattr(
            svc.alerts, "send_telegram_alert", lambda text: sent.append(text) or True
        )
        monkeypatch.setattr(
            svc,
            "upcoming_events",
            lambda days_ahead: _events_stub(
                dividends=[
                    {"ticker": "HELD", "has_position": True, "estimated_ex_date": "2026-09-01"}
                ]
            ),
        )
        result = svc.run_daily_alerts()
        assert result["alerted"] is True
        assert len(sent) == 1

    @pytest.mark.django_db
    def test_run_silent_when_empty(self, db, monkeypatch) -> None:
        sent: list[str] = []
        monkeypatch.setattr(
            svc.alerts, "send_telegram_alert", lambda text: sent.append(text) or True
        )
        monkeypatch.setattr(svc, "upcoming_events", lambda days_ahead: _events_stub())
        result = svc.run_daily_alerts()
        assert result["alerted"] is False
        assert sent == []  # sin contenido no se toca Telegram

    @pytest.mark.django_db
    def test_endpoint_post(self, client: Client, db, monkeypatch) -> None:
        monkeypatch.setattr(svc, "upcoming_events", lambda days_ahead: _events_stub())
        response = client.post("/api/v1/alerts/daily")
        assert response.status_code == 200
        body = response.json()
        assert body["message"] == ""
        assert body["alerted"] is False


@pytest.mark.django_db
def test_stale_buys_endpoint(client: Client) -> None:
    """F55.2: superficie REST para el workflow 09 — misma regla única."""
    _verdict(_company("OLDB"), "BUY", days_ago=45)
    _verdict(_company("NEWB"), "BUY", days_ago=3)

    response = client.get("/api/v1/tribunal/stale-buys")
    assert response.status_code == 200
    body = response.json()
    assert [r["ticker"] for r in body] == ["OLDB"]
    assert body[0]["age_days"] == 45

    assert client.get("/api/v1/tribunal/stale-buys?stale_days=0").status_code == 422


@pytest.mark.django_db
def test_tribunal_evaluate_endpoint(monkeypatch, client: Client) -> None:
    """F55.3: POST síncrono persiste con source='n8n'; ingesta rota → 422."""
    from types import SimpleNamespace

    from apps.core.services import pipeline as pipeline_mod
    from apps.filings.models import Company
    from apps.supply_chain.models import TribunalVerdict
    from apps.supply_chain.services import tribunal as tribunal_mod
    from apps.supply_chain.services import verdict_store

    company = Company.objects.create(ticker="OLDD", cik="0000000601")
    monkeypatch.setattr(pipeline_mod, "ensure_data", lambda ticker: [])
    monkeypatch.setattr(
        tribunal_mod,
        "run_tribunal",
        lambda t, model=None: SimpleNamespace(
            ticker=t.upper(),
            verdict="BUY",
            rationale="re-chequeo ok",
            model="grok-4-fast",
        ),
    )
    recorded = {}

    def fake_record(result, source):
        recorded["source"] = source
        return TribunalVerdict.objects.create(
            company=company,
            source=source,
            verdict=result.verdict,
            rationale=result.rationale,
            model=result.model,
        )

    monkeypatch.setattr(verdict_store, "record_verdict", fake_record)

    response = client.post(
        "/api/v1/tribunal/evaluate",
        data='{"ticker": "oldd"}',
        content_type="application/json",
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ticker"] == "OLDD"
    assert body["verdict"] == "BUY"
    assert body["persisted"] is True
    assert recorded["source"] == "n8n"


@pytest.mark.django_db
def test_tribunal_evaluate_422_on_failed_ingestion(monkeypatch, client: Client) -> None:
    from apps.core.services import pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod, "ensure_data", lambda ticker: ["prices: upstream down"])
    response = client.post(
        "/api/v1/tribunal/evaluate",
        data='{"ticker": "ROTA"}',
        content_type="application/json",
    )
    assert response.status_code == 422
    assert "ingesta incompleta" in response.json()["detail"]


@pytest.mark.django_db
def test_tribunal_evaluate_weekly_budget_only_for_n8n(monkeypatch, client: Client) -> None:
    """F55.3-bis: 429 al agotarse el presupuesto n8n semanal; manual sin tope."""
    from datetime import timedelta
    from types import SimpleNamespace

    from django.utils import timezone

    from apps.filings.models import Company
    from apps.supply_chain.models import TribunalVerdict
    from apps.supply_chain.services import tribunal as tribunal_mod
    from apps.supply_chain.services import verdict_store
    from apps.supply_chain.services.tribunal import (
        N8N_WEEKLY_BUDGET,
        evaluate_and_record,
    )

    company = Company.objects.create(ticker="BUXX", cik="0000000602")
    from apps.core.services import pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod, "ensure_data", lambda ticker: [])
    monkeypatch.setattr(
        tribunal_mod,
        "run_tribunal",
        lambda t, model=None: SimpleNamespace(
            ticker=t.upper(),
            verdict="BUY",
            rationale="r",
            model="m",
        ),
    )
    monkeypatch.setattr(
        verdict_store,
        "record_verdict",
        lambda result, source: SimpleNamespace(model=result.model, estimated_cost=None),
    )

    def seed(source: str, days_ago: int) -> None:
        # created_at es auto_now_add: la edad se fija post-creación.
        row = TribunalVerdict.objects.create(
            company=company, source=source, verdict="BUY", rationale="r", model="m"
        )
        TribunalVerdict.objects.filter(pk=row.pk).update(
            created_at=timezone.now() - timedelta(days=days_ago)
        )

    # 4 veredictos n8n en 7 días → el 5º aún entra.
    for d in range(4):
        seed("n8n", d)
    ok = client.post(
        "/api/v1/tribunal/evaluate", data='{"ticker": "buxx"}', content_type="application/json"
    )
    assert ok.status_code == 200

    # 5 en 7 días → 429 con mensaje de presupuesto.
    seed("n8n", 5)
    blocked = client.post(
        "/api/v1/tribunal/evaluate", data='{"ticker": "buxx"}', content_type="application/json"
    )
    assert blocked.status_code == 429
    assert "presupuesto" in blocked.json()["detail"]

    # Los de hace 8 días caen fuera de la ventana móvil.
    seed("n8n", 8)
    assert tribunal_mod.n8n_rechecks_last_week() == N8N_WEEKLY_BUDGET

    # El guard vive SOLO en el endpoint (source fijo 'n8n'): el service no
    # raciona — evaluaciones manuales y MCP quedan intocadas.
    out = evaluate_and_record("BUXX", source="evaluate")
    assert out["verdict"] == "BUY"
