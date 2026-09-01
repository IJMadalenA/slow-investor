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
    monkeypatch.setattr(
        "apps.supply_chain.services.tribunal.synthesize_conclusion",
        lambda *args: (
            "DECISION: BUY\nWHY: tesis solida\nKEY RISK: ejecucion\nINVALIDATION: caida ingresos"
        ),
    )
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

    def fake_record(result, source: str, duration_ms=None):
        recorded["source"] = source
        recorded["result"] = result
        return SimpleNamespace(
            model="grok-4-fast",
            estimated_cost=Decimal("0.004"),
            duration_ms=1200,
            pk="0123456789abcdef0123456789abcdef",
        )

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

    assert len(out["modules"]) == 3  # F53.A-bis: mapa MAGI 3x1

    by_role = {m["role"]: m for m in out["modules"]}
    quant_body = "\n".join(by_role["QUANT ANALYST"]["lines"])
    assert "OBJETIVO:" in quant_body
    assert "FCF (último FY)" in quant_body
    entorno_body = "\n".join(by_role["ENTORNO · SUPPLY + GEOPOLÍTICO"]["lines"])
    assert "reporte-supply" in entorno_body
    assert "--- GEO ---" in entorno_body
    decision_body = by_role["RESUMEN DE DECISIÓN"]["lines"]
    assert decision_body[0] == "DECISION: BUY"
    assert any("KEY RISK" in line for line in decision_body)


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
        "apps.supply_chain.services.tribunal.synthesize_conclusion",
        lambda *args: (
            "DECISION: SPECULATIVE_BUY\nWHY: crecimiento puro\n"
            "KEY RISK: lock-up\nINVALIDATION: DAU cae"
        ),
    )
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
        lambda result, source, duration_ms=None: SimpleNamespace(
            model=result.model,
            estimated_cost=None,
            duration_ms=duration_ms,
            pk="0123456789abcdef0123456789abcdef",
        ),
    )

    out = evaluation.evaluate_now("rddt")

    assert out["verdict"] == "SPECULATIVE_BUY"
    quant = "\n".join(out["modules"][0]["lines"])
    assert "WARN INGESTA: dividends:" in quant
    assert "Reddit Inc" in out["modules"][0]["lines"][0]


# --- F53.A-bis: nodo conclusión, replay y strip markdown ---


@pytest.mark.django_db
def test_evaluate_now_conclusion_failure_degrades_to_rationale(monkeypatch) -> None:
    """Si el nodo conclusión falla, la evaluación completa con rationale CIO."""
    from types import SimpleNamespace

    from apps.core.services import evaluation
    from apps.filings.models import Company

    Company.objects.create(ticker="DEGR", cik="0000000513")
    monkeypatch.setattr(evaluation.pipeline, "ensure_data_detail", lambda ticker: ([], []))
    monkeypatch.setattr(
        "apps.supply_chain.services.tribunal.synthesize_conclusion",
        lambda *args: (_ for _ in ()).throw(RuntimeError("LLM caído")),
    )
    monkeypatch.setattr(
        evaluation,
        "run_tribunal",
        lambda t, model=None: SimpleNamespace(
            quant="q",
            supply="s",
            geopolitical="g",
            devil="d",
            verdict="HOLD",
            rationale="esperar confirmación",
            model="m",
        ),
    )
    monkeypatch.setattr(
        evaluation.verdict_store,
        "record_verdict",
        lambda result, source, duration_ms=None: SimpleNamespace(
            model=result.model,
            estimated_cost=None,
            duration_ms=duration_ms,
            pk="0123456789abcdef0123456789abcdef",
        ),
    )

    out = evaluation.evaluate_now("degr")

    assert out["verdict"] == "HOLD"
    decision = "\n".join(out["modules"][2]["lines"])
    assert "FALLBACK" in decision
    assert "esperar confirmación" in decision


@pytest.mark.django_db
def test_replay_renders_historical_execution(client: Client, admin_user) -> None:
    """?verdict=<pk> re-muestra una ejecución desde TribunalVerdict (REPLAY)."""
    from apps.filings.models import Company
    from apps.supply_chain.models import TribunalVerdict

    company = Company.objects.create(ticker="OLDC", cik="0000000514")
    row = TribunalVerdict.objects.create(
        company=company,
        source="evaluate",
        verdict="BUY",
        rationale="veredicto histórico",
        supply_report="SUP-1\n**negrita sucia**\nSUP-2",
        geopolitical_report="GEO-1",
        conclusion="DECISION: BUY\nWHY: memoria OK",
        model="deepseek/deepseek-v4-flash",
        estimated_cost=0.0031,
    )
    client.force_login(admin_user)
    response = client.get(f"/admin/evaluate/?verdict={row.pk}")
    assert response.status_code == 200

    content = response.content.decode()
    assert "REPLAY" in content
    assert "OLDC" in content
    assert "BUY" in content
    assert "DECISION: BUY" in content
    assert "negrita sucia" in content  # markdown pelado en render terminal


@pytest.mark.django_db
def test_split_report_strips_markdown_noise() -> None:
    """El render de estética terminal no debe verse con ruido markdown."""
    from apps.core.services.evaluation import _split_report

    lines = _split_report("# Título\n## Sub\n**negrita** y `código`\n| a | b |\nlimpia")
    assert all(not line.startswith("#") for line in lines)
    assert "**negrita**" not in lines[1]
    assert "`código`" not in lines[1]
    assert lines[-1] == "limpia"


@pytest.mark.django_db
def test_evaluate_memory_table_v2(client: Client, db, admin_user) -> None:
    """Fase 61: memoria NERV con edad, outcome y doctrina de cabeceras."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.filings.models import Company
    from apps.supply_chain.models import TribunalVerdict, VerdictOutcome

    company = Company.objects.create(ticker="MEMT", name="Memory Test Corp")
    old = timezone.now() - timedelta(days=3)
    verdict = TribunalVerdict.objects.create(
        company=company,
        verdict="BUY",
        rationale="r",
        conclusion="c",
        model="m",
        source="evaluate",
        estimated_cost=0.004,
        duration_ms=120000,
    )
    TribunalVerdict.objects.filter(pk=verdict.pk).update(
        created_at=old
    )  # auto_now_add ignora el create
    verdict.refresh_from_db()
    VerdictOutcome.objects.create(verdict=verdict, status=VerdictOutcome.Status.PENDING)
    client.force_login(admin_user)
    content = client.get("/admin/evaluate/").content.decode()
    assert "trib-table" in content
    assert "OUTCOME" in content
    assert "PENDING" in content
    assert "3d" in content  # edad relativa
    # doctrina: panel de dato sin cuadros decorativos, con LED
    memory_section = content.split(">MEMORIA DEL TRIBUNAL<")[1][:600]
    assert "nerv-panel__dots" not in memory_section
    assert 'data-state="ok"' in memory_section
    # honestidad: standby dice 待機 (en espera), no 審議中 (deliberando)
    assert "待機" in content


@pytest.mark.django_db
def test_evaluate_memory_shows_hit_and_miss(client: Client, db, admin_user) -> None:
    from apps.filings.models import Company
    from apps.supply_chain.models import TribunalVerdict, VerdictOutcome

    company = Company.objects.create(ticker="HMIS")
    verdict = TribunalVerdict.objects.create(
        company=company, verdict="SELL", rationale="r", conclusion="c", source="evaluate"
    )
    # SELL con alpha negativo = HIT (el comité evitó underperformance)
    VerdictOutcome.objects.create(
        verdict=verdict,
        status=VerdictOutcome.Status.MATURED,
        alpha_pct=-2.5,
    )
    client.force_login(admin_user)
    content = client.get("/admin/evaluate/").content.decode()
    assert "HIT -2.5%" in content


@pytest.mark.django_db
def test_evaluate_memory_age_freshness_tiers(client: Client, db, admin_user) -> None:
    """F61: ≤7d verde fresco · 8-14d naranja envejeciendo · >14d rojo caducado."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.filings.models import Company
    from apps.supply_chain.models import TribunalVerdict

    for ticker, age in (("FRESH", 2), ("AGING", 10), ("STALE", 20)):
        company = Company.objects.create(ticker=ticker)
        verdict = TribunalVerdict.objects.create(
            company=company, verdict="BUY", rationale="r", conclusion="c", source="evaluate"
        )
        TribunalVerdict.objects.filter(pk=verdict.pk).update(
            created_at=timezone.now() - timedelta(days=age)
        )
    client.force_login(admin_user)
    content = client.get("/admin/evaluate/").content.decode()
    assert "age-ok" in content
    assert "age-warn" in content
    assert "age-stale" in content


@pytest.mark.django_db
def test_evaluate_memory_extreme_verdicts_glow(client: Client, db, admin_user) -> None:
    """F61: STRONG_BUY y TOXIC llevan glow (trib-sbuy/trib-toxic)."""
    from apps.filings.models import Company
    from apps.supply_chain.models import TribunalVerdict

    for ticker, level in (("GLWS", "STRONG_BUY"), ("TOXA", "TOXIC")):
        company = Company.objects.create(ticker=ticker)
        TribunalVerdict.objects.create(
            company=company, verdict=level, rationale="r", conclusion="c", source="evaluate"
        )
    client.force_login(admin_user)
    content = client.get("/admin/evaluate/").content.decode()
    assert "trib-sbuy" in content
    assert "trib-toxic" in content


@pytest.mark.django_db
def test_replay_stamp_class_by_level(client: Client, admin_user) -> None:
    """F61: sello por NIVEL — radicales brillan, moderados tintados sin coreografía."""
    from apps.filings.models import Company
    from apps.supply_chain.models import TribunalVerdict

    company = Company.objects.create(ticker="LVLS", cik="0000000600")
    rows = {}
    for level in ("STRONG_BUY", "BUY", "WEAK_SELL", "SELL", "TOXIC", "SPECULATIVE_BUY"):
        rows[level] = TribunalVerdict.objects.create(
            company=company, source="evaluate", verdict=level, rationale="r", conclusion="c"
        ).pk
    client.force_login(admin_user)
    for level, pk in rows.items():
        content = client.get(f"/admin/evaluate/?verdict={pk}").content.decode()
        expected = {
            "STRONG_BUY": "is-sbuy",
            "BUY": "is-buy",
            "SPECULATIVE_BUY": "is-cond",
            "WEAK_SELL": "is-wsell",
            "SELL": "is-sell",
            "TOXIC": "is-toxic",
        }[level]
        import re as _re

        found = _re.search(r'class="magi-verdict__stamp ([\w-]+)"', content)
        rendered = found.group(1) if found else "NO STAMP"
        assert rendered == expected, (level, rendered)


@pytest.mark.django_db
def test_evaluate_memory_dedupes_and_sorts(client: Client, db, admin_user) -> None:
    """F61: un solo row por ticker (el último) + orden toggle por columna."""
    from datetime import timedelta

    from django.utils import timezone

    from apps.filings.models import Company
    from apps.supply_chain.models import TribunalVerdict

    company = Company.objects.create(ticker="DUP1")
    old = TribunalVerdict.objects.create(
        company=company, verdict="SELL", rationale="r", conclusion="c", source="evaluate"
    )
    TribunalVerdict.objects.create(
        company=company, verdict="BUY", rationale="r", conclusion="c", source="evaluate"
    )
    TribunalVerdict.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=5))
    other = Company.objects.create(ticker="AAA1")
    TribunalVerdict.objects.create(
        company=other, verdict="HOLDX", rationale="r", conclusion="c", source="hunt"
    )

    client.force_login(admin_user)
    # default (fecha desc): DUP1 nuevo y AAA1 presentes, DUP1 viejo fuera
    content = client.get("/admin/evaluate/").content.decode()
    tbody = content.split("<tbody>")[1].split("</tbody>")[0]
    has_holdx = "HOLDX" in content
    has_buy = "BUY" in tbody
    assert has_holdx and has_buy
    assert ">SELL<" not in tbody  # el último de DUP1 es BUY
    # ticker asc: AAA1 primero
    content = client.get("/admin/evaluate/?sort=ticker&dir=asc").content.decode()
    rows = content.split("<tbody>")[1].split("</tbody>")[0]
    first_ticker = rows.index("AAA1") < rows.index("DUP1")
    assert first_ticker, "ticker asc"
    # ticker desc: invertido
    content = client.get("/admin/evaluate/?sort=ticker&dir=desc").content.decode()
    rows = content.split("<tbody>")[1].split("</tbody>")[0]
    dup1_first = rows.index("DUP1") < rows.index("AAA1")
    assert dup1_first, "ticker desc"


def test_trib_colors_have_td_specificity() -> None:
    """F61: las clases de color llevan prefijo .trib-table td — sin él, la
    regla td genérica pisa el color y el texto sale blanco."""
    from pathlib import Path

    css = Path("templates/admin/evaluate.html").read_text(encoding="utf-8")
    for cls in ("trib-buy", "trib-wsell", "age-ok", "trib-hit"):
        assert f".trib-table td.{cls}" in css
