"""Tests del descubrimiento proactivo (Fase 57, Bloque C): radar de cuellos."""

from __future__ import annotations

from datetime import date

import pytest
from django.test.utils import CaptureQueriesContext
from django.utils import timezone as dj_timezone

from apps.core.models import SystemEvent
from apps.filings.models import Company, Filing, IngestionBlock
from apps.supply_chain.models import DiscoveryQueue, Extraction, SupplierMention, TribunalVerdict
from apps.supply_chain.services.discovery import (
    _dedupe_identity,
    centrality_candidates,
    normalize_name,
    process_discovery_queue,
    resolve_companies,
    run_discovery_scanner,
)
from apps.supply_chain.services.llm import LLMError

# --- fixtures ---------------------------------------------------------------


def _company(ticker: str, name: str = "", sic: str = "") -> Company:
    return Company.objects.create(ticker=ticker, name=name, sic=sic)


def _statements(
    company: Company,
    *,
    revenue: float = 1_100.0,
    gross: float = 440.0,
    liabilities: float = 400.0,
    equity: float = 1_000.0,
    ocf: float = 1_000.0,
    capex: float = -100.0,
    price: float = 10.0,
    shares: float = 1_000.0,
) -> None:
    from apps.fundamentals.models import Statement
    from apps.market.models import DailyPrice

    for period_end, rev in ((date(2023, 12, 31), revenue * 0.9), (date(2024, 12, 31), revenue)):
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end=period_end,
            fiscal_period="FY",
            data={
                "total_revenue": rev,
                "total_gross_profit": gross,
                "weighted_ave_diluted_shares_os": shares,
            },
        )
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end=date(2024, 12, 31),
        fiscal_period="FY",
        data={"total_assets": equity * 2, "total_liabilities": liabilities, "total_equity": equity},
    )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end=date(2024, 12, 31),
        fiscal_period="FY",
        data={
            "net_cash_from_operating_activities": ocf,
            "purchase_of_plant_property_and_equipment": capex,
        },
    )
    DailyPrice.objects.create(company=company, trade_date=date(2025, 1, 10), close=price)


def _mention(company: Company, supplier: str) -> None:
    filing = Filing.objects.create(
        company=company, accession_number=f"000{company.ticker}{len(supplier)}", form_type="10-K"
    )
    extraction = Extraction.objects.create(
        company=company, filing=filing, model="test", status="ok"
    )
    SupplierMention.objects.create(extraction=extraction, name=supplier, confidence=0.9)


def _news_mock(count: int):
    def fake(ticker: str, company_name: str) -> list[dict[str, str]]:
        return [{"title": f"n{i}", "snippet": "", "url": f"http://x/{i}"} for i in range(count)]

    return fake


@pytest.fixture
def silence_alerts(monkeypatch):
    sent: list[str] = []
    from apps.core.services import alerts

    monkeypatch.setattr(alerts, "send_telegram_alert", lambda text: sent.append(text) or True)
    return sent


# --- normalización y centralidad --------------------------------------------


def test_normalize_name_strips_legal_suffixes() -> None:
    assert normalize_name("Fabrinet, Inc.") == "fabrinet"
    assert normalize_name("Hon Hai Precision Industry Co., Ltd.") == "hon hai precision industry"
    assert normalize_name("Acme AG") == "acme"
    assert normalize_name("") == ""


@pytest.mark.django_db
def test_centrality_groups_normalized_names_and_needs_two_clients() -> None:
    _company("FN", "Fabrinet")  # resuelve el grupo fusionado
    a, b = _company("APLE", "Apple Inc."), _company("GOOGL", "Alphabet Inc.")
    _mention(a, "Fabrinet")
    _mention(b, "fabrinet, inc.")
    _mention(a, "Solitary Supplier LLC")  # un solo cliente: no es cuello de botella
    candidates, ambiguous, unresolvable = centrality_candidates()
    assert ambiguous == []
    assert unresolvable == 0
    assert len(candidates) == 1
    bucket = next(iter(candidates.values()))
    assert len(bucket["clients"]) == 2
    assert bucket["names"] == {"Fabrinet", "fabrinet, inc."}


@pytest.mark.django_db
def test_resolution_exact_fuzzy_and_ambiguity() -> None:
    fab = _company("FN", "Fabrinet")
    acme1, acme2 = _company("ACM1", "Acme Corp"), _company("ACM2", "Acme Corp")
    assert resolve_companies("fabrinet", [fab, acme1, acme2]) == [fab]
    assert resolve_companies("fabrinet international", [fab]) == [fab]  # contains bidireccional
    assert resolve_companies("acme", [acme1, acme2]) == [acme1, acme2]  # ambiguo: no unívoco
    assert resolve_companies("zeiss smt", [fab]) == []  # sin match: no evaluable


# --- cura del resolver: mismo CIK = misma identidad legal (decreto) ----------


@pytest.mark.django_db
def test_same_cik_collapses_to_single_identity() -> None:
    """ORCL + ORCL-PD (mismo CIK) son UN emisor: las dos cotizaciones de una
    persona legal colapsan a la principal. La ambigüedad falsa muere."""
    pref = _company("ORCL-PD", "ORACLE CORP")
    pref.cik, pref.exchange = "0001341439", "NYSE"
    pref.save()
    primary = _company("ORCL", "ORACLE CORP")
    primary.cik, primary.exchange = "0001341439", "NYSE"
    primary.save()
    assert _dedupe_identity([pref, primary]) == [primary]


@pytest.mark.django_db
def test_primary_prefers_real_exchange_then_plain_ticker() -> None:
    otc = _company("HXSCL", "SK hynix Inc.")
    otc.cik, otc.exchange = "0002120882", "OTC"
    otc.save()
    nasdaq = _company("SKHY", "SK hynix Inc.")
    nasdaq.cik, nasdaq.exchange = "0002120882", "Nasdaq"
    nasdaq.save()
    dash = _company("FOO-PD", "Foo Corp")
    dash.cik, dash.exchange = "0001", "NYSE"
    dash.save()
    plain = _company("FOO", "Foo Corp")
    plain.cik, plain.exchange = "0001", "NYSE"
    plain.save()
    assert _dedupe_identity([otc, nasdaq]) == [nasdaq]  # exchange real > OTC
    assert _dedupe_identity([dash, plain]) == [plain]  # sin guion > con sufijo


@pytest.mark.django_db
def test_missing_cik_never_collapses() -> None:
    a, b = _company("XXA", "Acme Corp"), _company("XXB", "Acme Corp")
    assert _dedupe_identity([a, b]) == [a, b]  # sin CIK: ambigüedad intacta


@pytest.mark.django_db
def test_distinct_ciks_stay_ambiguous() -> None:
    """Doctrina (decreto): CIKs distintos JAMÁS se fusionan — ncr sigue ambiguo."""
    a = _company("VYX", "NCR Voyix Corp")
    a.cik = "0000070866"
    a.save()
    b = _company("NATL", "NCR Atleos Corp")
    b.cik = "0001974138"
    b.save()
    assert len(_dedupe_identity([a, b])) == 2


@pytest.mark.django_db
def test_scanner_resolves_false_ambiguity_via_cik() -> None:
    """El scanner ya no rechaza al emisor único con doble cotización."""
    primary = _company("ORCL", "ORACLE CORP")
    primary.cik, primary.exchange = "0001341439", "NYSE"
    primary.save()
    pref = _company("ORCL-PD", "ORACLE CORP")
    pref.cik, pref.exchange = "0001341439", "NYSE"
    pref.save()
    apple, google = _company("APLE", "Apple Inc."), _company("GOOGL", "Alphabet Inc.")
    for client in (apple, google):
        _mention(client, "Oracle")
    candidates, ambiguous, _ = centrality_candidates()
    assert ambiguous == []  # la falsa ambigüedad murió
    assert primary.id in candidates
    assert len(candidates[primary.id]["clients"]) == 2


# --- escáner completo --------------------------------------------------------


@pytest.mark.django_db
def test_scanner_enqueues_hidden_bottleneck(monkeypatch) -> None:
    """Alta centralidad + sustancia + bajo ruido → PENDING en la cola."""
    hidden = _company("FN", "Fabrinet")
    apple, google = _company("APLE", "Apple Inc."), _company("GOOGL", "Alphabet Inc.")
    for client in (apple, google):
        _mention(client, "Fabrinet, Inc.")
    _statements(hidden)
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(2))
    result = run_discovery_scanner()
    assert len(result["enqueued"]) == 1
    row = DiscoveryQueue.objects.get(company=hidden)
    assert row.status == DiscoveryQueue.Status.PENDING
    assert row.centrality_score == 2
    assert row.noise_score == 2
    assert row.supplier_name == "Fabrinet, Inc."


@pytest.mark.django_db
def test_scanner_rejects_noisy_fashionable_company(monkeypatch) -> None:
    """≥4 titulares = empresa de moda: descartada (curiositas del mercado)."""
    hidden = _company("FN", "Fabrinet")
    for client_ticker in ("APLE", "GOOGL", "MSFT"):
        _mention(_company(client_ticker, f"{client_ticker} Inc."), "Fabrinet")
    _statements(hidden)
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(5))
    result = run_discovery_scanner()
    assert result["enqueued"] == []
    assert any("ruido mediático" in str(r) for r in result["rejected"])
    assert DiscoveryQueue.objects.count() == 0


@pytest.mark.django_db
def test_scanner_substance_filters(monkeypatch) -> None:
    """FCF yield, D/E, mcap y SIC financiero como filtros innegociables."""
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(0))

    def central_supplier(candidate, supplier):
        for client_ticker in ("APLE", "GOOGL"):
            _mention(
                _company(f"{candidate.ticker}_{client_ticker}", f"{client_ticker} Inc."),
                supplier,
            )

    # FCF yield insuficiente: ocf=100, capex=100 → fcf=0
    poor = _company("POOR", "Poor Co")
    _statements(poor, ocf=100.0, capex=-100.0)
    central_supplier(poor, "Poor Co")
    # D/E alto: liabilities 2000 / equity 500 = 4.0
    levered = _company("LEVR", "Levered Co")
    _statements(levered, liabilities=2_000.0, equity=500.0)
    central_supplier(levered, "Levered Co")
    # Market cap > $50B: price 100 x shares 1e9 = $100B (FCF yield 9% se mantiene)
    giant = _company("GINT", "Giant Co")
    _statements(
        giant, ocf=10_000_000_000.0, capex=-1_000_000_000.0, price=100.0, shares=1_000_000_000.0
    )
    central_supplier(giant, "Giant Co")
    # Sector financiero: excluido de raiz aunque sus metricas sean perfectas
    bank = _company("BANK", "Bank Co", sic="6021")
    _statements(bank)
    central_supplier(bank, "Bank Co")

    result = run_discovery_scanner()
    reasons = " | ".join(str(r) for r in result["rejected"])
    assert "POOR" in reasons
    assert "FCF" in reasons
    assert "LEVR" in reasons
    assert "D/E" in reasons
    assert "GINT" in reasons
    assert "market cap" in reasons
    assert "BANK" in reasons
    assert "financiero" in reasons
    assert DiscoveryQueue.objects.count() == 0


@pytest.mark.django_db
def test_scanner_hygiene_recent_verdict_and_blocks(monkeypatch) -> None:
    """Veredicto <180d o bloqueo estructural: no se destripa dos veces."""
    known = _company("KNOWN", "Bottleneck Co")
    blocked = _company("BLCKD", "Constraints Ltd")
    for client_ticker in ("APLE", "MSFT"):
        _mention(_company(f"K_{client_ticker}", f"{client_ticker} Inc."), "Bottleneck Co")
    for client_ticker in ("GOOGL", "META"):
        _mention(_company(f"B_{client_ticker}", f"{client_ticker} Inc."), "Constraints Ltd")
    _statements(known)
    _statements(blocked)
    TribunalVerdict.objects.create(
        company=known, source="hunt", verdict="BUY", rationale="r", created_at=dj_timezone.now()
    )
    IngestionBlock.objects.create(ticker="BLCKD", reason="SEC_VACIO")
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(0))
    result = run_discovery_scanner()
    reasons = " | ".join(str(r) for r in result["rejected"])
    assert "KNOWN" in reasons
    assert "reciente" in reasons
    assert "BLCKD" in reasons
    assert "bloqueo" in reasons
    assert DiscoveryQueue.objects.count() == 0


@pytest.mark.django_db
def test_scanner_idempotent_rescan(monkeypatch) -> None:
    """Re-escanear jamás re-encola (OneToOne por empresa)."""
    hidden = _company("FN", "Fabrinet")
    _mention(_company("APLE", "Apple Inc."), "Fabrinet")
    _mention(_company("GOOGL", "Alphabet Inc."), "Fabrinet")
    _statements(hidden)
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(2))
    first = run_discovery_scanner()
    second = run_discovery_scanner()
    assert len(first["enqueued"]) == 1
    assert second["enqueued"] == []
    assert second["already_queued"] == 1
    assert DiscoveryQueue.objects.count() == 1


@pytest.mark.django_db
def test_scanner_no_query_explosion(monkeypatch) -> None:
    """2 empresas y 2 menciones: el escaneo completo es queries acotadas."""
    from django.db import connection

    hidden = _company("FN", "Fabrinet")
    _mention(_company("APLE", "Apple Inc."), "Fabrinet")
    _mention(_company("GOOGL", "Alphabet Inc."), "Fabrinet")
    _statements(hidden)
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(2))
    with CaptureQueriesContext(connection) as ctx:
        run_discovery_scanner()
    assert len(ctx) < 25


@pytest.mark.django_db
def test_scanner_without_companies(monkeypatch) -> None:
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(0))
    result = run_discovery_scanner()
    assert result["central_groups"] == 0
    assert result["enqueued"] == []


# --- worker de evaluación ----------------------------------------------------


def _enqueued(count: int, prefix: str = "DISC") -> list[DiscoveryQueue]:
    rows = []
    for i in range(count):
        company = _company(f"{prefix}{i}", f"Discovery {i} Inc.")
        _statements(company)
        rows.append(
            DiscoveryQueue.objects.create(
                company=company,
                supplier_name=f"Discovery {i}",
                centrality_score=count - i,
                noise_score=1,
            )
        )
    return rows


@pytest.mark.django_db
def test_process_respects_hard_cap_of_ten(monkeypatch, silence_alerts) -> None:
    """Fase X: cap 10 — 8 PENDING y --limit 10: se evalúan los 8."""

    _enqueued(8)
    calls: list[str] = []

    def fake_evaluate(ticker: str, model: str | None = None, *, source: str = "mcp") -> dict:
        calls.append(ticker)
        return {
            "ticker": ticker,
            "verdict": "BUY",
            "rationale": "r",
            "model": "m",
            "persisted": True,
        }

    monkeypatch.setattr("apps.supply_chain.services.tribunal.evaluate_and_record", fake_evaluate)
    result = process_discovery_queue(limit=10)
    assert len(calls) == 8
    assert len(result["evaluated"]) == 8
    # Orden -centrality_score: DISC0 tiene score 8 (count - i) → evalúa primero
    assert calls == [f"DISC{i}" for i in range(8)]
    assert DiscoveryQueue.objects.filter(status=DiscoveryQueue.Status.PENDING).count() == 0


@pytest.mark.django_db
def test_process_evaluated_toxic_and_system_event(monkeypatch, silence_alerts) -> None:
    """Veredicto TOXIC es veredicto legítimo: EVALUATED + SystemEvent DISCOVERY."""
    _enqueued(1)
    monkeypatch.setattr(
        "apps.supply_chain.services.tribunal.evaluate_and_record",
        lambda ticker, model=None, source="mcp": {
            "ticker": ticker,
            "verdict": "TOXIC",
            "rationale": "malo",
            "model": "m",
            "persisted": True,
        },
    )
    result = process_discovery_queue()
    row = DiscoveryQueue.objects.first()
    assert row is not None
    assert row.status == DiscoveryQueue.Status.EVALUATED
    assert row.detail["verdict"] == "TOXIC"
    assert row.processed_at is not None
    assert SystemEvent.objects.filter(kind="discovery").count() == 1
    assert "DESCUBRIMIENTO: DISC0 evaluado. Veredicto: TOXIC" in result["message"]
    assert silence_alerts
    assert "DESCUBRIMIENTO" in silence_alerts[0]


@pytest.mark.django_db
def test_process_rejected_on_technical_failure(monkeypatch, silence_alerts) -> None:
    """Fallo técnico (ingesta/Tribunal) → REJECTED con error en detail."""
    _enqueued(1)

    def boom(ticker: str, model: str | None = None, *, source: str = "mcp") -> dict:
        raise ValueError("ingesta incompleta para DISC0")

    monkeypatch.setattr("apps.supply_chain.services.tribunal.evaluate_and_record", boom)
    result = process_discovery_queue()
    row = DiscoveryQueue.objects.first()
    assert row is not None
    assert row.status == DiscoveryQueue.Status.REJECTED
    assert "ingesta incompleta" in row.detail["error"]
    assert row.processed_at is not None
    assert SystemEvent.objects.filter(kind="discovery").count() == 0
    assert "⛔ DISC0" in result["message"]


@pytest.mark.django_db
def test_process_budget_error_requeues_not_rejects(monkeypatch, silence_alerts) -> None:
    """402/cuota agotada → PENDING (no terminal): el refill retoma la cola."""
    _enqueued(1)

    def broke(ticker: str, model: str | None = None, *, source: str = "mcp") -> dict:
        raise LLMError("LLM call failed after 3 attempts") from RuntimeError(
            "Unauthorized FMP request -> 402 -> Insufficient credits"
        )

    monkeypatch.setattr("apps.supply_chain.services.tribunal.evaluate_and_record", broke)
    result = process_discovery_queue()
    row = DiscoveryQueue.objects.first()
    assert row is not None
    assert row.status == DiscoveryQueue.Status.PENDING  # NO terminal
    assert row.processed_at is None
    assert "budget_error" in row.detail
    assert result["requeued"] == ["DISC0"]
    assert row.company.ticker in result["message"]
    assert "re-encolados" in result["message"]


@pytest.mark.django_db
def test_process_empty_queue_silent(monkeypatch, silence_alerts) -> None:
    result = process_discovery_queue()
    assert result["evaluated"] == []
    assert result["message"] == ""
    assert result["alerted"] is False
    assert silence_alerts == []


@pytest.mark.django_db
def test_command_runs_and_prints_summary(monkeypatch, silence_alerts, capsys) -> None:
    """CLI process_discovery_queue: cap aplicado y resumen impreso."""
    from django.core.management import call_command

    _enqueued(2)
    monkeypatch.setattr(
        "apps.supply_chain.services.tribunal.evaluate_and_record",
        lambda ticker, model=None, source="mcp": {
            "ticker": ticker,
            "verdict": "BUY",
            "rationale": "r",
            "model": "m",
            "persisted": True,
        },
    )
    call_command("process_discovery_queue", "--limit", "2")
    out = capsys.readouterr().out
    assert "Discovery queue" in out
    assert "DESCUBRIMIENTO: DISC0" in out
    assert DiscoveryQueue.objects.filter(status=DiscoveryQueue.Status.EVALUATED).count() == 2


@pytest.mark.django_db
def test_scanner_skips_empty_normalized_names(monkeypatch) -> None:
    """Mención sin nombre normalizable (puntuación pura): ignorada en silencio."""
    _company("APLE", "Apple Inc.")
    _company("GOOGL", "Alphabet Inc.")
    _mention(_company("X1", "X One Inc."), "???")
    _mention(_company("X2", "X Two Inc."), "???")
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(0))
    result = run_discovery_scanner()
    assert result["central_groups"] == 0
    assert result["enqueued"] == []


@pytest.mark.django_db
def test_scanner_skips_company_without_statements(monkeypatch) -> None:
    """Empresa resuelta sin statements: descarte honesto, sin excepción."""
    ghost = _company("GHST", "Ghost Co")
    _mention(_company("APLE", "Apple Inc."), "Ghost Co")
    _mention(_company("GOOGL", "Alphabet Inc."), "Ghost Co")
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(0))
    result = run_discovery_scanner()
    reasons = " | ".join(str(r) for r in result["rejected"])
    assert "sin statements" in reasons
    assert ghost.ticker in reasons


@pytest.mark.django_db
def test_scanner_rejects_ambiguous_resolution(monkeypatch) -> None:
    """Dos empresas con el mismo nombre normalizado: descarte por ambigüedad."""
    _company("ACM1", "Acme Corp")
    _company("ACM2", "Acme Corp")
    _mention(_company("APLE", "Apple Inc."), "Acme Corp")
    _mention(_company("GOOGL", "Alphabet Inc."), "Acme Corp")
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(0))
    result = run_discovery_scanner()
    reasons = " | ".join(str(r) for r in result["rejected"])
    assert "no unívoca" in reasons
    assert DiscoveryQueue.objects.count() == 0


# --- hardening F57-Bis: H1 fusión de variantes, H2 jerarquía, M1 dei, L5 ----


@pytest.mark.django_db
def test_variant_names_merge_into_single_candidate(monkeypatch) -> None:
    """H1: 'Fabrinet' (1 cliente) + 'fabrinet international' (otro cliente)
    se fusionan en UN candidato con in-degree 2 — el bug de variantes divididas."""
    fn = _company("FN", "Fabrinet")
    _mention(_company("APLE", "Apple Inc."), "Fabrinet")
    _mention(_company("GOOGL", "Alphabet Inc."), "fabrinet international")
    _statements(fn)
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(1))
    result = run_discovery_scanner()
    assert len(result["enqueued"]) == 1
    row = DiscoveryQueue.objects.get(company=fn)
    assert row.centrality_score == 2


@pytest.mark.django_db
def test_unresolvable_central_supplier_counted_not_rejected(monkeypatch) -> None:
    """Proveedor central sin cotización (Zeiss): no evaluable, no rechazado."""
    for client_ticker in ("APLE", "GOOGL"):
        _mention(_company(client_ticker, f"{client_ticker} Inc."), "Carl Zeiss SMT GmbH")
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(0))
    result = run_discovery_scanner()
    assert result["unresolvable"] == 1
    assert result["rejected"] == []
    assert DiscoveryQueue.objects.count() == 0


def test_discovery_score_components_bounded() -> None:
    """Puntuación determinista y acotada: centralidad≤100, FCF≤30, D/E≤20, ruido≤12."""
    from apps.supply_chain.services.discovery import discovery_score

    metrics = {"fcfYieldTTM": 0.50, "debtToEquityTTM": 0.0}
    assert discovery_score(20, metrics, 0) == 100 + 30 + 20 + 12
    assert discovery_score(1, {"fcfYieldTTM": 0.08, "debtToEquityTTM": 0.99}, 3) == 10 + 0 + 0 + 3
    assert discovery_score(3, {"fcfYieldTTM": None, "debtToEquityTTM": None}, 7) == 30


@pytest.mark.django_db
def test_process_orders_by_discovery_score(monkeypatch, silence_alerts) -> None:
    """El worker consume por -discovery_score (jerarquía), no por centralidad cruda."""
    high = _company("HIGH", "High Score Inc.")
    _statements(high, ocf=10_000.0, capex=-100.0)  # FCF yield enorme → score alto
    DiscoveryQueue.objects.create(
        company=high, supplier_name="High", centrality_score=2, noise_score=0, discovery_score=100
    )
    low = _company("LOWQ", "Low Score Inc.")
    _statements(low)
    DiscoveryQueue.objects.create(
        company=low, supplier_name="Low", centrality_score=9, noise_score=1, discovery_score=20
    )
    calls: list[str] = []

    def fake_evaluate(ticker: str, model: str | None = None, *, source: str = "mcp") -> dict:
        calls.append(ticker)
        return {
            "ticker": ticker,
            "verdict": "BUY",
            "rationale": "r",
            "model": "m",
            "persisted": True,
        }

    monkeypatch.setattr("apps.supply_chain.services.tribunal.evaluate_and_record", fake_evaluate)
    process_discovery_queue(limit=1)
    assert calls == ["HIGH"]


@pytest.mark.django_db
def test_weekly_top5_tier_marks_extraordinary(monkeypatch, silence_alerts) -> None:
    """⭐ top-5 semanal; el 6º por puntuación desplaza y se marca secondary."""
    for i in range(5):
        company = _company(f"TOP{i}", f"Top {i} Inc.")
        _statements(company)
        DiscoveryQueue.objects.create(
            company=company,
            supplier_name=f"Top {i}",
            centrality_score=2,
            noise_score=0,
            discovery_score=50 + i,
        )
    monkeypatch.setattr(
        "apps.supply_chain.services.tribunal.evaluate_and_record",
        lambda ticker, model=None, source="mcp": {
            "ticker": ticker,
            "verdict": "BUY",
            "rationale": "r",
            "model": "m",
            "persisted": True,
        },
    )
    first = process_discovery_queue()
    assert all("⭐" in line for line in first["message"].splitlines() if "TOP" in line)
    # 6ª empresa de la semana con la puntuación más alta: entra al top y desplaza
    star = _company("STAR", "Star Inc.")
    _statements(star, ocf=10_000.0, capex=-100.0)
    DiscoveryQueue.objects.create(
        company=star, supplier_name="Star", centrality_score=3, noise_score=0, discovery_score=99
    )
    second = process_discovery_queue()
    assert "⭐ DESCUBRIMIENTO: STAR" in second["message"]
    # 7ª evaluación de la semana con puntuación baja: secondary (fuera del top-5)
    low = _company("LOWW", "Low Weekly Inc.")
    _statements(low)
    DiscoveryQueue.objects.create(
        company=low,
        supplier_name="Low Weekly",
        centrality_score=2,
        noise_score=1,
        discovery_score=10,
    )
    third = process_discovery_queue()
    assert "• DESCUBRIMIENTO: LOWW" in third["message"]
    low_event = SystemEvent.objects.filter(kind="discovery").order_by("-created_at").first()
    assert low_event is not None
    assert low_event.payload["tier"] == "secondary"
    assert low_event.payload["score"] == 10


@pytest.mark.django_db
def test_no_weekly_hard_cap_across_runs(monkeypatch, silence_alerts) -> None:
    """Sin techo semanal: 5 evaluadas esta semana y otras 5 PENDING → se evalúan."""
    _enqueued(5)
    monkeypatch.setattr(
        "apps.supply_chain.services.tribunal.evaluate_and_record",
        lambda ticker, model=None, source="mcp": {
            "ticker": ticker,
            "verdict": "BUY",
            "rationale": "r",
            "model": "m",
            "persisted": True,
        },
    )
    process_discovery_queue()
    _enqueued(5, prefix="WEEK")
    second = process_discovery_queue()
    assert len(second["evaluated"]) == 5
    assert DiscoveryQueue.objects.filter(status=DiscoveryQueue.Status.EVALUATED).count() == 10


@pytest.mark.django_db
def test_limit_zero_still_evaluates_one(monkeypatch, silence_alerts) -> None:
    """L5: --limit 0/negativo se protege a 1 evaluación (max(1,...))."""
    _enqueued(3)
    calls: list[str] = []

    def fake_evaluate(ticker: str, model: str | None = None, *, source: str = "mcp") -> dict:
        calls.append(ticker)
        return {
            "ticker": ticker,
            "verdict": "BUY",
            "rationale": "r",
            "model": "m",
            "persisted": True,
        }

    monkeypatch.setattr("apps.supply_chain.services.tribunal.evaluate_and_record", fake_evaluate)
    process_discovery_queue(limit=0)
    assert len(calls) == 1


@pytest.mark.django_db
def test_substance_uses_dei_fallback_without_shares(monkeypatch) -> None:
    """M1: statement sin shares → fallback dei (mockeado, sin red real)."""
    import apps.market.services.screener as screener

    company = _company("NODEI", "No Dei Co")
    monkeypatch.setattr(screener, "dei_shares_outstanding", lambda cik: 1_000.0)
    _statements(company)
    # reescribe los incomes sin shares para forzar el fallback
    from apps.fundamentals.models import Statement

    Statement.objects.filter(company=company, statement_type="income").update(
        data={"total_revenue": 1_000.0, "total_gross_profit": 400.0}
    )
    ok, evidence = __import__(
        "apps.supply_chain.services.discovery", fromlist=["passes_substance"]
    ).passes_substance(company)
    assert ok
    assert evidence["metrics"]["marketCapTTM"] == 10.0 * 1_000.0


@pytest.mark.django_db
def test_ticker_and_name_collision_is_ambiguous(monkeypatch) -> None:
    """Una empresa llamada Orion y otra con ticker ORION: colisión → ambigua."""
    _company("ORI1", "Orion Corp")
    _company("ORION", "Orion Systems")
    _mention(_company("APLE", "Apple Inc."), "Orion")
    _mention(_company("GOOGL", "Alphabet Inc."), "Orion")
    monkeypatch.setattr("apps.market.services.news.get_company_news", _news_mock(0))
    result = run_discovery_scanner()
    reasons = " | ".join(str(r) for r in result["rejected"])
    assert "no unívoca (2 matches)" in reasons
    assert DiscoveryQueue.objects.count() == 0
