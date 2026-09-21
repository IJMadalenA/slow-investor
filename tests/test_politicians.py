"""Tests de la ingesta de políticos (F56.c-v2: scraper soberano curl_cffi)."""

from __future__ import annotations

import io
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import call_command

from apps.filings.models import Company
from apps.whales.models import FilerTransaction, WatchedFiler
from apps.whales.services.ingest_politicians import (
    deterministic_tx_id,
    ingest_politicians,
    map_trade,
)

# Fixtures con el schema REAL verificado contra el BFF (56.c-v2, live).
RAW_POLITICIAN = {"_politicianId": "P000197", "firstName": "Nancy", "lastName": "Pelosi"}
RAW_ISSUER = {"issuerName": "NVIDIA CORP", "issuerTicker": "NVDA:US"}
RAW_BUY = {
    "_txId": 10000066643,
    "txType": "purchase",
    "txDate": "2026-08-01",
    "pubDate": "2026-08-20T21:15:27Z",
    "value": 15000,
    "price": 120.5,
    "chamber": "house",
    "owner": "self",
    "politician": RAW_POLITICIAN,
    "issuer": RAW_ISSUER,
}
RAW_SELL = {
    **RAW_BUY,
    "_txId": 10000066644,
    "txType": "sell",
    "issuer": {**RAW_BUY["issuer"], "issuerTicker": "googl:us"},
}
RAW_EXCHANGE = {
    **RAW_BUY,
    "_txId": 10000066645,
    "txType": "exchange",
    "issuer": {**RAW_BUY["issuer"], "issuerTicker": "XOM:US"},
}
RAW_NO_TICKER = {**RAW_BUY, "_txId": 10000066646, "issuer": {"issuerName": "sin ticker"}}
RAW_NO_ID = {k: v for k, v in RAW_BUY.items() if k != "_txId"} | {
    "issuer": {**RAW_BUY["issuer"], "issuerTicker": "MSFT:US"}
}


@pytest.fixture
def pelosi(db) -> WatchedFiler:
    return WatchedFiler.objects.get(name="Nancy Pelosi", kind="politician")


def _patch_scraper(monkeypatch, rows: list[dict], *, fail=False):
    def fake_scrape(page=1, page_size=100):
        if fail:
            return None  # contrato: None = scraper roto
        return rows if page == 1 else []

    monkeypatch.setattr(
        "apps.whales.services.scrapers.capitol_trades.scrape_capitol_trades", fake_scrape
    )


# --- mapper puro ---


def test_map_trade_purchase_normalized() -> None:
    mapped = map_trade(RAW_BUY)
    assert mapped is not None
    assert mapped["side"] == "BUY"
    assert mapped["ticker"] == "NVDA"
    assert mapped["tx_date"] == "2026-08-01"
    assert mapped["filing_date"] == "2026-08-20"  # pubDate
    assert mapped["amount_range"] == "$15,000"
    assert mapped["transaction_id"] == "10000066643"
    assert mapped["raw"] is RAW_BUY  # raw_ref conserva el payload crudo


def test_map_trade_sell_and_exchange_and_no_ticker() -> None:
    sell = map_trade(RAW_SELL)
    assert sell is not None
    assert sell["side"] == "SELL"
    assert sell["ticker"] == "GOOGL"  # sufijo :US pelado y upper
    assert map_trade(RAW_EXCHANGE) is None  # exchange fuera de la señal v1
    assert map_trade(RAW_NO_TICKER) is None


def test_map_trade_fallback_deterministic_id() -> None:
    a = map_trade(RAW_NO_ID)
    b = map_trade(dict(RAW_NO_ID))
    assert a is not None
    assert b is not None
    assert a["transaction_id"] == b["transaction_id"]  # determinista
    assert a["transaction_id"].startswith("sha-")
    assert a["amount_range"] == "$15,000"  # valor formateado del feed
    assert deterministic_tx_id(["x"]) != deterministic_tx_id(["y"])


# --- ciclo de ingesta ---


def test_ingest_matches_roster_and_persists(pelosi, monkeypatch) -> None:
    _patch_scraper(monkeypatch, [RAW_BUY, RAW_SELL, RAW_EXCHANGE, RAW_NO_TICKER])
    from apps.whales.services.ingest_politicians import ingest_politicians

    result = ingest_politicians(days=90)

    assert result["status"] == "ok"
    assert result["ingested"] == 2  # buy + sell; exchange y no-ticker fuera
    rows = FilerTransaction.objects.filter(filer=pelosi)
    assert rows.count() == 2
    assert {r.side for r in rows} == {"BUY", "SELL"}
    pelosi.refresh_from_db()
    assert pelosi.external_id == "P000197"  # external_id asignado en la primera ingesta


def test_ingest_strict_idempotency(pelosi, monkeypatch) -> None:
    _patch_scraper(monkeypatch, [RAW_BUY, RAW_BUY])
    from apps.whales.services.ingest_politicians import ingest_politicians

    first = ingest_politicians(days=90)
    assert first["ingested"] == 1
    second = ingest_politicians(days=90)
    assert second["ingested"] == 0
    assert second["updated"] == 1
    assert FilerTransaction.objects.count() == 1


def test_ingest_unknown_politician_counted_not_created(pelosi, monkeypatch) -> None:
    unknown_trade = {
        **RAW_BUY,
        "_txId": 10000066699,
        "politician": {"_politicianId": "PX", "firstName": "Desconocido", "lastName": "Trader"},
    }
    _patch_scraper(monkeypatch, [unknown_trade])
    from apps.whales.services.ingest_politicians import ingest_politicians

    result = ingest_politicians(days=90)
    assert result["unknown_politicians"] == 1
    assert result["ingested"] == 0
    assert FilerTransaction.objects.count() == 0


def test_ingest_scraper_failure_is_defensive(pelosi, monkeypatch) -> None:
    _patch_scraper(monkeypatch, [RAW_BUY], fail=True)
    from apps.whales.services.ingest_politicians import ingest_politicians

    result = ingest_politicians(days=90)
    assert result["status"] == "fetch_failed"
    assert result["ingested"] == 0


def test_ingest_empty_scraper_is_ok_empty(pelosi, monkeypatch) -> None:
    _patch_scraper(monkeypatch, [])
    from apps.whales.services.ingest_politicians import ingest_politicians

    result = ingest_politicians(days=90)
    assert result["status"] == "ok_empty"
    assert result["ingested"] == 0


def test_ingest_paginates_until_short_page(pelosi, monkeypatch) -> None:
    """Página llena (100) continúa; la corta (2) corta el bucle."""

    pages_called: list[int] = []

    def fake_scrape(page=1, page_size=100):
        pages_called.append(page)
        base = 100_000 * page
        n = 100 if page == 1 else 2
        return [
            {
                **RAW_BUY,
                "_txId": base + i,
                "politician": {**RAW_POLITICIAN, "_politicianId": "P000197"},
            }
            for i in range(n)
        ]

    import apps.whales.services.ingest_politicians as mod

    monkeypatch.setattr(
        "apps.whales.services.scrapers.capitol_trades.scrape_capitol_trades", fake_scrape
    )
    # la fixture pelosi ya creó la fila del roster; parcheamos también el mapa
    # de nombres? No — matching real: todas las filas son Nancy Pelosi ✓
    result = mod.ingest_politicians(days=90)
    assert pages_called == [1, 2]  # la página 2 es corta → fin
    assert result["ingested"] == 102


# --- comando ---


@pytest.mark.django_db
def test_command_without_rows_is_clean(db, monkeypatch) -> None:
    import apps.whales.services.ingest_politicians as mod

    monkeypatch.setattr(
        mod,
        "ingest_politicians",
        lambda days=90, pages=10: {
            "status": "fetch_failed",
            "ingested": 0,
            "updated": 0,
            "unknown_politicians": 0,
            "fetched": 0,
        },
    )
    buffer = io_string()
    call_command("ingest_politicians", stdout=buffer)
    assert "fetch_failed" in buffer.getvalue()


@pytest.mark.django_db
def test_command_with_data_and_filter(pelosi, monkeypatch) -> None:
    import apps.whales.services.ingest_politicians as mod
    from apps.whales.management.commands import ingest_politicians as cmd

    _patch_scraper(monkeypatch, [RAW_BUY, RAW_SELL])
    monkeypatch.setattr(cmd, "ingest_politicians", mod.ingest_politicians)
    monkeypatch.setattr(mod, "ingest_politicians", mod.ingest_politicians)

    buffer = io_string()
    call_command("ingest_politicians", days=90, stdout=buffer)
    assert "ingested 2" in buffer.getvalue()

    buffer = io_string()
    call_command("ingest_politicians", politician="Pelosi", stdout=buffer)
    assert "NVDA" in buffer.getvalue() or "GOOGL" in buffer.getvalue()


def io_string():

    return io.StringIO()


# --- ramas de servicio y scraper (barra de cobertura 56.c-v2) ---


def test_map_trade_without_politician_name_or_tx_date() -> None:
    no_name = {**RAW_BUY, "politician": {"firstName": "", "lastName": ""}}
    assert map_trade(no_name) is None
    no_date = {**RAW_BUY, "txDate": ""}
    assert map_trade(no_date) is None


@pytest.mark.django_db
def test_ingest_survives_scraper_raising(pelosi, monkeypatch) -> None:
    """Defensa en profundidad: si el scraper lanzase, el adaptador lo traga."""

    def raiser(page=1, page_size=100):
        raise RuntimeError("boom")

    monkeypatch.setattr(
        "apps.whales.services.scrapers.capitol_trades.scrape_capitol_trades", raiser
    )
    from apps.whales.services.ingest_politicians import ingest_politicians

    result = ingest_politicians(days=90)
    assert result["status"] == "fetch_failed"
    assert result["ingested"] == 0


def test_scraper_bff_success(tmp_path, monkeypatch) -> None:
    """BFF 200 → filas crudas tal cual, sin tocar RSC ni forense."""
    import apps.whales.services.scrapers.capitol_trades as ct

    monkeypatch.chdir(tmp_path)  # el log forense del repo no debe interferir

    class FakeSession:
        def __init__(self, *a, **kw):
            self.cookies = {}

        def get(self, url, **kwargs):
            assert "bff.capitoltrades.com" in url
            return SimpleNamespace(status_code=200, text="", json=lambda: [RAW_BUY])

    monkeypatch.setattr(ct, "_session", lambda: FakeSession())
    monkeypatch.setattr(ct, "_session_warmup", lambda s: None)

    rows = ct.scrape_capitol_trades(page=1, page_size=100)
    assert rows == [RAW_BUY]
    assert not ct.DEBUG_LOG.exists() or "bff_http" not in ct.DEBUG_LOG.read_text()


def test_scraper_bff_down_rsc_success(tmp_path, monkeypatch) -> None:
    """BFF 503 → RSC devuelve filas embebidas y se extraen."""
    import apps.whales.services.scrapers.capitol_trades as ct

    long_rows = json.dumps(
        [
            {"txDate": "2026-08-01", "_txId": 7, "issuerName": "X", "extra": "pad" * 12},
            {"txDate": "2026-08-02", "_txId": 8, "issuerName": "Y", "extra": "pad" * 12},
        ]
    )
    flight = f"2:{long_rows}"

    class FakeSession:
        def __init__(self, *a, **kw):
            self.cookies = {}

        def get(self, url, **kwargs):
            if "bff" in url:
                return SimpleNamespace(status_code=503, text="gateway down", json=dict)
            return SimpleNamespace(status_code=200, text=flight, json=dict)

    monkeypatch.setattr(ct, "_session", lambda: FakeSession())
    monkeypatch.setattr(ct, "_session_warmup", lambda s: None)
    monkeypatch.chdir(tmp_path)

    rows = ct.scrape_capitol_trades(page=1, page_size=100)
    assert rows
    assert rows[0]["txDate"] == "2026-08-01"


def test_scraper_total_failure_dumps_forensics(tmp_path, monkeypatch) -> None:
    """Ambos candidatos caen → None + volcado forense en storage/debug."""
    import apps.whales.services.scrapers.capitol_trades as ct

    class FakeSession:
        def __init__(self, *a, **kw):
            self.cookies = {}

        def get(self, url, **kwargs):
            return SimpleNamespace(status_code=503, text="down", json=dict)

    monkeypatch.setattr(ct, "_session", lambda: FakeSession())
    monkeypatch.setattr(ct, "_session_warmup", lambda s: None)
    monkeypatch.chdir(tmp_path)

    assert ct.scrape_capitol_trades(page=1) is None
    log = tmp_path / "storage" / "debug" / "capitol_trades_last_error.log"
    assert log.exists()
    assert "bff_http_503" in log.read_text()
    assert "rsc_http_503" in log.read_text()


def test_scraper_network_exception_dumps_forensics(tmp_path, monkeypatch) -> None:
    import apps.whales.services.scrapers.capitol_trades as ct

    def raiser(url, **kwargs):
        raise RuntimeError("connection refused")

    class FakeSession:
        def __init__(self, *a, **kw):
            self.cookies = {}

        def get(self, url, **kwargs):
            return raiser(url, **kwargs)

    monkeypatch.setattr(ct, "_session", lambda: FakeSession())
    monkeypatch.setattr(ct, "_session_warmup", lambda s: None)
    monkeypatch.chdir(tmp_path)

    assert ct.scrape_capitol_trades() is None
    log = tmp_path / "storage" / "debug" / "capitol_trades_last_error.log"
    assert "bff_network_error" in log.read_text()


def test_session_builds_chrome_impersonator(monkeypatch) -> None:
    """_session construye Session de curl_cffi con impersonate chrome124."""
    import apps.whales.services.scrapers.capitol_trades as ct

    captured = {}

    def fake_session_cls(*args, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(get=lambda *a, **k: None)

    monkeypatch.setattr(ct_requests(), "Session", staticmethod(fake_session_cls))
    ct._session()
    assert captured.get("impersonate") == "chrome124"


def ct_requests():
    from curl_cffi import requests

    return requests


def test_session_warmup_swallows_site_failure(monkeypatch) -> None:
    """El warmup del site puede fallar sin bloquear la ingesta."""
    import apps.whales.services.scrapers.capitol_trades as ct

    class BoomSession:
        def get(self, *a, **kw):
            raise RuntimeError("site caído")

    ct._session_warmup(BoomSession())  # no lanza


def test_scraper_bff_non_json_falls_back_to_rsc(tmp_path, monkeypatch) -> None:
    """BFF 200 pero payload no-JSON → forense bff_non_json + intento RSC."""
    import apps.whales.services.scrapers.capitol_trades as ct

    class FakeSession:
        def __init__(self):
            self.cookies = {}

        def get(self, url, **kwargs):
            if "bff" in url:
                return SimpleNamespace(
                    status_code=200,
                    text="<html>no json</html>",
                    json=lambda: (_ for _ in ()).throw(ValueError("bad")),
                )
            return SimpleNamespace(status_code=200, text="", json=dict)

    monkeypatch.setattr(ct, "_session", lambda: FakeSession())
    monkeypatch.setattr(ct, "_session_warmup", lambda s: None)
    monkeypatch.chdir(tmp_path)

    assert ct.scrape_capitol_trades(page=1) == []  # RSC 200 sin filas → vacío legítimo
    log = tmp_path / "storage" / "debug" / "capitol_trades_last_error.log"
    assert "bff_non_json" in log.read_text()


def test_extract_rsc_skips_malformed_segments() -> None:
    import json as json_mod

    from apps.whales.services.scrapers.capitol_trades import _extract_from_rsc

    long_valid = json_mod.dumps([{"txDate": "2026-08-01", "_txId": 7}] * 3)
    body = f"garbage [malformed {{ json {long_valid} more"
    rows = _extract_from_rsc(body)
    assert rows
    assert rows[0]["txDate"] == "2026-08-01"


def test_forensic_dump_oserror_is_silently_tolerated(tmp_path, monkeypatch) -> None:
    """Si storage/debug no se puede escribir, el scraper sigue devolviendo."""
    import apps.whales.services.scrapers.capitol_trades as ct

    class LockedPath:
        parent = SimpleNamespace(mkdir=lambda *a, **k: None)

        def exists(self):
            return False

        def read_text(self, errors="replace"):
            raise PermissionError("locked")

        def write_text(self, *a, **kw):
            raise PermissionError("locked")

    class FakeSession:
        def __init__(self):
            self.cookies = {}

        def get(self, url, **kwargs):
            return SimpleNamespace(status_code=503, text="down", json=dict)

    monkeypatch.setattr(ct, "_session", lambda: FakeSession())
    monkeypatch.setattr(ct, "_session_warmup", lambda s: None)
    monkeypatch.setattr(ct, "DEBUG_LOG", LockedPath())

    assert ct.scrape_capitol_trades(page=1) is None  # no lanza aunque el dump falle


def test_resolve_index_json_non_list_names_ignored(db, monkeypatch) -> None:
    """Items no-dict o sin .xml del index se ignoran sin explotar."""
    import json as json_mod

    import apps.whales.services.ingest_13f as mod
    from apps.whales.models import WatchedFiler

    WatchedFiler.objects.get_or_create(
        kind="superinvestor", cik="0001067983", defaults={"name": "Berkshire Hathaway"}
    )

    weird = {"directory": {"item": ["texto-plano", 42, {"name": "tabla.xml"}, {"other": 1}]}}
    monkeypatch.setattr(mod, "_fetch_text", lambda url: json_mod.dumps(weird))
    urls = mod.resolve_info_tables("0001067983", "0001193125-26-352200")
    assert urls
    assert urls[0].endswith("/tabla.xml")


# --- F56.e.1: parser del widget, top_politicians y seed ---


def test_extract_top_politicians_from_real_fixture() -> None:
    """Fixture con el HTML real: 201 políticos, Ro Khanna #1 por actividad."""
    from apps.whales.services.scrapers.capitol_trades import extract_top_politicians

    fixture = Path("tests/fixtures/capitol_trades_trades_page.html")
    html = fixture.read_text(encoding="utf-8")
    politicians = extract_top_politicians(html)

    assert len(politicians) == 201
    assert politicians[0]["name"] == "Ro Khanna"
    assert politicians[0]["count_trades"] == 13_774
    assert politicians[0]["external_id"]  # todos con external_id
    # orden desc por count_trades
    counts = [p["count_trades"] for p in politicians]
    assert counts == sorted(counts, reverse=True)
    # sin duplicados por external_id
    ids = [p["external_id"] for p in politicians]
    assert len(ids) == len(set(ids))


def test_extract_top_politicians_blocked_page_returns_empty() -> None:
    from apps.whales.services.scrapers.capitol_trades import extract_top_politicians

    assert extract_top_politicians("<html>429 rate limited</html>") == []
    assert extract_top_politicians("") == []


def test_top_politicians_percent_cut(monkeypatch) -> None:
    import apps.whales.services.scrapers.capitol_trades as ct

    roster = [
        {"external_id": f"P{i}", "name": f"Pol {i}", "count_trades": 1000 - i} for i in range(10)
    ]
    monkeypatch.setattr(ct, "fetch_politicians_widget", lambda: roster)

    top = ct.top_politicians(percent=20)
    assert len(top) == 2  # 20% de 10
    assert top[0]["name"] == "Pol 0"  # rankeo desc por actividad


def test_top_politicians_blocked_returns_empty(monkeypatch) -> None:
    import apps.whales.services.scrapers.capitol_trades as ct

    monkeypatch.setattr(ct, "fetch_politicians_widget", list)
    assert ct.top_politicians(percent=15) == []


@pytest.mark.django_db
def test_seed_top_politicians_idempotent(monkeypatch, capsys) -> None:
    from apps.whales.models import WatchedFiler

    roster = [
        {"external_id": "P1", "name": "Nancy Pelosi", "count_trades": 900},
        {"external_id": "P2", "name": "Brand New Trader", "count_trades": 500},
    ]
    monkeypatch.setattr(
        "apps.whales.services.scrapers.capitol_trades.top_politicians", lambda percent=15: roster
    )
    call_command("seed_top_politicians", stdout=io_string())
    count_after_first = WatchedFiler.objects.filter(kind="politician", active=True).count()
    call_command("seed_top_politicians", stdout=io_string())  # 2ª corrida idempotente

    pelosi = WatchedFiler.objects.get(kind="politician", name="Nancy Pelosi")
    assert pelosi.external_id == "P1"  # actualiza la filer existente del seed 0005
    assert WatchedFiler.objects.filter(kind="politician", external_id="P2").exists()
    # 2ª corrida: mismos filers, cero duplicados (adopción por nombre)
    assert WatchedFiler.objects.filter(kind="politician", active=True).count() == count_after_first


# --- F56.e.4: alpha v1 en el scoreboard ---


@pytest.mark.django_db
def test_signal_returns_matured_and_pending(pelosi, db) -> None:
    """Con precios sembrados: matured con retorno exacto; sin futuro: pending."""
    from datetime import date, timedelta

    from apps.filings.models import Company
    from apps.market.models import DailyPrice
    from apps.whales.services.scoreboard import _signal_returns

    company = Company.objects.create(ticker="ALFA", cik="0000000901")
    signal_date = date.today() - timedelta(days=60)
    for offset in (-2, 0, 30, 60):
        DailyPrice.objects.create(
            company=company,
            trade_date=signal_date + timedelta(days=offset),
            close=100.0 + offset * 0.5,
        )
    out = _signal_returns("ALFA", signal_date)
    assert out["status"] == "matured"
    assert out["entry"] == 100.0  # close en el día de la señal
    assert out["return_30d"] == pytest.approx((115.0 - 100.0) / 100.0 * 100, abs=0.5)


@pytest.mark.django_db
def test_signal_returns_pending_without_prices(pelosi, db) -> None:
    from datetime import date, timedelta

    from apps.whales.services.scoreboard import _signal_returns

    out = _signal_returns("NOPRICE", date.today() - timedelta(days=60))
    assert out["status"] == "pending"
    assert out["entry"] is None


@pytest.mark.django_db
def test_scoreboard_includes_alpha_fields(pelosi, db) -> None:
    from datetime import date, timedelta

    from apps.filings.models import Company
    from apps.market.models import DailyPrice
    from apps.whales.services.scoreboard import filer_scoreboard

    company = Company.objects.create(ticker="BETA", cik="0000000902")
    signal_date = date.today() - timedelta(days=60)
    for offset in (0, 30):
        DailyPrice.objects.create(
            company=company,
            trade_date=signal_date + timedelta(days=offset),
            close=50.0,
        )
    FilerTransaction.objects.create(
        filer=pelosi,
        ticker="BETA",
        company_name="Beta Corp",
        side="BUY",
        tx_date=signal_date,
        filing_date=signal_date + timedelta(days=20),
        amount_range="$1,001 - $15,000",
        transaction_id="alpha-1",
    )

    board = filer_scoreboard()
    pelosi_row = next(r for r in board if r["filer"] == "Nancy Pelosi")
    assert pelosi_row["signals_matured"] == 1
    assert pelosi_row["avg_return_30d"] == 0.0  # 50 → 50 = 0%


# --- F56.e.7: Comité Top-25 con metadatos institucionales ---


def test_top_25_seeded_with_metadata(db) -> None:
    """Los 25 existen tras migrar; spot-check de metadatos exactos."""
    pelosi = WatchedFiler.objects.get(kind="politician", name__iexact="Nancy Pelosi")
    assert pelosi.party == "D"
    assert pelosi.chamber == "House"
    assert pelosi.state == "CA"
    assert "LEAPS" in pelosi.notes

    moody = WatchedFiler.objects.get(kind="politician", name__iexact="Ashley Moody")
    assert moody.chamber == "Executive"
    assert moody.party == "R"
    assert moody.state == "FL"

    assert WatchedFiler.objects.filter(kind="politician").count() >= 25
    comite = WatchedFiler.objects.filter(notes__icontains="Financial Services")
    assert comite.count() >= 3  # McCormick, Gottheimer, Davidson, Steil


def test_top_25_seed_is_idempotent(db) -> None:
    """Re-ejecutar la función de seed no duplica ni altera PKs."""
    import importlib
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "seed_top_25_migration",
        "apps/whales/migrations/0009_seed_top_25_politicians.py",
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    from apps.whales.models import WatchedFiler

    before = list(
        WatchedFiler.objects.filter(
            kind="politician", name__in=[e["name"] for e in module.TOP_25]
        ).values_list("pk", flat=True)
    )

    class FakeApps:
        def get_model(self, app_label, model_name):
            return WatchedFiler

    module.seed_top_25(FakeApps(), None)  # idempotencia: 2ª y 3ª ejecución
    module.seed_top_25(FakeApps(), None)

    after = list(
        WatchedFiler.objects.filter(
            kind="politician", name__in=[e["name"] for e in module.TOP_25]
        ).values_list("pk", flat=True)
    )
    assert len(after) == len(set(after)) == 25  # 25 filers, 0 duplicados
    assert set(after) >= set(before)  # los PKs previos se conservan


def test_ingest_lastname_fallback_for_nickname_variants(pelosi, db, monkeypatch) -> None:
    """56.c-v3: el feed rota variantes de nombre ("David" vs "Dave") y a veces
    manda politicianId=None — el apellido único en el roster matchea igual."""

    dave = WatchedFiler.objects.get_or_create(
        kind="politician", name="Dave McCormick", defaults={"active": True, "cik": None}
    )[0]
    trade = {
        "_txId": 10000099001,
        "txType": "purchase",
        "txDate": "2026-08-10",
        "pubDate": "2026-08-25T12:00:00Z",
        "value": 250000,
        "owner": "self",
        "politician": {"firstName": "David", "lastName": "McCormick"},  # sin _politicianId
        "issuer": {"issuerName": "COMPASS MINERALS", "issuerTicker": "CMP:US"},
    }

    import apps.whales.services.ingest_politicians as mod

    monkeypatch.setattr(
        "apps.whales.services.scrapers.capitol_trades.scrape_capitol_trades",
        lambda page=1, page_size=100: [trade],
    )

    result = mod.ingest_politicians(days=90)
    assert result["unknown_politicians"] == 0
    assert result["ingested"] == 1
    row = FilerTransaction.objects.get(transaction_id="10000099001")
    assert row.filer == dave


# --- F53/F56.e.9: endpoints del universo y ensure-data ---


@pytest.mark.django_db
def test_universe_endpoint_dedupe(client, db) -> None:
    """Unión dedupe de las fuentes: watchlist + veredictos + survivors."""
    from apps.core.services.margin_watch import WATCHLIST_PATH
    from apps.market.models import SweepSurvivor

    company = WatchedFiler.objects.create(
        kind="politician", name="Dedup Tester", cik=None, active=True
    )
    del company
    c = Company.objects.create(ticker="UNIV", cik="0000000951")
    from apps.supply_chain.models import TribunalVerdict

    TribunalVerdict.objects.create(
        company=c,
        source="hunt",
        verdict="BUY",
        rationale="r",
        model="deepseek/deepseek-v4-flash",
    )
    c2 = Company.objects.create(ticker="SWEEP", cik="0000000952", sic="3674")
    SweepSurvivor.objects.create(company=c2, swept_at=date.today(), fcf_yield=0.1)

    original = WATCHLIST_PATH.read_text(encoding="utf-8")
    WATCHLIST_PATH.write_text('{"tickers": ["AAPL", "UNIV"]}', encoding="utf-8")
    try:
        response = client.get("/api/v1/universe")
        assert response.status_code == 200
        body = response.json()
        # UNIV: watchlist + veredicto (dedupe) · SWEEP: sweep · AAPL: watchlist
        assert set(body["tickers"]) >= {"UNIV", "SWEEP", "AAPL"}
        assert body["total"] == len(body["tickers"])
        assert body["sources"]["verdicts_180d"] >= 1
    finally:
        WATCHLIST_PATH.write_text(original, encoding="utf-8")


@pytest.mark.django_db
def test_ensure_data_endpoint(monkeypatch, client, db) -> None:
    from apps.core.services import pipeline as pipeline_mod

    monkeypatch.setattr(pipeline_mod, "ensure_data", lambda ticker: [])
    response = client.post("/api/v1/companies/GOOD/ensure-data")
    assert response.status_code == 200
    assert response.json() == {"ticker": "GOOD", "ok": True, "errors": []}

    monkeypatch.setattr(pipeline_mod, "ensure_data", lambda ticker: ["prices: down"])
    response = client.post("/api/v1/companies/GOOD/ensure-data")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert "prices: down" in body["errors"]


@pytest.mark.django_db
def test_universe_survives_failing_sources(monkeypatch) -> None:
    """D3-style: fuentes caídas se omiten con warning — nunca lanza."""
    from apps.core.services import universe as uni

    monkeypatch.setattr(
        "apps.core.services.margin_watch.build_watchlist",
        lambda: (_ for _ in ()).throw(RuntimeError("watchlist caída")),
    )

    # TribunalVerdict se importa dentro de la función: parchear el manager
    # del modelo real funciona porque el import lo resuelve al mismo objeto.
    from apps.supply_chain.models import TribunalVerdict as VerdictModel

    class BoomManager:
        def filter(self, *a, **kw):
            raise RuntimeError("db down")

    monkeypatch.setattr(VerdictModel, "objects", SimpleNamespace(all=BoomManager()))

    result = uni.active_universe()
    assert "tickers" in result
    assert "sources" in result


@pytest.mark.django_db
def test_error_alert_endpoint_sends_telegram(monkeypatch) -> None:
    """F56.e.9: errores de workflows n8n → Telegram con detalles."""
    from apps.core.services import alerts as alerts_svc

    sent = {}

    def fake_send(text):
        sent["text"] = text
        return True

    monkeypatch.setattr(alerts_svc, "send_telegram_alert", fake_send)

    from django.test import Client

    response = Client().post(
        "/api/v1/alerts/error",
        data=json.dumps(
            {
                "workflow": "1 - Universe Ingestion",
                "node": "Ensure Data",
                "error": "upstream timeout for RDDT",
                "ticker": "RDDT",
            }
        ),
        content_type="application/json",
    )
    assert response.status_code == 200
    assert response.json()["sent"] is True
    assert "🔴 ERROR · 1 - Universe Ingestion" in sent["text"]
    assert "RDDT" in sent["text"]


@pytest.mark.django_db
def test_error_alert_endpoint_without_telegram_config(monkeypatch) -> None:
    from apps.core.services import alerts as alerts_svc

    monkeypatch.setattr(alerts_svc, "send_telegram_alert", lambda text: False)
    from django.test import Client

    response = Client().post(
        "/api/v1/alerts/error",
        data=json.dumps({"workflow": "wf", "node": "n", "error": "e"}),
        content_type="application/json",
    )
    assert response.status_code == 200
    assert response.json()["sent"] is False


# --- Fase 1: radar de políticos enfocados ------------------------------------


@pytest.mark.django_db
def test_focus_trade_sends_telegram_alert(pelosi, monkeypatch) -> None:
    """Fase 1: un trade NUEVO de un filer focus dispara digest Telegram con
    side, ticker, filer y tramo — la señal fresca llega sola."""
    pelosi.focus = True
    pelosi.save(update_fields=["focus"])
    from apps.core.services import alerts as alerts_svc

    sent: list[str] = []
    monkeypatch.setattr(alerts_svc, "send_telegram_alert", lambda t: sent.append(t) or True)
    _patch_scraper(monkeypatch, [RAW_BUY])

    result = ingest_politicians(days=90)

    assert result["ingested"] == 1
    assert len(sent) == 1
    assert "Pelosi" in sent[0]
    assert "NVDA" in sent[0]
    assert "BUY" in sent[0]


@pytest.mark.django_db
def test_non_focus_trade_sends_no_alert(pelosi, monkeypatch) -> None:
    """Fase 1: filer sin focus → la ingesta persiste pero el Telegram calla."""
    pelosi.focus = False  # el seed 0010 la deja en True: este test es el contra-caso
    pelosi.save(update_fields=["focus"])
    from apps.core.services import alerts as alerts_svc

    sent: list[str] = []
    monkeypatch.setattr(alerts_svc, "send_telegram_alert", lambda t: sent.append(t) or True)
    _patch_scraper(monkeypatch, [RAW_BUY])

    result = ingest_politicians(days=90)

    assert result["ingested"] == 1
    assert sent == []


@pytest.mark.django_db
def test_focus_duplicate_update_sends_no_alert(pelosi, monkeypatch) -> None:
    """Fase 1: solo lo NUEVO alerta — la re-corrida idempotente no repite."""
    pelosi.focus = True
    pelosi.save(update_fields=["focus"])
    from apps.core.services import alerts as alerts_svc

    sent: list[str] = []
    monkeypatch.setattr(alerts_svc, "send_telegram_alert", lambda t: sent.append(t) or True)
    _patch_scraper(monkeypatch, [RAW_BUY])

    first = ingest_politicians(days=90)
    second = ingest_politicians(days=90)

    assert first["ingested"] == 1
    assert second["ingested"] == 0
    assert second["updated"] == 1
    assert len(sent) == 1  # solo la primera corrida


@pytest.mark.django_db
def test_focus_alert_failure_does_not_break_ingest(pelosi, monkeypatch) -> None:
    """Fase 1: el Telegram caído jamás rompe la ingesta (best-effort)."""
    pelosi.focus = True
    pelosi.save(update_fields=["focus"])
    from apps.core.services import alerts as alerts_svc

    def explode(text):
        raise RuntimeError("telegram caído")

    monkeypatch.setattr(alerts_svc, "send_telegram_alert", explode)
    _patch_scraper(monkeypatch, [RAW_BUY])

    result = ingest_politicians(days=90)

    assert result["status"] == "ok"
    assert result["ingested"] == 1
    assert FilerTransaction.objects.count() == 1
