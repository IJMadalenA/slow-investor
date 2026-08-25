from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from django.contrib.auth.models import User
    from django.test import Client


@pytest.fixture
def admin_user(db) -> User:
    from django.contrib.auth.models import User

    return User.objects.create_superuser("admin", "admin@example.com", "admin-pass")


def test_admin_index_requires_login(client: Client) -> None:
    response = client.get("/admin/")
    assert response.status_code == 302


def test_admin_index(client: Client, db, admin_user: User) -> None:
    client.force_login(admin_user)
    assert client.get("/admin/").status_code == 200


@pytest.mark.parametrize(
    "url",
    [
        "/admin/filings/company/",
        "/admin/filings/filing/",
        "/admin/filings/filingdocument/",
        "/admin/fundamentals/statement/",
        "/admin/market/dailyprice/",
        "/admin/portfolio/position/",
        "/admin/supply_chain/extraction/",
        "/admin/supply_chain/suppliermention/",
        "/admin/supply_chain/customermention/",
        "/admin/supply_chain/riskmention/",
        "/admin/supply_chain/tribunalverdict/",
        "/admin/supply_chain/verdictoutcome/",
        "/admin/core/marginalert/",
        "/admin/core/ingestionrun/",
        "/admin/market/sweepsurvivor/",
        "/admin/filings/insidertransaction/",
        "/admin/filings/ingestionblock/",
        "/admin/auth/user/",
        "/admin/auth/group/",
    ],
)
def test_admin_changelists(client: Client, db, admin_user: User, url: str) -> None:
    client.force_login(admin_user)
    assert client.get(url).status_code == 200


def test_dashboard_requires_login(client: Client, db) -> None:
    response = client.get("/admin/dashboard/")
    assert response.status_code == 302


def test_sidebar_sections(client: Client, db, admin_user: User) -> None:
    client.force_login(admin_user)
    content = client.get("/admin/").content.decode()
    assert "Panorama" in content
    assert "Filings" in content
    assert "Posiciones" in content
    assert "Supply Chain" in content
    assert "Precios diarios" in content


def test_dashboard_renders(client: Client, db, admin_user: User) -> None:
    from apps.filings.models import Company
    from apps.portfolio.models import Position

    company = Company.objects.create(ticker="AAPL")
    Position.objects.create(
        company=company,
        average_buy_price="150.2500",
        shares="10.0000",
        entry_date="2026-01-15",
    )
    client.force_login(admin_user)
    response = client.get("/admin/dashboard/")
    assert response.status_code == 200
    content = response.content.decode()
    assert "Panorama" in content
    assert "Cartera" in content
    assert "AAPL" in content
    assert "150.25" in content  # sin precio de mercado → valuado a coste medio
    assert "Abrir Teable" in content
    assert "http://localhost:8081" in content


def test_dashboard_empty_portfolio_message(client: Client, db, admin_user: User) -> None:
    client.force_login(admin_user)
    content = client.get("/admin/dashboard/").content.decode()
    assert "Sin posiciones activas" in content


def test_dashboard_flags_cap_breach(client: Client, db, admin_user: User) -> None:
    """F51.2: la portada hereda las anomalías del estrés F50 (brecha de cap)."""
    from apps.filings.models import Company
    from apps.portfolio.models import Position
    from apps.supply_chain.models import TribunalVerdict

    company = Company.objects.create(ticker="MSFT")
    Position.objects.create(
        company=company,
        average_buy_price="350",
        shares="100",
        entry_date="2026-01-15",
    )
    TribunalVerdict.objects.create(
        company=company,
        source="hunt",
        verdict="STRONG_BUY",
        rationale="r",
        model="deepseek/deepseek-v4-flash",
    )
    client.force_login(admin_user)
    content = client.get("/admin/dashboard/").content.decode()
    assert "sobre cap" in content
    assert "100.0%" in content


def test_company_detail_requires_login(client: Client, db) -> None:
    response = client.get("/admin/panorama/empresa/AAPL/")
    assert response.status_code == 302


def test_company_detail_404_unknown(client: Client, db, admin_user: User) -> None:
    client.force_login(admin_user)
    assert client.get("/admin/panorama/empresa/NOPE9/").status_code == 404


def test_company_detail_renders_sections(client: Client, db, admin_user: User) -> None:
    """F51.3: brief F46 por secciones + sparkline SVG de los cierres."""
    from datetime import date, timedelta

    from apps.filings.models import Company
    from apps.market.models import DailyPrice
    from apps.supply_chain.models import TribunalVerdict

    company = Company.objects.create(ticker="KO", cik="0000021344", exchange="NYSE")
    today = date.today()
    for i in range(10):
        DailyPrice.objects.create(
            company=company, trade_date=today - timedelta(days=10 - i), close=40.0 + i
        )
    TribunalVerdict.objects.create(
        company=company,
        source="hunt",
        verdict="BUY",
        rationale="sentencia de prueba",
        model="deepseek/deepseek-v4-flash",
    )

    client.force_login(admin_user)
    response = client.get("/admin/panorama/empresa/KO/")
    assert response.status_code == 200
    content = response.content.decode()
    assert "KO" in content
    assert "BUY" in content
    assert "sentencia de prueba" in content
    assert "Precio vs ancla" in content
    assert "<svg" in content
    assert "<polyline" in content


def test_sparkline_draws_anchor_line() -> None:
    """El ancla entra en la escala y se dibuja como línea punteada (F51.3).

    Unit puro: sin mediana sectorial no hay ancla en integración (trampa ya
    documentada en F49), así que la línea se verifica aquí directamente.
    """
    from config.admin_views import _sparkline_svg

    assert _sparkline_svg([], 10.0) == ""
    assert _sparkline_svg([41.0], 10.0) == ""

    svg = _sparkline_svg([40.0, 42.0, 41.0], 50.0)
    assert "<svg" in svg
    assert "<polyline" in svg
    assert 'points="' in svg
    assert 'stroke-dasharray="4 4"' in svg

    # Sin ancla también dibuja la polilínea.
    assert "<polyline" in _sparkline_svg([40.0, 42.0], None)
