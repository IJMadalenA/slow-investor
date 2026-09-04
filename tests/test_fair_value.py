"""Tests del ancla de la realidad (Fase 41: valor relativo + precio objetivo).

Sector sintético DB-seeded: 9 peers en SIC 3820 con múltiplos exactos
(PE 10-18, EV/EBITDA 5-13, FCF yield 4%-12%) → medianas deterministas
14 / 9 / 8%. Cero mocks en las fórmulas.
"""

from __future__ import annotations

import httpx
import pytest
import respx
from django.core.cache import cache
from django.test import Client

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.market.services import fair_value as fv

SIC = "3820"
DEI_CIK = "0000012345"
DEI_URL = (
    f"https://data.sec.gov/api/xbrl/companyconcept/CIK{int(DEI_CIK):010d}"
    "/dei/EntityCommonStockSharesOutstanding.json"
)


@pytest.fixture(autouse=True)
def _isolated_cache():
    """Las medianas viven 24h en cache: limpiar entre tests o contaminan."""
    cache.clear()
    yield
    cache.clear()


def _company(ticker: str, sic: str = SIC) -> Company:
    return Company.objects.create(ticker=ticker, sic=sic)


def _statements(
    company: Company,
    *,
    eps: float | None,
    ebitda: float | None,
    fcf: float | None,
    net_debt: float = 0.0,
    shares: float = 10.0,
) -> None:
    from apps.fundamentals.models import Statement

    if eps is not None:
        Statement.objects.create(
            company=company,
            statement_type="income",
            period_end="2025-12-31",
            fiscal_period="FY",
            data={
                "diluted_eps": eps,
                "weighted_ave_diluted_shares_os": shares,
                "total_operating_income": ebitda,
            },
        )
    Statement.objects.create(
        company=company,
        statement_type="balance",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={
            "total_liabilities": net_debt + 100.0,
            "cash_and_equivalents": 100.0,
            "total_equity": 500.0,
        },
    )
    if fcf is not None:
        Statement.objects.create(
            company=company,
            statement_type="cash",
            period_end="2025-12-31",
            fiscal_period="FY",
            data={
                "net_cash_from_operating_activities": fcf + 20.0,
                "purchase_of_plant_property_and_equipment": 20.0,
            },
        )


def _price(company: Company, close: float) -> None:
    DailyPrice.objects.create(company=company, trade_date="2026-08-20", close=close)


def _seed_sector() -> None:
    """9 peers: PE=i+10, EV/EBITDA=i+5 (net debt 0), FCF yield=(i+4)% — mcap $1000."""
    for i in range(9):
        peer = _company(f"PEER{i}")
        _price(peer, 100.0)
        _statements(
            peer,
            eps=100.0 / (10 + i),  # PE = 10+i
            ebitda=1000.0 / (5 + i),  # EV/EBITDA = 5+i (EV=mcap=1000)
            fcf=1000.0 * (4 + i) / 100.0,  # yield = (4+i)%
        )


@pytest.mark.django_db
def test_sector_key_from_sic_prefix() -> None:
    assert fv.sector_key(Company(sic="3820")) == "38"
    assert fv.sector_key(Company(sic="")) == "unknown"


@pytest.mark.django_db
def test_quick_metrics_computes_multiples() -> None:
    company = _company("ONE")
    _price(company, 50.0)
    _statements(company, eps=2.0, ebitda=125.0, fcf=40.0)
    metrics = fv.quick_metrics(company)
    assert metrics["pe"] == pytest.approx(25.0)
    # EV = 50*10 + (100-100) = 500 → /125 = 4.0
    assert metrics["ev_to_ebitda"] == pytest.approx(4.0)
    assert metrics["fcf_yield"] == pytest.approx(0.08)


@pytest.mark.django_db
def test_sector_medians_deterministic_and_excludes_self() -> None:
    _seed_sector()
    target = _company("TARGET")
    _price(target, 50.0)
    _statements(target, eps=2.0, ebitda=125.0, fcf=64.0)  # PE 25 fuera de curva

    excluidas = fv.sector_medians("38", exclude_ticker="TARGET")
    assert excluidas["pe"] == pytest.approx(14.0)  # mediana de 10..18
    assert excluidas["ev_to_ebitda"] == pytest.approx(9.0)  # mediana de 5..13
    assert excluidas["fcf_yield"] == pytest.approx(0.08)  # mediana de 4%..12%

    # Sin exclusión, el propio TARGET (PE 25) desplaza la mediana: 10 muestras.
    inclusiva = fv.sector_medians("38")
    assert inclusiva["pe"] == pytest.approx(14.5)


@pytest.mark.django_db
def test_sector_medians_requires_min_samples() -> None:
    for i in range(fv.MIN_SAMPLES - 1):
        peer = _company(f"SHORT{i}")
        _price(peer, 100.0)
        _statements(peer, eps=5.0, ebitda=None, fcf=None)
    result = fv.sector_medians(SIC)
    assert result["pe"] is None  # 7 muestras < MIN_SAMPLES
    assert result["ev_to_ebitda"] is None
    assert result["fcf_yield"] is None


@pytest.mark.django_db
def test_financial_companies_excluded_from_their_own_group() -> None:
    for i in range(10):
        bank = _company(f"BANK{i}", sic="6020")
        _price(bank, 100.0)
        _statements(bank, eps=5.0, ebitda=200.0, fcf=80.0)
    result = fv.sector_medians("60")
    assert result == {"pe": None, "ev_to_ebitda": None, "fcf_yield": None}


@pytest.mark.django_db
def test_fair_value_median_of_three_anchors() -> None:
    _seed_sector()
    target = _company("TARGET")
    _price(target, 50.0)
    _statements(target, eps=2.0, ebitda=125.0, fcf=64.0, net_debt=125.0)

    out = fv.fair_value("target")  # normaliza a mayúsculas
    assert out["price"] == 50.0
    # ancla FCF:   (64/10) / 0.08 = 80
    assert out["anchors"]["fcf"] == pytest.approx(80.0)
    # ancla P/E:   2 x 14 = 28
    assert out["anchors"]["pe"] == pytest.approx(28.0)
    # ancla EV:    (125 x 9 - 125) / 10 = 100
    assert out["anchors"]["ev_ebitda"] == pytest.approx(100.0)
    assert out["fair_price"] == pytest.approx(80.0)  # mediana de {28, 80, 100}
    assert out["upside_pct"] == pytest.approx(60.0)
    assert not any("ancla" in w for w in out["warnings"])
    assert out["vs_sector"]["pe"] == {"value": pytest.approx(25.0), "sector_median": 14.0}
    assert out["vs_sector"]["fcf_yield"]["sector_median"] == pytest.approx(0.08)


@pytest.mark.django_db
def test_fair_value_single_anchor_warns() -> None:
    _seed_sector()
    target = _company("LONELY")
    _price(target, 50.0)
    # Sin cash statement (no FCF ni EBITDA completo) y sin operating income → solo P/E.
    from apps.fundamentals.models import Statement

    Statement.objects.create(
        company=target,
        statement_type="income",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={"diluted_eps": 2.0, "weighted_ave_diluted_shares_os": 10.0},
    )
    Statement.objects.create(
        company=target,
        statement_type="balance",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={"total_liabilities": 100.0, "cash_and_equivalents": 100.0},
    )
    out = fv.fair_value("LONELY")
    assert list(out["anchors"]) == ["pe"]
    assert out["fair_price"] == pytest.approx(28.0)
    assert any("ancla única" in w for w in out["warnings"])


@pytest.mark.django_db
def test_fair_value_overpriced_negative_upside() -> None:
    _seed_sector()
    target = _company("RICH")
    _price(target, 400.0)  # muy por encima del ancla ~80
    _statements(target, eps=2.0, ebitda=125.0, fcf=64.0, net_debt=125.0)
    out = fv.fair_value("RICH")
    assert out["upside_pct"] is not None
    assert out["upside_pct"] < 0


@pytest.mark.django_db
def test_fair_value_without_price_or_statements() -> None:
    _seed_sector()
    _company("NAKED")
    out = fv.fair_value("NAKED")
    assert out["fair_price"] is None
    assert out["upside_pct"] is None
    assert any("sin precio local" in w for w in out["warnings"])
    # Sin precio el cálculo retorna antes de evaluar anclas.
    assert "anchors" in out


@pytest.mark.django_db
def test_fair_value_bank_gets_no_anchor() -> None:
    bank = _company("BANKX", sic="6020")
    _price(bank, 100.0)
    _statements(bank, eps=5.0, ebitda=200.0, fcf=80.0)
    out = fv.fair_value("BANKX")
    assert out["anchors"] == {}
    assert out["fair_price"] is None
    assert any("financiero" in w for w in out["warnings"])


@pytest.mark.django_db
def test_fair_value_unknown_ticker_raises() -> None:
    with pytest.raises(ValueError, match="no ingerida"):
        fv.fair_value("GHOST")


@pytest.mark.django_db
@respx.mock
@pytest.mark.usefixtures("real_dei_via_respx")
def test_dei_fallback_enables_anchors_for_ifrs_ticker() -> None:
    """F41/D2: income IFRS sin shares → portada SEC (dei) completa las anclas."""
    respx.get(DEI_URL).mock(
        return_value=httpx.Response(
            200,
            json={"units": {"shares": [{"end": "2025-12-31", "val": 10.0, "form": "20-F"}]}},
        )
    )
    _seed_sector()
    target = Company.objects.create(ticker="IFRSX", sic=SIC, cik=DEI_CIK)
    _price(target, 50.0)
    # Income sin ningún campo de shares (caso ONON), pero con EPS y operating income.
    from apps.fundamentals.models import Statement

    Statement.objects.create(
        company=target,
        statement_type="income",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={"diluted_eps": 2.0, "total_operating_income": 125.0},
    )
    Statement.objects.create(
        company=target,
        statement_type="balance",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={"total_liabilities": 225.0, "cash_and_equivalents": 100.0},
    )
    Statement.objects.create(
        company=target,
        statement_type="cash",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={
            "depreciation_and_amortization": 0.0,
            "net_cash_from_operating_activities": 84.0,
            "purchase_of_plant_property_and_equipment": 20.0,
        },
    )
    out = fv.fair_value("IFRSX")
    assert out["anchors"]["fcf"] == pytest.approx(80.0)  # (64/10)/0.08 con shares dei
    assert out["fair_price"] is not None
    assert not any("sin shares" in w for w in out["warnings"])


@pytest.mark.django_db
def test_shares_nowhere_declared_warns() -> None:
    """Ni income ni dei (sin CIK): imposible repartir valor por acción."""
    _seed_sector()
    ghostly = _company("GHOSTLY")  # sin CIK → dei devuelve None sin red
    _price(ghostly, 50.0)
    from apps.fundamentals.models import Statement

    Statement.objects.create(
        company=ghostly,
        statement_type="income",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={"diluted_eps": 2.0},  # sin shares ni operating income
    )
    Statement.objects.create(
        company=ghostly,
        statement_type="balance",
        period_end="2025-12-31",
        fiscal_period="FY",
        data={"total_liabilities": 100.0, "cash_and_equivalents": 100.0},
    )
    out = fv.fair_value("GHOSTLY")
    assert any("sin shares declarados" in w for w in out["warnings"])
    assert out["anchors"] == {}


@pytest.mark.django_db
def test_api_fair_value_endpoint() -> None:
    _seed_sector()
    target = _company("TARGET")
    _price(target, 50.0)
    _statements(target, eps=2.0, ebitda=125.0, fcf=64.0, net_debt=125.0)
    client = Client()
    response = client.get("/api/v1/companies/TARGET/fair-value")
    assert response.status_code == 200
    body = response.json()
    assert body["fair_price"] == pytest.approx(80.0)
    assert body["upside_pct"] == pytest.approx(60.0)
    missing = client.get("/api/v1/companies/GHOST/fair-value")
    assert missing.status_code == 404
