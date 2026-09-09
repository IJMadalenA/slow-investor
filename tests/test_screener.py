"""Tests del screener cuantitativo (F32): FMP directo + degradación 402/429."""

from __future__ import annotations

from io import StringIO
from typing import Any

import httpx
import pytest
import respx
from django.core.management import call_command
from django.test import override_settings

from apps.market.services import screener as svc

SCREENER_URL = "https://financialmodelingprep.com/stable/company-screener"
METRICS_URL = "https://financialmodelingprep.com/stable/key-metrics-ttm"


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    from django.core.cache import cache

    cache.clear()


@override_settings(FMP_API_KEY="test-fmp-key")
@respx.mock
def test_screen_market_api_side_filters() -> None:
    respx.get(SCREENER_URL).mock(
        return_value=httpx.Response(
            200, json=[{"symbol": "AAPL", "marketCap": 3e12, "price": 200.0}]
        )
    )
    rows = svc.screen_market(limit=100)
    assert rows[0]["symbol"] == "AAPL"
    request = respx.calls[0].request
    url = str(request.url)
    assert "fcfYieldMoreThan=0.08" in url
    assert "debtToEquityLowerThan=1" in url
    assert "revenueGrowthMoreThan=0.1" in url
    assert "grossProfitMarginMoreThan=0.3" in url
    assert "marketCapMoreThan=300000000" in url
    assert "isActivelyTrading=true" in url
    assert "isEtf=false" in url
    assert "exchange=NYSE%2CNASDAQ" in url or "exchange=NYSE" in url
    assert "apikey=test-fmp-key" in url


def test_passes_firewall() -> None:
    """Cortafuegos matemático (F32.3): cap nulo/negativo o D/E negativo = fuera."""
    assert svc._passes_firewall({"marketCapTTM": 1e9, "debtToEquityTTM": 0.5})
    assert svc._passes_firewall({"marketCapTTM": 1e9})
    assert not svc._passes_firewall({"marketCapTTM": None, "debtToEquityTTM": 0.5})
    assert not svc._passes_firewall({"marketCapTTM": 0, "debtToEquityTTM": 0.5})
    assert not svc._passes_firewall({"marketCapTTM": -100.0, "debtToEquityTTM": 0.5})
    assert not svc._passes_firewall({"marketCapTTM": 1e9, "debtToEquityTTM": -0.5})


def test_discard_reasons_are_logged(funnel_logs) -> None:
    """F35.1: cada descarte emite WARN con ticker y primera razón que falla."""
    ok = {
        "marketCapTTM": 1e9,
        "debtToEquityTTM": 0.5,
        "revenueGrowthTTMYoy": 0.2,
        "grossProfitMarginTTM": 0.4,
        "fcfYieldTTM": 0.1,
    }
    assert svc._passes_filters(ok, 50.0, "GOOD")
    assert not any("Descartado" in r.message for r in funnel_logs.records)

    svc._passes_firewall({"marketCapTTM": None}, "ROTO")
    svc._passes_firewall({"marketCapTTM": 1e9, "debtToEquityTTM": -1.0}, "ZOMBIE")
    svc._passes_filters({**ok, "fcfYieldTTM": 0.05}, 50.0, "POOR")
    svc._passes_filters({**ok, "debtToEquityTTM": 9.9}, 50.0, "DEBT")
    svc._passes_filters({**ok, "revenueGrowthTTMYoy": -0.5}, 50.0, "DINO")
    svc._passes_filters({**ok, "grossProfitMarginTTM": 0.01}, 50.0, "THIN")

    messages = [r.message for r in funnel_logs.records if "Descartado" in r.message]
    assert "ROTO - Descartado: market cap no verificable" in messages
    assert "ZOMBIE - Descartado: Debt/Equity negativo" in messages
    assert any(m.startswith("POOR - Descartado: FCF Yield insuficiente") for m in messages)
    assert any(m.startswith("DEBT - Descartado: Debt/Equity alto") for m in messages)
    assert any(m.startswith("DINO - Descartado: crecimiento insuficiente") for m in messages)
    assert any(m.startswith("THIN - Descartado: margen bruto bajo") for m in messages)
    assert all(r.levelname == "WARNING" for r in funnel_logs.records if "Descartado" in r.message)


def test_firewall_rejects_impossible_magnitudes(funnel_logs) -> None:
    """F34.10: shares mal escalados (BUDA, 14,000 vs ~14M) no generan falsos STRONG_BUY."""
    assert not svc._passes_firewall({"marketCapTTM": 125_000, "debtToEquityTTM": 0.33}, "BUDA")
    assert not svc._passes_firewall(
        {"marketCapTTM": 1e9, "debtToEquityTTM": 0.33, "fcfYieldTTM": 23.19}, "BUBBLE"
    )
    # Fronteras exactas: en el límite pasan.
    assert svc._passes_firewall({"marketCapTTM": svc.MARKET_CAP_MIN}, "OKCAP")
    assert svc._passes_firewall({"marketCapTTM": 1e9, "fcfYieldTTM": svc.FCF_YIELD_MAX}, "OKYIELD")

    messages = [r.message for r in funnel_logs.records]
    assert "BUDA - Descartado: market cap imposible (125000)" in messages
    assert any(m.startswith("BUBBLE - Descartado: FCF Yield imposible") for m in messages)
    warnings = [r for r in funnel_logs.records if "imposible" in r.message]
    assert all(r.levelname == "WARNING" for r in warnings)


@override_settings(FMP_API_KEY="test-fmp-key")
@respx.mock
def test_screen_market_degrades_to_post_filter(monkeypatch) -> None:
    monkeypatch.setattr(svc.time, "sleep", lambda s: None)
    respx.get(SCREENER_URL).mock(
        side_effect=[
            httpx.Response(402, text="Premium endpoint"),
            httpx.Response(
                200,
                json=[
                    {"symbol": "GOOD", "marketCap": 5e9, "price": 50.0},
                    {"symbol": "BAD", "marketCap": 2e9, "price": 20.0},
                    {"symbol": "NOCAP", "marketCap": None, "price": 10.0},
                ],
            ),
        ]
    )
    respx.get(
        "https://financialmodelingprep.com/stable/key-metrics-ttm",
        params={"symbol": "GOOD", "apikey": "test-fmp-key"},
    ).mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "fcfYieldTTM": 0.12,
                    "debtToEquityTTM": 0.5,
                    "revenueGrowthTTMYoy": 0.15,
                    "grossProfitMarginTTM": 0.4,
                }
            ],
        )
    )
    respx.get(
        "https://financialmodelingprep.com/stable/key-metrics-ttm",
        params={"symbol": "BAD", "apikey": "test-fmp-key"},
    ).mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "fcfYieldTTM": 0.03,
                    "debtToEquityTTM": 2.0,
                    "revenueGrowthTTMYoy": 0.05,
                    "grossProfitMarginTTM": 0.2,
                }
            ],
        )
    )
    respx.get(
        "https://financialmodelingprep.com/stable/key-metrics-ttm",
        params={"symbol": "NOCAP", "apikey": "test-fmp-key"},
    ).mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "fcfYieldTTM": 0.12,
                    "debtToEquityTTM": 0.5,
                    "revenueGrowthTTMYoy": 0.15,
                    "grossProfitMarginTTM": 0.4,
                }
            ],
        )
    )
    rows = svc.screen_market(limit=100)
    assert [r["symbol"] for r in rows] == ["GOOD"]
    assert rows[0]["fcfYieldTTM"] == 0.12


@override_settings(FMP_API_KEY="test-fmp-key")
@respx.mock
def test_screen_market_total_unavailable() -> None:
    respx.get(SCREENER_URL).mock(
        side_effect=[httpx.Response(402, text="Premium"), httpx.Response(402, text="Premium")]
    )
    with pytest.raises(svc.ScreenerUnavailableError):
        svc.screen_market(limit=100)


@override_settings(FMP_API_KEY="test-fmp-key")
def test_screen_market_command_output(monkeypatch) -> None:
    monkeypatch.setattr(
        "apps.market.management.commands.screen_market.screen_market",
        lambda limit=100: [{"symbol": "AAPL", "marketCap": 3e12}],
    )
    monkeypatch.setattr(
        "apps.market.management.commands.screen_market.enrich_metrics",
        lambda tickers: {
            "AAPL": {
                "fcfYieldTTM": 0.09,
                "debtToEquityTTM": 0.4,
                "grossProfitMarginTTM": 0.45,
                "revenueGrowthTTMYoy": 0.12,
            }
        },
    )
    out = StringIO()
    call_command("screen_market", stdout=out)
    text = out.getvalue()
    assert "JOYAS OCULTAS" in text
    assert "AAPL" in text
    assert "9.0%" in text
    assert "Universo: 100 → Supervivientes: 1" in text


@pytest.mark.django_db
def test_screen_from_universe_applies_filters(monkeypatch) -> None:
    from types import SimpleNamespace

    from apps.filings.models import Company
    from apps.fundamentals.models import Statement
    from apps.market.models import DailyPrice

    monkeypatch.setattr(svc.time, "sleep", lambda s: None)

    def fake_ingest_company(symbol: str):
        company, _ = Company.objects.get_or_create(ticker=symbol)
        return SimpleNamespace(company=company)

    monkeypatch.setattr("apps.filings.services.ingestion.ingest_company", fake_ingest_company)
    monkeypatch.setattr(
        "apps.fundamentals.services.statements.ingest_statements",
        lambda symbol, st, *, period="annual": None,
    )
    monkeypatch.setattr("apps.market.services.prices.ingest_prices", lambda symbol: (0, 0))

    def _seed(
        ticker: str,
        *,
        revenue: float,
        prev: float,
        gross: float,
        liab: float,
        equity: float,
        ocf: float,
        capex: float,
        shares: float,
        price: float,
    ) -> None:
        company, _ = Company.objects.get_or_create(ticker=ticker)
        for period_end, rev in (("2025-09-28", revenue), ("2024-09-28", prev)):
            Statement.objects.create(
                company=company,
                statement_type="income",
                period_end=period_end,
                fiscal_period="FY",
                data={
                    "total_revenue": rev,
                    "total_gross_profit": gross if period_end == "2025-09-28" else gross * 0.9,
                    "weighted_ave_diluted_shares_os": shares,
                },
            )
        Statement.objects.create(
            company=company,
            statement_type="balance",
            period_end="2025-09-28",
            fiscal_period="FY",
            data={"total_liabilities": liab, "total_equity": equity},
        )
        Statement.objects.create(
            company=company,
            statement_type="cash",
            period_end="2025-09-28",
            fiscal_period="FY",
            data={
                "net_cash_from_operating_activities": ocf,
                "purchase_of_plant_property_and_equipment": capex,
            },
        )
        DailyPrice.objects.create(company=company, trade_date="2025-09-28", close=price)

    # GOOD: fcf yield = (120M-20M)/(50M*10) = 0.2 ✓, D/E 0.5 ✓, growth 25% ✓, gross 40% ✓
    # (F34.10: dinero y shares escalados x1e6 para superar el suelo de cap)
    _seed(
        "GOOD",
        revenue=1_000_000_000,
        prev=800_000_000,
        gross=400_000_000,
        liab=500_000_000,
        equity=1_000_000_000,
        ocf=120_000_000,
        capex=20_000_000,
        shares=50_000_000,
        price=10,
    )
    # MEH: fcf yield bajo, D/E alto, sin crecimiento, margen bajo
    _seed(
        "MEH",
        revenue=1_000_000_000,
        prev=1_000_000_000,
        gross=200_000_000,
        liab=1_800_000_000,
        equity=1_000_000_000,
        ocf=10_000_000,
        capex=20_000_000,
        shares=50_000_000,
        price=10,
    )
    # ZOMBIE: equity negativa → D/E < 0; métricas buenas pero la ingesta es basura
    _seed(
        "ZOMBIE",
        revenue=1_000_000_000,
        prev=800_000_000,
        gross=400_000_000,
        liab=500_000_000,
        equity=-1_000_000_000,
        ocf=120_000_000,
        capex=20_000_000,
        shares=50_000_000,
        price=10,
    )

    rows = svc.screen_from_universe(["GOOD", "MEH", "ZOMBIE"])
    assert [r["symbol"] for r in rows] == ["GOOD"]
    assert rows[0]["fcfYieldTTM"] == pytest.approx(0.2)


@pytest.mark.django_db
def test_screen_from_universe_telemetry_and_block(monkeypatch) -> None:
    """Fase 37: la fase screener también alimenta corridas y ledger de bloqueos."""
    from openbb_core.provider.utils.errors import EmptyDataError

    from apps.core.models import IngestionRun
    from apps.core.services.client import UpstreamError
    from apps.filings.models import IngestionBlock

    def sec_vacio(*args, **kwargs):
        raise UpstreamError("fetch failed after 3 attempts") from EmptyDataError("[Empty]")

    monkeypatch.setattr("apps.filings.services.ingestion.ingest_company", sec_vacio)
    monkeypatch.setattr("apps.fundamentals.services.statements.ingest_statements", sec_vacio)
    monkeypatch.setattr("apps.market.services.prices.ingest_prices", sec_vacio)
    # Los demás pasos de FONDO no deben ejecutarse si filings falla? Sí se ejecutan:
    # el runner no corta en cadena; con SEC vacío los statements también fallarán igual.
    rows = svc.screen_from_universe(["GBAB"])
    assert rows == []
    assert IngestionBlock.objects.filter(ticker="GBAB", reason="SEC_VACIO").exists()
    run = IngestionRun.objects.get(ticker="GBAB")
    assert run.total_steps == 5
    assert run.ok_steps == 0


@pytest.mark.django_db
def test_enrich_metrics_from_db(monkeypatch) -> None:
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement
    from apps.market.models import DailyPrice

    company = Company.objects.create(ticker="AAPL")
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end="2025-09-28",
        fiscal_period="FY",
        data={
            "total_revenue": 1_000_000_000,
            "total_gross_profit": 400_000_000,
            "weighted_ave_diluted_shares_os": 100_000_000,
        },
    )
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end="2025-09-28",
        fiscal_period="FY",
        data={"total_liabilities": 500_000_000, "total_equity": 1_000_000_000},
    )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end="2025-09-28",
        fiscal_period="FY",
        data={
            "net_cash_from_operating_activities": 120_000_000,
            "purchase_of_plant_property_and_equipment": 20_000_000,
        },
    )
    DailyPrice.objects.create(company=company, trade_date="2025-09-28", close=150.0)
    out = svc.enrich_metrics(["AAPL"])
    assert out["AAPL"]["grossProfitMarginTTM"] == pytest.approx(0.4)
    assert out["AAPL"]["debtToEquityTTM"] == pytest.approx(0.5)
    assert out["AAPL"]["marketCapTTM"] == pytest.approx(15_000_000_000.0)
    assert out["AAPL"]["fcfYieldTTM"] == pytest.approx(100_000_000 / 15_000_000_000.0, abs=1e-6)


@pytest.mark.django_db
def test_enrich_metrics_null_close_and_zero_shares_do_not_crash(monkeypatch) -> None:
    """F34.9: fila de precio corrupta (close=None) o shares=0 → cap None, sin TypeError."""
    monkeypatch.setattr(svc, "dei_shares_outstanding", lambda cik: None)
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement
    from apps.market.models import DailyPrice

    def seed(ticker: str, shares_value: int | None) -> Company:
        company = Company.objects.create(ticker=ticker)
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end="2025-09-28",
            fiscal_period="FY",
            data={
                "total_revenue": 1000,
                "total_gross_profit": 400,
                "weighted_ave_diluted_shares_os": shares_value,
            },
        )
        Statement.objects.create(
            company=company,
            statement_type="balance",
            period_end="2025-09-28",
            fiscal_period="FY",
            data={"total_liabilities": 500, "total_equity": 1000},
        )
        Statement.objects.create(
            company=company,
            statement_type="cash",
            period_end="2025-09-28",
            fiscal_period="FY",
            data={
                "net_cash_from_operating_activities": 120,
                "purchase_of_plant_property_and_equipment": 20,
            },
        )
        return company

    broken = seed("ROTO", 100)
    zero = seed("CERO", 0)
    DailyPrice.objects.create(company=broken, trade_date="2025-09-28", close=None)
    DailyPrice.objects.create(company=zero, trade_date="2025-09-28", close=50.0)

    out = svc.enrich_metrics(["ROTO", "CERO"])
    # Firewall F32.3: cap no verificable → la empresa desaparece del dict, sin TypeError.
    assert "ROTO" not in out
    assert "CERO" not in out


@pytest.mark.django_db
def test_enrich_metrics_firewall_drops_null_market_cap(monkeypatch) -> None:
    """Sin precio local ni shares no hay cap verificable: la tabla lo omite (NTNX/RGEN)."""
    monkeypatch.setattr(svc, "dei_shares_outstanding", lambda cik: None)
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement

    company = Company.objects.create(ticker="NTNX")
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end="2025-09-28",
        fiscal_period="FY",
        data={"total_revenue": 1000, "total_gross_profit": 400},
    )
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end="2025-09-28",
        fiscal_period="FY",
        data={"total_liabilities": 500, "total_equity": 1000},
    )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end="2025-09-28",
        fiscal_period="FY",
        data={
            "net_cash_from_operating_activities": 120,
            "purchase_of_plant_property_and_equipment": 20,
        },
    )
    assert svc.enrich_metrics(["NTNX"]) == {}


@override_settings(FMP_API_KEY="test-fmp-key")
def test_screen_market_command_universe_file(tmp_path, monkeypatch) -> None:
    universe = tmp_path / "universe.txt"
    universe.write_text("AAPL\n# comentario\n  msft\n")
    monkeypatch.setattr(
        "apps.market.management.commands.screen_market.screen_from_universe",
        lambda tickers: [
            {
                "symbol": "AAPL",
                "fcfYieldTTM": 0.09,
                "debtToEquityTTM": 0.4,
                "grossProfitMarginTTM": 0.45,
                "revenueGrowthTTMYoy": 0.12,
                "marketCapTTM": 3e12,
            }
        ],
    )
    monkeypatch.setattr(
        "apps.market.management.commands.screen_market.enrich_metrics",
        lambda tickers: {
            "AAPL": {
                "fcfYieldTTM": 0.09,
                "debtToEquityTTM": 0.4,
                "grossProfitMarginTTM": 0.45,
                "revenueGrowthTTMYoy": 0.12,
            }
        },
    )
    out = StringIO()
    call_command("screen_market", universe_file=str(universe), stdout=out)
    text = out.getvalue()
    assert "Universo local: 2 tickers" in text
    assert "JOYAS OCULTAS" in text
    assert "AAPL" in text
    assert "Universo: 2 → Supervivientes: 1" in text


DEI_URL = (
    "https://data.sec.gov/api/xbrl/companyconcept/CIK0001858985"
    "/dei/EntityCommonStockSharesOutstanding.json"
)


def _seed_onon() -> Any:
    """ONON (F37.1): income IFRS 20-F sin ningún campo de shares."""
    from apps.filings.models import Company
    from apps.fundamentals.models import Statement
    from apps.market.models import DailyPrice

    company = Company.objects.create(ticker="ONON", cik="0001858985")
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={"total_revenue": 2_318_000_000, "total_gross_profit": 1_300_000_000},
    )
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={"total_liabilities": 500_000_000, "total_equity": 1_500_000_000},
    )
    Statement.objects.create(
        company=company,
        statement_type="cash",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={
            "net_cash_from_operating_activities": 400_000_000,
            "purchase_of_plant_property_and_equipment": 50_000_000,
        },
    )
    DailyPrice.objects.create(company=company, trade_date="2025-12-31", close=40.0)
    return company


@pytest.mark.django_db
@respx.mock
@pytest.mark.usefixtures("real_dei_via_respx")
def test_dei_fallback_fills_missing_shares_cap() -> None:
    """F37.1/ONON: shares ausentes → dei de portada x precio local; yield sobre ese cap."""
    respx.get(DEI_URL).mock(
        return_value=httpx.Response(
            200,
            json={"units": {"shares": [{"end": "2025-12-31", "val": 312_500_000, "form": "20-F"}]}},
        )
    )
    company = _seed_onon()
    metrics = svc._db_metrics(company)
    assert metrics is not None
    assert metrics["marketCapTTM"] == 40.0 * 312_500_000
    assert metrics["fcfYieldTTM"] == pytest.approx(350_000_000 / (40.0 * 312_500_000), abs=1e-9)


@pytest.mark.django_db
@respx.mock
def test_dei_cap_still_gated_by_firewall() -> None:
    """El fallback no salta el cortafuegos: FCF yield bajo sigue descartando."""
    respx.get(DEI_URL).mock(
        return_value=httpx.Response(200, json={"units": {"shares": [{"val": 500_000_000}]}})
    )
    out = svc.enrich_metrics(["ONON"])
    # fcf yield = 350M/(40*500M) = 1.75% < 8%: el firewall manda — sin falsos positivos.
    assert "ONON" not in out


@pytest.mark.django_db
@pytest.mark.parametrize("payload", [{}, {"units": {}}, {"units": {"shares": []}}, "basura"])
@respx.mock
def test_dei_fallback_rejects_garbage(payload) -> None:
    """Respuesta sin unidades = sin cap; el firewall descarta como siempre."""
    respx.get(DEI_URL).mock(return_value=httpx.Response(200, json=payload))
    company = _seed_onon()
    metrics = svc._db_metrics(company)
    assert metrics is not None
    assert metrics["marketCapTTM"] is None


def test_dei_shares_rejects_nonfinite_and_bad_cik(monkeypatch) -> None:
    """NaN/Inf → sin cap; CIK vacío/basura → sin red."""
    from apps.filings.services import dei_shares as mod

    monkeypatch.setattr(
        mod,
        "fetch_cached",
        lambda key, fetcher, **kw: {"units": {"shares": [{"val": float("inf")}]}},
    )
    assert mod.dei_shares_outstanding("1858985") is None
    monkeypatch.setattr(
        mod,
        "fetch_cached",
        lambda key, fetcher, **kw: {"units": {"shares": [{"val": float("nan")}]}},
    )
    assert mod.dei_shares_outstanding("1858985") is None
    monkeypatch.setattr(mod, "httpx", None)  # si toca la red, revienta el test
    assert mod.dei_shares_outstanding(None) is None
    assert mod.dei_shares_outstanding("") is None
    assert mod.dei_shares_outstanding("no-cik") is None


@pytest.mark.django_db
def test_dei_error_keeps_cap_none(monkeypatch) -> None:
    """SEC caída → cap None, nunca lanza, descarte como hoy."""
    from apps.filings.services import dei_shares as mod

    def boom() -> dict[str, Any]:
        raise RuntimeError("network down")

    monkeypatch.setattr(mod, "fetch_cached", lambda key, fetcher, **kw: boom())
    company = _seed_onon()
    metrics = svc._db_metrics(company)
    assert metrics is not None
    assert metrics["marketCapTTM"] is None
