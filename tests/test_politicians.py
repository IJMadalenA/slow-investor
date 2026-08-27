"""Tests de la ingesta de políticos (F56.c: STOCK Act vía Capitol Trades)."""

from __future__ import annotations

import httpx
import pytest
from django.core.management import call_command

from apps.whales.models import FilerTransaction, WatchedFiler
from apps.whales.services.ingest_politicians import deterministic_tx_id, map_trade

RAW_BUY = {
    "txId": "tx-001",
    "txType": "buy",
    "txDate": "2026-08-01T00:00:00",
    "filingDate": "2026-08-20",
    "amount": "$1,001 - $15,000",
    "politician": {"politicianId": "P1", "firstName": "Nancy", "lastName": "Pelosi"},
    "issuer": {"issuerName": "NVIDIA CORP", "tradingSymbol": "NVDA"},
}
RAW_SELL = {
    **RAW_BUY,
    "txId": "tx-002",
    "txType": "sell",
    "issuer": {**RAW_BUY["issuer"], "tradingSymbol": "googl"},
}
RAW_EXCHANGE = {
    **RAW_BUY,
    "txId": "tx-003",
    "txType": "exchange",
    "issuer": {**RAW_BUY["issuer"], "tradingSymbol": "XOM"},
}
RAW_NO_TICKER = {**RAW_BUY, "txId": "tx-004", "issuer": {"issuerName": "sin ticker"}}
RAW_NO_ID = {k: v for k, v in RAW_BUY.items() if k != "txId"} | {
    "issuer": {**RAW_BUY["issuer"], "tradingSymbol": "MSFT"}
}


@pytest.fixture
def pelosi(db) -> WatchedFiler:
    return WatchedFiler.objects.get(name="Nancy Pelosi", kind="politician")


def _patch_fetch(monkeypatch, rows: list[dict], *, key="test-key", fail=False):
    import apps.whales.services.ingest_politicians as mod

    monkeypatch.setattr(mod, "get_api_key", lambda: key)

    def fake_fetch(api_key, days=90):
        assert api_key == key
        if fail:
            raise RuntimeError("network down")  # nunca debe escapar
        return rows, 0

    monkeypatch.setattr(mod, "fetch_trades", fake_fetch)


# --- mapper puro ---


def test_map_trade_buy_normalized() -> None:
    mapped = map_trade(RAW_BUY)
    assert mapped is not None
    assert mapped["side"] == "BUY"
    assert mapped["ticker"] == "NVDA"  # upper-case
    assert mapped["tx_date"] == "2026-08-01"
    assert mapped["amount_range"] == "$1,001 - $15,000"
    assert mapped["transaction_id"] == "tx-001"
    assert mapped["raw"] is RAW_BUY  # raw_ref conserva el payload crudo


def test_map_trade_sell_and_exchange_and_no_ticker() -> None:
    sell = map_trade(RAW_SELL)
    assert sell is not None
    assert sell["side"] == "SELL"
    assert map_trade(RAW_EXCHANGE) is None  # exchange fuera de la señal v1
    assert map_trade(RAW_NO_TICKER) is None


def test_map_trade_fallback_deterministic_id() -> None:
    a = map_trade(RAW_NO_ID)
    b = map_trade(dict(RAW_NO_ID))
    assert a is not None
    assert b is not None
    assert a["transaction_id"] == b["transaction_id"]  # determinista
    assert a["transaction_id"].startswith("sha-")
    assert deterministic_tx_id(["x"]) != deterministic_tx_id(["y"])


# --- ciclo de ingesta ---


def test_ingest_without_key_is_defensive(db, monkeypatch) -> None:
    import apps.whales.services.ingest_politicians as mod

    monkeypatch.setattr(mod, "get_api_key", lambda: "")
    monkeypatch.setattr(
        mod,
        "fetch_trades",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("sin key no hay red")),
    )
    result = mod.ingest_politicians(days=30)
    assert result == {"status": "skipped_no_key", "ingested": 0}


def test_ingest_matches_roster_and_persists(pelosi, monkeypatch) -> None:
    _patch_fetch(monkeypatch, [RAW_BUY, RAW_SELL, RAW_EXCHANGE, RAW_NO_TICKER])
    from apps.whales.services.ingest_politicians import ingest_politicians

    result = ingest_politicians(days=90)

    assert result["status"] == "ok"
    assert result["ingested"] == 2  # buy + sell; exchange y no-ticker fuera
    rows = FilerTransaction.objects.filter(filer=pelosi)
    assert rows.count() == 2
    assert {r.side for r in rows} == {"BUY", "SELL"}
    pelosi.refresh_from_db()
    assert pelosi.external_id == "P1"  # external_id asignado en la primera ingesta


def test_ingest_strict_idempotency(pelosi, monkeypatch) -> None:
    _patch_fetch(monkeypatch, [RAW_BUY, RAW_BUY])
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
        "txId": "tx-009",
        "politician": {"politicianId": "PX", "firstName": "Desconocido", "lastName": "Trader"},
    }
    _patch_fetch(monkeypatch, [unknown_trade])
    from apps.whales.services.ingest_politicians import ingest_politicians

    result = ingest_politicians(days=90)
    assert result["unknown_politicians"] == 1
    assert result["ingested"] == 0
    assert FilerTransaction.objects.count() == 0


def test_ingest_network_failure_is_defensive(pelosi, monkeypatch) -> None:
    _patch_fetch(monkeypatch, [], fail=True)
    from apps.whales.services.ingest_politicians import ingest_politicians

    result = ingest_politicians(days=90)
    assert result["status"] == "fetch_failed"
    assert result["ingested"] == 0


# --- comando ---


@pytest.mark.django_db
def test_command_without_key_is_clean(db, monkeypatch) -> None:
    import apps.whales.services.ingest_politicians as mod

    monkeypatch.setattr(mod, "get_api_key", lambda: "")
    buffer = io_string()
    call_command("ingest_politicians", stdout=buffer)
    assert "CAPITOL_TRADES_API_KEY" in buffer.getvalue()


@pytest.mark.django_db
def test_command_with_data_and_filter(pelosi, monkeypatch) -> None:
    import apps.whales.services.ingest_politicians as mod

    _patch_fetch(monkeypatch, [RAW_BUY, RAW_SELL])

    real = mod.ingest_politicians
    cmd_mod = "apps.whales.management.commands.ingest_politicians"
    monkeypatch.setattr(f"{cmd_mod}.ingest_politicians", real)
    monkeypatch.setattr(mod, "ingest_politicians", real)  # binding de handle()

    buffer = io_string()
    call_command("ingest_politicians", days=90, stdout=buffer)
    out = buffer.getvalue()
    assert "ingested 2" in out

    buffer = io_string()
    call_command("ingest_politicians", politician="Pelosi", stdout=buffer)
    assert "NVDA" in buffer.getvalue() or "GOOGL" in buffer.getvalue()


def io_string():
    import io

    return io.StringIO()


# --- Cuerpos reales de get_api_key/fetch_trades (sin patch de funciones) ---


def test_get_api_key_reads_env(monkeypatch) -> None:
    import apps.whales.services.ingest_politicians as mod

    monkeypatch.setenv("CAPITOL_TRADES_API_KEY", "  clave-secreta  ")
    assert mod.get_api_key() == "clave-secreta"  # strip incluido
    monkeypatch.delenv("CAPITOL_TRADES_API_KEY", raising=False)
    assert mod.get_api_key() == ""


def test_fetch_trades_real_pagination_and_error(monkeypatch) -> None:
    """Paginación real: página corta corta el loop; HTTP 500 → respuesta parcial."""
    import apps.whales.services.ingest_politicians as mod

    class FakeResp:
        def __init__(self, status, payload, url="http://x"):
            self.status = status
            self._payload = payload
            self._url = url

        def raise_for_status(self):
            if self.status >= 400:
                request = httpx.Request("GET", self._url)
                raise httpx.HTTPStatusError(
                    "boom", request=request, response=httpx.Response(500, request=request)
                )

        def json(self):
            return self._payload

    pages = {
        1: FakeResp(200, [{"txId": f"t{i}"} for i in range(100)]),  # página llena
        2: FakeResp(200, [{"txId": "t100"}]),  # página corta → fin
    }
    seen_urls = []

    def fake_get(url, **kwargs):
        assert "startTxDate" in kwargs["params"]
        assert kwargs["headers"]["x-api-key"] == "k"
        seen_urls.append(url)
        page = int(kwargs["params"]["page"])
        return pages.get(page, FakeResp(500, {}, url=url))

    monkeypatch.setattr(mod.httpx, "get", fake_get)
    rows, _ = mod.fetch_trades("k", days=90)
    assert len(rows) == 101

    # Servidor 500 → respuesta parcial sin lanzar.
    monkeypatch.setattr(mod.httpx, "get", lambda url, **kw: FakeResp(500, {}))
    rows2, _ = mod.fetch_trades("k", days=90)
    assert rows2 == []


def test_ingest_real_body_with_fetch_patched_by_http(monkeypatch, pelosi) -> None:
    """El cuerpo completo de ingest_politicians vía httpx mockeado (no funciones)."""
    import apps.whales.services.ingest_politicians as mod

    payload = [
        {
            "txId": "tx-real-1",
            "txType": "buy",
            "txDate": "2026-08-01",
            "filingDate": "2026-08-20",
            "amount": "$15,001 - $50,000",
            "politician": {"politicianId": "P1", "firstName": "Nancy", "lastName": "Pelosi"},
            "issuer": {"issuerName": "NVIDIA CORP", "tradingSymbol": "NVDA"},
        }
    ]

    class FakeResp:
        status = 200

        def raise_for_status(self):
            return None

        def json(self):
            return payload

    monkeypatch.setattr(mod.httpx, "get", lambda url, **kw: FakeResp())
    monkeypatch.setenv("CAPITOL_TRADES_API_KEY", "k")
    result = mod.ingest_politicians(days=30)
    assert result["ingested"] == 1
    row = FilerTransaction.objects.get(transaction_id="tx-real-1")
    assert row.ticker == "NVDA"
    assert row.raw_ref["txId"] == "tx-real-1"


def test_transaction_str(pelosi, db) -> None:
    FilerTransaction.objects.create(
        filer=pelosi,
        ticker="NVDA",
        company_name="NVIDIA CORP",
        side="BUY",
        tx_date="2026-08-01",
        filing_date="2026-08-20",
        amount_range="$1,001 - $15,000",
        transaction_id="str-1",
    )
    row = FilerTransaction.objects.get(transaction_id="str-1")
    assert "Pelosi" in str(row)
    assert "NVDA" in str(row)
