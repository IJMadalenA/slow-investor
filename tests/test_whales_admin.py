"""Tests de la capa de administración de ballenas (F56.e.8)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.filings.models import Company
from apps.whales.models import Filer13FHolding, FilerTransaction, WatchedFiler


@pytest.fixture
def whale_data(db) -> dict:
    pelosi = WatchedFiler.objects.create(
        name="Nancy Pelosi",
        kind="politician",
        party="D",
        chamber="House",
        state="CA",
        notes="Tech LEAPS",
        active=True,
    )
    burry = WatchedFiler.objects.get_or_create(
        kind="superinvestor",
        cik="0001649339",
        defaults={"name": "Scion Asset Management", "active": True},
    )[0]
    apple = Company.objects.create(ticker="AAPL", cik="0000320193", name="Apple Inc.")
    today = timezone.now().date()
    FilerTransaction.objects.create(
        filer=pelosi,
        ticker="AAPL",
        company_name="Apple Inc.",
        side="BUY",
        tx_date=today - timedelta(days=60),
        filing_date=today - timedelta(days=41),
        amount_range="$500,001 - $1,000,000",
        transaction_id="admin-tx-1",
    )
    FilerTransaction.objects.create(
        filer=pelosi,
        ticker="ZZZZ",
        company_name="Huérfana",
        side="SELL",
        tx_date=today - timedelta(days=59),
        filing_date=today - timedelta(days=10),
        amount_range="$1,001 - $15,000",
        transaction_id="admin-tx-2",
    )
    Filer13FHolding.objects.create(
        filer=burry,
        quarter="2026Q2",
        issuer_name="Apple Inc.",
        cusip="037833100",
        shares=50_000,
        value_usd=10_000_000,
        issuer_ticker="AAPL",
    )
    Filer13FHolding.objects.create(
        filer=burry,
        quarter="2026Q2",
        issuer_name="Cusip Only Corp",
        cusip="999999999",
        shares=1_000,
        value_usd=100_000,
        issuer_ticker="",
    )
    return {"pelosi": pelosi, "burry": burry, "apple": apple}


def test_changelists_render_200(whale_data, admin_user, client: Client) -> None:
    client.force_login(admin_user)
    for url in (
        reverse("admin:whales_watchedfiler_changelist"),
        reverse("admin:whales_filertransaction_changelist"),
        reverse("admin:whales_filer13fholding_changelist"),
    ):
        assert client.get(url).status_code == 200, url


def test_change_views_render_200(whale_data, admin_user, client: Client) -> None:
    client.force_login(admin_user)
    tx = FilerTransaction.objects.first()
    holding = Filer13FHolding.objects.first()
    assert tx is not None
    assert holding is not None
    for url in (
        reverse("admin:whales_watchedfiler_change", args=[whale_data["burry"].pk]),
        reverse("admin:whales_filertransaction_change", args=[tx.pk]),
        reverse("admin:whales_filer13fholding_change", args=[holding.pk]),
    ):
        assert client.get(url).status_code == 200, url


def test_cross_links_and_badges(whale_data, admin_user, client: Client) -> None:
    client.force_login(admin_user)
    content = client.get(reverse("admin:whales_filertransaction_changelist")).content.decode()
    company_url = reverse("admin:filings_company_change", args=[whale_data["apple"].pk])
    assert company_url in content  # ticker matcheado → enlace a Company
    assert "ZZZZ" in content  # huérfano mostrado sin enlace
    assert ">BUY<" in content
    assert ">SELL<" in content
    assert ">D</span>" in content  # badge partido azul


def test_holdings_cusip_fallback(whale_data, admin_user, client: Client) -> None:
    client.force_login(admin_user)
    content = client.get(reverse("admin:whales_filer13fholding_changelist")).content.decode()
    company_url = reverse("admin:filings_company_change", args=[whale_data["apple"].pk])
    assert company_url in content  # AAPL resuelto
    assert "999999999" in content  # CUSIP mostrado cuando no hay ticker


def test_disclosure_lag_colors(whale_data, admin_user, client: Client) -> None:
    """tx-1: 19d → ámbar · tx-2: 49d → rojo crítico."""
    client.force_login(admin_user)
    content = client.get(reverse("admin:whales_filertransaction_changelist")).content.decode()
    assert "#d97706" in content  # ámbar 16-30d
    assert "#dc2626" in content  # rojo >30d


def test_party_badge_variants(whale_data, admin_user, client: Client) -> None:
    WatchedFiler.objects.create(name="Independent Pol", kind="politician", party="I", active=True)
    client.force_login(admin_user)
    content = client.get(reverse("admin:whales_watchedfiler_changelist")).content.decode()
    assert "#1d4ed8" in content  # D azul institucional
    assert "#7f1d1d" in content  # R rojo oscuro
    assert "#6b7280" in content  # I gris neutro


def test_no_n_plus_one_in_transaction_changelist(
    whale_data, admin_user, client: Client, django_assert_max_num_queries
) -> None:
    today = timezone.now().date()
    for i in range(20):
        filer = WatchedFiler.objects.create(
            name=f"Filer {i}", kind="politician", party="D", active=True
        )
        FilerTransaction.objects.create(
            filer=filer,
            ticker=f"T{i}",
            company_name="x",
            side="BUY",
            tx_date=today - timedelta(days=30),
            filing_date=today - timedelta(days=10),
            amount_range="$1,001 - $15,000",
            transaction_id=f"n1-{i}",
        )
    client.force_login(admin_user)
    with django_assert_max_num_queries(60):
        client.get(reverse("admin:whales_filertransaction_changelist"))


def test_whales_overview_requires_login(client: Client) -> None:
    assert client.get("/admin/whales/").status_code == 302


def test_whales_overview_renders(whale_data, admin_user, client: Client) -> None:
    client.force_login(admin_user)
    response = client.get("/admin/whales/")
    assert response.status_code == 200
    content = response.content.decode()
    assert "TOP CONVICCIÓN // 90D" in content
    assert "FLUJO PARTIDISTA // 90D" in content
    assert "MOVIMIENTOS // RELEVANTES" in content
    assert "AAPL" in content
    assert "Apple Inc." in content  # F61-bis: nombre junto al ticker
    assert "DEMÓCRATAS" in content  # nombres completos de partido


def test_whales_overview_party_flow_blocks(whale_data, admin_user, client: Client) -> None:
    client.force_login(admin_user)
    content = client.get("/admin/whales/").content.decode()
    assert "1 compras" in content  # Pelosi BUY
    assert "1 ventas" in content  # Pelosi SELL


def test_overview_no_n_plus_one(
    whale_data, admin_user, client, django_assert_max_num_queries
) -> None:
    """B1: la vista usa el batch — las 52k queries del N+1 no vuelven."""
    client.force_login(admin_user)
    with django_assert_max_num_queries(400):
        client.get("/admin/whales/")


def test_whales_overview_relevant_feed_includes_13f(
    whale_data, admin_user, client, monkeypatch
) -> None:
    """B2: las nuevas posiciones 13F entran al feed de movimientos."""
    import apps.whales.services.ingest_13f as mod

    def fake_qd(filer):
        print("### fake_qd llamado con:", filer.name)
        if filer == whale_data["burry"]:
            return [
                {
                    "quarter": "2026Q2",
                    "issuer_name": whale_data["apple"].name,
                    "cusip": "037833100",
                    "action": "NEW",
                    "shares": 100,
                    "shares_prev": 0,
                    "value_usd": 9_000_000,
                },
            ]
        return []

    monkeypatch.setattr(mod, "quarters_delta", fake_qd)
    client.force_login(admin_user)
    response = client.get("/admin/whales/")
    assert response.status_code == 200
    relevant = response.context["relevant"]
    entry = next(r for r in relevant if r["source"] == "13F-HR")
    assert entry["ticker"] == "AAPL"
    assert entry["side"] == "NEW"
    assert entry["filer"] == "Scion Asset Management"


def test_sidebar_includes_whales_entry(whale_data, admin_user, client) -> None:
    """El contexto del admin expone la entrada Whales 鯨 del sidebar."""
    client.force_login(admin_user)
    client.get("/admin/whales/")
    # verificación directa sobre settings cargados en el proceso del server
    from django.conf import settings as dj_settings

    items = [
        i["title"] for g in dj_settings.UNFOLD["SIDEBAR"]["navigation"] for i in g.get("items", [])
    ]
    assert any("Whales" in t for t in items), items


# --- F56.e.8-bis: rosters, enlaces Panorama y densidad ---


def test_overview_context_rosters_and_ticker_links(whale_data, admin_user, client) -> None:
    """Context: ticker_links con AAPL (no huérfano), rosters completos."""
    client.force_login(admin_user)
    response = client.get("/admin/whales/")
    assert response.status_code == 200

    assert "AAPL" in response.context["ticker_links"]
    assert "ZZZZ" not in response.context["ticker_links"]

    roster_pol = response.context["roster_politicians"]
    pelosi = next(p for p in roster_pol if p["name"] == "Nancy Pelosi")
    assert pelosi["party"] == "D"
    assert pelosi["tx_count"] >= 1  # annotate del conteo de señales

    roster_sup = response.context["roster_superinvestors"]
    burry = next(s for s in roster_sup if s["name"] == "Scion Asset Management")
    assert burry["holding_count"] >= 1


def test_overview_renders_panorama_links_and_roster_chips(whale_data, admin_user, client) -> None:
    client.force_login(admin_user)
    content = client.get("/admin/whales/").content.decode()
    # ticker con Company → enlace al Panorama
    assert "/admin/panorama/empresa/AAPL/" in content
    # Rosters: chip de Pelosi con enlace al change view y badge D
    pelosi_url = reverse("admin:whales_watchedfiler_change", args=[whale_data["pelosi"].pk])
    assert pelosi_url in content
    # enlace a holdings filtrados de Scion
    burry_url = reverse("admin:whales_watchedfiler_change", args=[whale_data["burry"].pk])
    assert burry_url in content
    assert "/admin/whales/filer13fholding/?filer__id__exact=" in content


def test_overview_renders_names_of_whalers(whale_data, admin_user, client) -> None:
    """La card del ticker muestra QUIÉNES compran (no solo cuántos)."""
    client.force_login(admin_user)
    content = client.get("/admin/whales/").content.decode()
    assert "Nancy Pelosi" in content  # filer político con BUY AAPL
    assert "Scion Asset Management" in content  # filer 13F


# --- escalado de queries (Fase A, hallazgo A-4) ------------------------------


def _seed_signals(prefix: str, filer: WatchedFiler, n: int, start: int) -> list[Company]:
    """n tickers con señal de insider y de político cada uno."""
    from apps.filings.models import InsiderTransaction

    today = timezone.now().date()
    companies: list[Company] = []
    for i in range(n):
        ticker = f"{prefix}{i}"
        company = Company.objects.create(ticker=ticker, name=f"Corp {ticker}")
        InsiderTransaction.objects.create(
            company=company,
            accession_number=f"{prefix}-acc-{i}",
            row_index=1,
            transaction_date=today - timedelta(days=30),
            filing_date=today - timedelta(days=10),
            reporter_name="CEO Convicto",
            shares=100.0,
            price_per_share=10.0,
            total_value=20_000.0,
        )
        FilerTransaction.objects.create(
            filer=filer,
            ticker=ticker,
            company_name=f"Corp {ticker}",
            side="BUY",
            tx_date=today - timedelta(days=30),
            filing_date=today - timedelta(days=10),
            amount_range="$1,001 - $15,000",
            transaction_id=f"{prefix}-tx-{i}",
        )
        companies.append(company)
    return companies


@pytest.mark.django_db
def test_whales_overview_query_count_does_not_scale_with_tickers(
    whale_data, admin_user, client: Client
) -> None:
    """Carrera A-4: la vista no escala N+1 con el número de tickers con señal.

    Con 3 tickers señalizados la cuenta de queries es Q. Se añaden 5 tickers
    más con señal idéntica: Q debe seguir igual (batch por fuente). Con el
    bucle por-ticker (insiders/políticos), cada ticker nuevo añade ~3 queries.
    """
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    client.force_login(admin_user)
    pelosi = whale_data["pelosi"]
    _seed_signals("AAA", pelosi, 3, start=0)
    with CaptureQueriesContext(connection) as base_ctx:
        assert client.get("/admin/whales/").status_code == 200

    _seed_signals("BBB", pelosi, 5, start=0)
    with CaptureQueriesContext(connection) as grown_ctx:
        assert client.get("/admin/whales/").status_code == 200

    assert len(grown_ctx) == len(base_ctx), (
        f"N+1: {len(base_ctx)} queries con 3 tickers → {len(grown_ctx)} con 8 "
        f"(+{len(grown_ctx) - len(base_ctx)} por solo 5 tickers nuevos)"
    )


@pytest.mark.django_db
def test_overview_politician_power_estimated(whale_data, admin_user, client: Client) -> None:
    """F61: políticos estimados por punto medio del tramo — GS-$0 nunca más."""
    client.force_login(admin_user)
    response = client.get("/admin/whales/")
    top = {c["ticker"]: c for c in response.context["top_conviction"]}
    aapl = top["AAPL"]
    # Pelosi $500,001-$1,000,000 → midpoint 750,000 (estimado)
    assert aapl["power_estimated"] is True
    assert aapl["total_buying_power"] >= 750_000
    content = response.content.decode()
    assert "~$" in content  # el render marca la estimación


@pytest.mark.django_db
def test_overview_no_party_filer_is_sp(whale_data, admin_user, client: Client) -> None:
    """F61: filers sin partido agrupados como SIN PARTIDO, nunca '?' gigante."""
    from apps.whales.models import FilerTransaction, WatchedFiler

    ghost = WatchedFiler.objects.create(name="Filer Sin Partido", kind="politician", active=True)
    today = timezone.now().date()
    FilerTransaction.objects.create(
        filer=ghost,
        ticker="AAPL",
        company_name="Apple Inc.",
        side="SELL",
        tx_date=today - timedelta(days=30),
        filing_date=today - timedelta(days=10),
        amount_range="$15,001 - $50,000",
        transaction_id="admin-tx-sp",
    )
    client.force_login(admin_user)
    content = client.get("/admin/whales/").content.decode()
    assert "SIN PARTIDO" in content
    assert ">?</" not in content


@pytest.mark.django_db
def test_overview_v2_nerv_structure(whale_data, admin_user, client: Client) -> None:
    """F61: estructura v2 — paneles NERV, bordes duros, tokens de paleta."""
    client.force_login(admin_user)
    content = client.get("/admin/whales/").content.decode()
    assert "nerv-panel__title" in content
    assert "wh-hero" in content
    assert "border-basis-300" not in content  # tarjetas Unfold redondeadas fuera


@pytest.mark.django_db
def test_roster_short_names(client: Client, admin_user, whale_data) -> None:
    """F61: nombre + un apellido; segundo apellido → inicial."""
    from config.admin_views import _short_name

    assert _short_name("Nancy Pelosi") == "Nancy Pelosi"
    assert _short_name("April McClain Delaney") == "April McClain D."
    assert _short_name("David J. Taylor") == "David J. Taylor"
    client.force_login(admin_user)
    content = client.get("/admin/whales/").content.decode()
    assert "Nancy Pelosi" in content
    assert "#a855f7" not in content  # púrpura Tailwind fuera; tokens NERV
