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
    assert "CARTERA" in content or "Cartera" in content
    assert "AAPL" in content
    assert "150.25" in content  # sin precio de mercado → valuado a coste medio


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
    # La barra de estado es alarma real: nombra la causa y enlaza al detalle
    assert 'href="#anomalies"' in content
    assert "1xCAP" in content


def test_dashboard_nominal_strip_has_no_link(client: Client, db, admin_user: User) -> None:
    """Estado nominal: strip plana, sin alarma ni enlace."""
    client.force_login(admin_user)
    content = client.get("/admin/dashboard/").content.decode()
    assert "平常" in content
    assert "state-strip__link" not in content


def test_dashboard_survives_null_close(client: Client, db, admin_user: User) -> None:
    """Regresión producción: cierres NULL en DailyPrice mataban la portada.

    El stub antiguo hacía float(row["close"]) sin guard y había 2 filas con
    close NULL entre 674k precios reales → TypeError al abrir /admin/dashboard/.
    """
    from apps.filings.models import Company
    from apps.market.models import DailyPrice
    from apps.portfolio.models import Position

    company = Company.objects.create(ticker="NULLC")
    DailyPrice.objects.create(company=company, trade_date="2026-08-20", close=None)
    Position.objects.create(
        company=company,
        average_buy_price="50",
        shares="10",
        entry_date="2026-01-15",
    )
    client.force_login(admin_user)
    response = client.get("/admin/dashboard/")
    assert response.status_code == 200


def test_filing_document_links_and_changeform(client: Client, db, admin_user: User) -> None:
    """Regresión UX: el ticker de FilingDocument era texto plano — sin acceso.

    Ahora el ticker es clicable (changeform) y hay enlace directo al documento
    en SEC vía source_url del filing padre.
    """
    from apps.filings.models import Company, Filing, FilingDocument

    company = Company.objects.create(ticker="DOCU")
    filing = Filing.objects.create(
        company=company,
        accession_number="0000000000-26-000001",
        form_type="10-K",
        filing_date="2026-02-10",
        source_url="https://www.sec.gov/Archives/edgar/data/1/000000000026000001/doc.htm",
    )
    document = FilingDocument.objects.create(
        filing=filing,
        document_type="10-K",
        full_text="x" * 500,
    )
    client.force_login(admin_user)

    listing = client.get("/admin/filings/filingdocument/").content.decode()
    assert "/admin/filings/filingdocument/" in listing
    assert "sec.gov" in listing  # enlace directo al documento

    response = client.get(f"/admin/filings/filingdocument/{document.pk}/change/")
    assert response.status_code == 200

    filings_listing = client.get("/admin/filings/filing/").content.decode()
    assert "sec.gov" in filings_listing


READ_ONLY_MODEL_PATHS = [
    ("filings", "company"),
    ("filings", "filing"),
    ("filings", "filingdocument"),
    ("filings", "insidertransaction"),
    ("filings", "ingestionblock"),
    ("fundamentals", "statement"),
    ("market", "dailyprice"),
    ("market", "sweepsurvivor"),
    ("portfolio", "position"),
    ("supply_chain", "extraction"),
    ("supply_chain", "suppliermention"),
    ("supply_chain", "customermention"),
    ("supply_chain", "riskmention"),
    ("supply_chain", "tribunalverdict"),
    ("supply_chain", "verdictoutcome"),
    ("core", "marginalert"),
    ("core", "ingestionrun"),
]


@pytest.mark.parametrize(("app_label", "model_name"), READ_ONLY_MODEL_PATHS)
def test_ingested_models_are_read_only(
    client: Client, db, admin_user: User, app_label: str, model_name: str
) -> None:
    """Todo dato ingestado es de solo lectura: ni crear ni editar campos.

    Borrar se conserva para higiene. User/Group siguen editables.
    """
    from django.contrib import admin as django_admin
    from django.test import RequestFactory

    model_obj = next(
        m
        for m, model_admin in django_admin.site._registry.items()
        if m._meta.app_label == app_label and m._meta.model_name == model_name
    )
    model_admin = django_admin.site._registry[model_obj]
    request = RequestFactory().get("/")
    assert model_admin.has_add_permission(request) is False
    readonly = model_admin.get_readonly_fields(request)
    assert "id" in readonly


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
    assert "PRECIO // VS ANCLA" in content
    assert "<svg" in content
    assert "<polyline" in content


def test_sparkline_draws_anchor_line() -> None:
    """El chart v2 dibuja línea, ancla punteada, volumen y etiquetas (F51.3).

    Unit puro: sin mediana sectorial no hay ancla en integración (trampa ya
    documentada en F49), así que la línea se verifica aquí directamente.
    """
    from datetime import date

    from config.admin_views import _price_chart_svg

    rows = [
        {"d": date(2026, 1, i + 1), "c": c, "v": v}
        for i, (c, v) in enumerate([(40.0, 100.0), (42.0, 120.0), (41.0, 90.0)])
    ]
    assert _price_chart_svg([], 10.0) == ""
    assert _price_chart_svg([{"d": date(2026, 1, 1), "c": 41.0, "v": 1.0}], 10.0) == ""

    svg = _price_chart_svg(rows, 50.0)
    assert "<svg" in svg
    assert "<polyline" in svg
    assert 'points="' in svg
    assert 'stroke-dasharray="4 4"' in svg
    # ancla etiquetada + último cierre marcado + volumen + fechas
    assert "justo" in svg
    assert "<circle" in svg
    assert "<rect" in svg
    assert "2026-01-01" in svg
    assert "2026-01-03" in svg
    assert "#00FFFF" in svg  # línea cyan NERV, no azul Tailwind

    # Sin ancla también dibuja la polilínea.
    assert "<polyline" in _price_chart_svg(rows[:2], None)


def test_company_detail_bank_scoring_na(client: Client, db, admin_user: User) -> None:
    """Scoring N/A honesto para bancos: SIC 60 → mensaje de neutralización."""
    from datetime import date, timedelta

    from apps.filings.models import Company
    from apps.market.models import DailyPrice
    from apps.supply_chain.models import TribunalVerdict

    company = Company.objects.create(ticker="BANK9", cik="0000000099", sic="6022")
    today = date.today()
    for i in range(5):
        DailyPrice.objects.create(
            company=company, trade_date=today - timedelta(days=5 - i), close=10.0
        )
    TribunalVerdict.objects.create(
        company=company,
        source="hunt",
        verdict="BUY",
        rationale="banco de prueba",
        model="deepseek/deepseek-v4-flash",
    )

    client.force_login(admin_user)
    content = client.get("/admin/panorama/empresa/BANK9/").content.decode()
    assert "N/A: banco/financiera" in content
    assert "Scoring indisponible (faltan statements)" not in content


# --- Fase 2 observabilidad: Panel de Mando en el índice del admin -------------


def test_admin_index_shows_command_panel(client: Client, db, admin_user: User) -> None:
    """El índice del admin renderiza el Panel de Mando y Observabilidad con
    los 5 centinelas y DEEP LINKS a la vista operativa de cada uno."""
    client.force_login(admin_user)
    response = client.get("/admin/")
    assert response.status_code == 200
    content = response.content.decode()
    assert "Mando Táctico y Observabilidad" in content
    assert 'href="http://localhost:3001"' in content  # Uptime Kuma
    # GlitchTip: issues del proyecto, no la home
    assert "http://localhost:8604/ijmadalena/issues?project=1&environment=slow-investor" in content
    # Grafana: dashboard de logs provisionado, no la home
    assert "http://localhost:3002/d/slow-investor-logs/" in content
    assert "var-compose_project=slow_investor" in content
    assert 'href="http://localhost:5681"' in content  # n8n
    assert 'href="http://localhost:8603"' in content  # Teable
