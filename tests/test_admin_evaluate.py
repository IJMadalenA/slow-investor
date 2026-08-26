"""Tests de la vista Evaluar (F53.A): MAGI síncrono en el admin."""

from __future__ import annotations

import pytest
from django.test import Client


def test_evaluate_requires_login(client: Client, db) -> None:
    assert client.get("/admin/evaluate/").status_code == 302


def test_evaluate_get_shows_form_and_cost_hint(client: Client, db, admin_user) -> None:
    client.force_login(admin_user)
    content = client.get("/admin/evaluate/").content.decode()
    assert "Evaluar" in content
    assert "~$0.004" in content
    assert "INICIAR DELIBERACIÓN" in content
    assert "MEMORIA DEL TRIBUNAL" in content


@pytest.mark.django_db(transaction=False)
def test_evaluate_post_runs_magi_flow(client: Client, db, admin_user, monkeypatch) -> None:
    """POST con evaluador stubbed a nivel de vista: módulos + estampado."""
    fake_result = {
        "ticker": "MAGI",
        "company_name": "Magi Corp",
        "verdict": "BUY",
        "rationale": "la tesis aguanta",
        "model": "deepseek/deepseek-v4-flash",
        "estimated_cost": 0.0038,
        "modules": [
            {"codename": "MELCHIOR-1", "role": "QUANT ANALYST", "lines": ["Q1", "Q2"]},
            {"codename": "BALTHASAR-2", "role": "SUPPLY CHAIN", "lines": ["S1"]},
            {"codename": "CASPER-3", "role": "GEOPOLÍTICO", "lines": ["G1"]},
            {"codename": "MELCHIOR-4", "role": "ABOGADO DEL DIABLO", "lines": ["D1"]},
        ],
    }
    calls = {"n": 0}

    def fake_now(ticker: str, model: str | None = None):
        calls["n"] += 1
        return fake_result

    monkeypatch.setattr("config.admin_views.evaluate_now", staticmethod(fake_now))

    client.force_login(admin_user)
    response = client.post("/admin/evaluate/", {"ticker": "magi"})
    assert response.status_code == 200
    assert calls["n"] == 1

    content = response.content.decode()
    for codename in ("MELCHIOR-1", "BALTHASAR-2", "CASPER-3", "MELCHIOR-4"):
        assert codename in content
    assert "VEREDICTO FINAL DEL CIO" in content
    assert "BUY" in content
    assert "/admin/panorama/empresa/MAGI/" in content
    assert "$0.0038" in content


@pytest.mark.django_db
def test_evaluate_structural_block_renders_error_without_tribunal(
    client: Client, db, admin_user
) -> None:
    """Bloqueo estructural: mensaje terminal, cero red, cero Tribunal.

    Usa el flujo REAL — evaluate_now chequea blocked_reason() antes que nada,
    así que el seed del ledger basta y ningún stub hace falta.
    """
    from apps.filings.models import IngestionBlock

    IngestionBlock.objects.create(ticker="SPACX", reason="SEC_VACIO", detail="")

    client.force_login(admin_user)
    response = client.post("/admin/evaluate/", {"ticker": "SPACX"})
    assert response.status_code == 200

    content = response.content.decode()
    assert "ERR // DEFECTO ESTRUCTURAL" in content
    assert "RECHAZADO" in content


# --- Service evaluate_now: flujo real con LLM simulado ---


@pytest.mark.django_db
def test_evaluate_now_happy_path_maps_modules_and_persists(monkeypatch) -> None:
    from decimal import Decimal
    from types import SimpleNamespace

    from apps.core.services import evaluation
    from apps.filings.models import Company

    Company.objects.create(ticker="FLOW", cik="0000000512")

    monkeypatch.setattr(evaluation.pipeline, "ensure_data_detail", lambda ticker: ([], []))
    tribunal_calls = {"n": 0}

    def fake_run(ticker: str, model: str | None = None):
        tribunal_calls["n"] += 1
        return SimpleNamespace(
            quant="reporte-quant",
            supply="reporte-supply",
            geopolitical="reporte-geo",
            devil="objecion-diablo",
            verdict="BUY",
            rationale="tesis solida",
            model="grok-4-fast",
        )

    recorded = {}

    def fake_record(result, source: str):
        recorded["source"] = source
        recorded["result"] = result
        return SimpleNamespace(model="grok-4-fast", estimated_cost=Decimal("0.004"))

    monkeypatch.setattr(evaluation, "run_tribunal", fake_run)
    monkeypatch.setattr(evaluation.verdict_store, "record_verdict", fake_record)

    out = evaluation.evaluate_now("flow")

    assert tribunal_calls["n"] == 1
    assert recorded["source"] == "evaluate"
    assert recorded["result"].rationale == "tesis solida"

    assert out["ticker"] == "FLOW"
    assert out["verdict"] == "BUY"
    assert out["model"] == "grok-4-fast"
    assert out["estimated_cost"] == 0.004

    by_role = {m["role"]: m for m in out["modules"]}
    quant_body = "\n".join(by_role["QUANT ANALYST"]["lines"])
    assert "OBJETIVO:" in quant_body
    assert "FCF (último FY)" in quant_body
    assert len(by_role["SUPPLY CHAIN"]["lines"]) == 1
    assert by_role["ABOGADO DEL DIABLO"]["lines"] == ["objecion-diablo"]


@pytest.mark.django_db
def test_evaluate_now_structural_block_short_circuits(monkeypatch) -> None:
    from apps.core.services import evaluation
    from apps.filings.models import IngestionBlock

    IngestionBlock.objects.create(ticker="BLOK", reason="NOT_FOUND", detail="")
    monkeypatch.setattr(
        evaluation.pipeline,
        "ensure_data",
        lambda ticker: (_ for _ in ()).throw(AssertionError("no debe llegar a red")),
    )

    from apps.core.services.evaluation import StructuralBlockError

    with pytest.raises(StructuralBlockError):
        evaluation.evaluate_now("blok")


@pytest.mark.django_db
def test_evaluate_now_rddt_shape_survives_dead_dividend_provider(
    monkeypatch,
) -> None:
    """Regresión del caso real: RDDT sin dividendos (proveedor roto) evaluaba
    abortada. Ahora la deliberación completa y el aviso entra al módulo QUANT."""
    from types import SimpleNamespace

    from apps.core.services import evaluation
    from apps.filings.models import Company

    Company.objects.create(ticker="RDDT", cik="0000001714", name="Reddit Inc")

    def broken_dividends_pipeline(ticker: str):
        if ticker != "RDDT":
            raise AssertionError(f"ticker inesperado {ticker}")
        return [], ["dividends: fetch failed after 3 attempts (no bloqueante)"]

    monkeypatch.setattr(evaluation.pipeline, "ensure_data_detail", broken_dividends_pipeline)
    monkeypatch.setattr(
        evaluation,
        "run_tribunal",
        lambda ticker, model=None: SimpleNamespace(
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="SPECULATIVE_BUY",
            rationale="crecimiento puro",
            model="m",
        ),
    )
    monkeypatch.setattr(
        evaluation.verdict_store,
        "record_verdict",
        lambda result, source: SimpleNamespace(model=result.model, estimated_cost=None),
    )

    out = evaluation.evaluate_now("rddt")

    assert out["verdict"] == "SPECULATIVE_BUY"
    quant = "\n".join(out["modules"][0]["lines"])
    assert "WARN INGESTA: dividends:" in quant
    assert "Reddit Inc" in out["modules"][0]["lines"][0]
