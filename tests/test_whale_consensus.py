"""Tests del consenso de ballenas (F56.d)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.test import Client

from apps.filings.models import Company, InsiderTransaction
from apps.whales.models import Filer13FHolding, FilerTransaction, WatchedFiler
from apps.whales.services.consensus import get_whale_consensus, whale_note

TODAY = date.today()


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(ticker="WALE", cik="0000000801", name="Whale Corp")


def _insider(company: Company, reporter: str, value: float, days_ago: int = 10) -> None:
    InsiderTransaction.objects.create(
        company=company,
        reporter_name=reporter,
        transaction_date=TODAY - timedelta(days=days_ago),
        total_value=value,
        shares=100,
        price_per_share=1,
        accession_number=f"acc-{reporter}-{value}-{days_ago}",
        row_index=0,
    )


def _politician_buy(name: str, ticker: str, days_ago: int = 5) -> None:
    filer = WatchedFiler.objects.get_or_create(
        kind="politician", name=name, defaults={"active": True, "cik": None}
    )[0]
    FilerTransaction.objects.create(
        filer=filer,
        ticker=ticker,
        company_name="Whale Corp",
        side="BUY",
        tx_date=TODAY - timedelta(days=days_ago),
        filing_date=TODAY - timedelta(days=max(days_ago - 20, 0)),
        amount_range="$1,001 - $15,000",
        transaction_id=f"tx-{name}-{ticker}-{days_ago}",
    )


def _super_buy(name: str, ticker: str, quarter: str, shares: int) -> WatchedFiler:
    from apps.filings.models import Company

    filer = WatchedFiler.objects.get_or_create(
        kind="superinvestor",
        name=name,
        defaults={"active": True, "cik": "0000000802"},
    )[0]
    issuer = Company.objects.filter(ticker=ticker).first()
    Filer13FHolding.objects.create(
        filer=filer,
        quarter=quarter,
        issuer_name="WHALE CORP" if issuer is None else issuer.name,
        cusip="000000801",
        shares=shares,
        value_usd=shares * 10,
        issuer_ticker=ticker if issuer else "",
    )
    return filer


# --- consenso cruzado ---


@pytest.mark.django_db
def test_full_cross_source_consensus(company) -> None:
    """Las tres fuentes activas: conteos, cluster y buying power."""
    _insider(company, "CEO", 60_000)
    _insider(company, "CFO", 40_000)
    _super_buy("Berkshire Hathaway", "WALE", "2026Q1", 100)
    _super_buy("Berkshire Hathaway", "WALE", "2026Q2", 250)  # ADDED
    _politician_buy("Nancy Pelosi", "WALE")

    out = get_whale_consensus("WALE", days=90)

    assert out["ticker"] == "WALE"
    assert out["has_cluster"] is True  # 2 reporteros, $100k ≥ $10k
    assert out["insiders"]["count"] == 2
    assert out["superinvestors"]["count"] == 1
    assert out["politicians"]["count"] == 1
    # whale_count = reporteros insiders (2) + filers 13F (1) + políticos (1)
    assert out["whale_count"] == 4
    assert out["total_buying_power"] == pytest.approx(100_000 + 2_500)


@pytest.mark.django_db
def test_partial_sources_tolerated(company) -> None:
    """Solo insiders presentes: 13F y políticos en cero sin explotar."""
    _insider(company, "CEO", 60_000)
    out = get_whale_consensus("WALE", days=90)
    assert out["insiders"]["count"] == 1
    assert out["superinvestors"]["count"] == 0
    assert out["politicians"]["count"] == 0
    assert out["has_cluster"] is False  # 1 reportero < 2
    assert out["whale_count"] == 1


@pytest.mark.django_db
def test_empty_ticker_returns_zeroed(company) -> None:
    out = get_whale_consensus("VOID1", days=90)
    assert out["whale_count"] == 0
    assert out["total_buying_power"] == 0
    assert out["has_cluster"] is False


# --- reglas de cluster ---


@pytest.mark.django_db
def test_cluster_requires_two_reporters(company) -> None:
    _insider(company, "CEO", 60_000)
    _insider(company, "CEO", 40_000)  # mismo reportero dos veces
    out = get_whale_consensus("WALE", days=90)
    assert out["has_cluster"] is False


@pytest.mark.django_db
def test_cluster_requires_min_value(company) -> None:
    _insider(company, "CEO", 5_000)
    _insider(company, "CFO", 4_000)  # $9k < $10k
    out = get_whale_consensus("WALE", days=90)
    assert out["has_cluster"] is False


@pytest.mark.django_db
def test_window_excludes_old_buys(company) -> None:
    _insider(company, "CEO", 60_000, days_ago=10)
    _insider(company, "CFO", 40_000, days_ago=120)  # fuera de la ventana
    out = get_whale_consensus("WALE", days=90)
    assert out["insiders"]["count"] == 1
    assert out["has_cluster"] is False


# --- whale_note (inyección MAGI) ---


@pytest.mark.django_db
def test_whale_note_empty_without_signal(company) -> None:
    assert whale_note("WALE") == ""


@pytest.mark.django_db
def test_whale_note_flag_format_with_signal(company) -> None:
    _insider(company, "CEO", 60_000)
    note = whale_note("WALE")
    assert note.startswith("[SYSTEM FLAG: WHALE CONSENSUS x1]")
    assert "insiders 1x" in note


# --- superficie REST y scoreboard ---


@pytest.mark.django_db
def test_consensus_endpoint(company) -> None:
    client = Client()
    response = client.get("/api/v1/whales/consensus/WALE?days=90")
    assert response.status_code == 200
    body = response.json()
    assert body["ticker"] == "WALE"
    assert client.get("/api/v1/whales/consensus/WALE?days=0").status_code == 422


@pytest.mark.django_db
def test_scoreboard_stub_ranks_signals(company) -> None:
    from apps.whales.services.scoreboard import filer_scoreboard

    _politician_buy("Nancy Pelosi", "WALE")
    _politician_buy("Nancy Pelosi", "WALE", days_ago=6)
    _super_buy("Berkshire Hathaway", "WALE", "2026Q1", 100)
    _super_buy("Berkshire Hathaway", "WALE", "2026Q2", 250)

    board = filer_scoreboard()
    assert board[0]["filer"] == "Nancy Pelosi"
    assert board[0]["signals"] == 2
    berk = next(r for r in board if r["filer"] == "Berkshire Hathaway")
    assert berk["signals"] == 1
    assert "2026Q2" in berk["detail"]


# --- ramas restantes de consensus.py ---


@pytest.mark.django_db
def test_superinvestor_delta_requires_resolved_ticker(company) -> None:
    """Holdings sin issuer_ticker (13F sin resolver) no participan."""
    filer = _super_buy("Fundsmith LLP", "WALE", "2026Q2", 100)
    # ty no resuelve la relación inversa: conteo vía manager directo
    holding = Filer13FHolding.objects.filter(filer=filer).first()
    assert holding is not None
    Filer13FHolding.objects.filter(pk=holding.pk).update(issuer_ticker="")
    out = get_whale_consensus("WALE", days=90)
    assert out["superinvestors"]["count"] == 0


@pytest.mark.django_db
def test_whale_note_mentions_all_three_sources(company) -> None:
    """La nota del MAGI cita a las tres fuentes cuando todas tienen señal."""
    _insider(company, "CEO", 60_000)
    _insider(company, "CFO", 40_000)
    _super_buy("Berkshire Hathaway", "WALE", "2026Q1", 100)
    _super_buy("Berkshire Hathaway", "WALE", "2026Q2", 250)
    _politician_buy("Nancy Pelosi", "WALE")

    note = whale_note("WALE")

    assert "insiders 2x" in note
    assert "superinvestors 1x (Berkshire Hathaway)" in note
    assert "politicians 1x (Nancy Pelosi)" in note
    assert "CLUSTER INSIDER" in note


# --- B3: micro-cobertura de fronteras ---


@pytest.mark.django_db
def test_consensus_endpoint_rejects_upper_bound(client) -> None:
    assert client.get("/api/v1/whales/consensus/WALE?days=366").status_code == 422


@pytest.mark.django_db
def test_politician_sell_excluded_from_consensus(company) -> None:
    """El consenso agrega COMPRAS — un SELL no es señal de ballena."""
    filer = WatchedFiler.objects.get_or_create(
        kind="politician", name="Nancy Pelosi", defaults={"active": True, "cik": None}
    )[0]
    FilerTransaction.objects.create(
        filer=filer,
        ticker="WALE",
        company_name="Whale Corp",
        side="SELL",
        tx_date=TODAY - timedelta(days=3),
        filing_date=TODAY,
        amount_range="$1,001 - $15,000",
        transaction_id="sell-1",
    )
    out = get_whale_consensus("WALE", days=90)
    assert out["politicians"]["count"] == 0
    assert out["whale_count"] == 0


@pytest.mark.django_db
def test_superinvestor_exited_not_counted_as_buying(company) -> None:
    """EXITED (estaba en Q1, fuera en Q2) no es compra."""
    filer = WatchedFiler.objects.create(
        kind="superinvestor", cik="0000000911", name="Exiter Capital"
    )
    issuer = Company.objects.get(ticker="WALE")
    Filer13FHolding.objects.create(
        filer=filer,
        quarter="2026Q1",
        issuer_name=issuer.name,
        cusip="000000801",
        shares=100,
        value_usd=1000,
        issuer_ticker="WALE",
    )
    # Otro holding en Q2: fuerza latest=Q2 y convierte WALE en EXITED (D8:
    # con un solo trimestre el delta lo clasificaría NEW — semántica distinta).
    Filer13FHolding.objects.create(
        filer=filer,
        quarter="2026Q2",
        issuer_name="OTHER CORP",
        cusip="000000999",
        shares=50,
        value_usd=500,
        issuer_ticker="OTHR",
    )
    out = get_whale_consensus("WALE", days=90)
    assert out["superinvestors"]["count"] == 0
    assert out["whale_count"] == 0


def test_resolver_empty_name_returns_none(db) -> None:
    from apps.whales.services.ingest_13f import resolve_issuer_ticker

    assert resolve_issuer_ticker("") is None
    assert resolve_issuer_ticker("   ") is None


@pytest.mark.django_db
def test_scoreboard_zero_signals_still_lists_filers(company) -> None:
    from apps.whales.services.scoreboard import filer_scoreboard

    WatchedFiler.objects.get_or_create(
        kind="superinvestor", cik="0000000921", defaults={"name": "Quiet Capital"}
    )
    board = filer_scoreboard()
    quiet = next(r for r in board if r["filer"] == "Quiet Capital")
    assert quiet["signals"] == 0


@pytest.mark.django_db
def test_unknown_baseline_listed_but_not_counted(company) -> None:
    """D8: filer sin baseline del trimestre previo — visible, sin contar."""
    _super_buy("Scion Asset Management", "WALE", "2026Q2", 100)  # único trimestre

    out = get_whale_consensus("WALE", days=90)

    sup = out["superinvestors"]
    assert sup["filers"][0]["action"] == "UNKNOWN_BASELINE"
    assert sup["count"] == 0  # no es señal confirmada
    assert out["whale_count"] == 0  # inflar el consenso era el bug D8
    note = whale_note("WALE")
    assert note == ""  # sin señal confirmada → sin flag al MAGI
