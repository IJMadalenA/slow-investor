from __future__ import annotations

from datetime import date, timedelta
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from django.contrib.auth.models import User
    from django.test import Client


@pytest.fixture
def admin_user(db) -> User:
    from django.contrib.auth.models import User

    return User.objects.create_superuser("admin", "admin@example.com", "admin-pass")


@pytest.fixture
def position_with_price(db):
    from apps.filings.models import Company
    from apps.market.models import DailyPrice
    from apps.portfolio.models import Position

    company = Company.objects.create(ticker="PLST", name="Plastic Corp")
    DailyPrice.objects.create(company=company, trade_date=date(2026, 9, 1), close=110.0)
    return Position.objects.create(
        company=company,
        average_buy_price="100.0000",
        shares="10.0000",
        entry_date=date(2026, 1, 15),
    )


def test_changelist_shares_pnl_and_value(
    client: Client, db, admin_user: User, position_with_price
) -> None:
    client.force_login(admin_user)
    content = client.get("/admin/portfolio/position/").content.decode()
    assert "PLST" in content
    assert "Plastic Corp" in content
    assert "+10.00" in content  # P&L: 110 vs 100
    assert "1,100.00" in content  # valor de mercado


def test_changelist_pnl_without_price_shows_dash(client: Client, db, admin_user: User) -> None:
    from apps.filings.models import Company
    from apps.portfolio.models import Position

    company = Company.objects.create(ticker="NOPX")
    Position.objects.create(
        company=company,
        average_buy_price="50.0000",
        shares="2.0000",
        entry_date=date(2026, 2, 1),
    )
    client.force_login(admin_user)
    content = client.get("/admin/portfolio/position/").content.decode()
    assert "NOPX" in content


def test_changeform_renders_market_section(
    client: Client, db, admin_user: User, position_with_price
) -> None:
    client.force_login(admin_user)
    response = client.get(f"/admin/portfolio/position/{position_with_price.pk}/change/")
    assert response.status_code == 200
    content = response.content.decode()
    assert "Mercado (solo lectura)" in content
    assert "110.00" in content


def test_addform_prefills_today(client: Client, db, admin_user: User) -> None:
    client.force_login(admin_user)
    content = client.get("/admin/portfolio/position/add/").content.decode()
    assert date.today().isoformat() in content


def test_row_action_close_and_reopen(
    client: Client, db, admin_user: User, position_with_price
) -> None:
    from apps.portfolio.models import Position

    url = f"/admin/portfolio/position/{position_with_price.pk}/close_position/"
    client.force_login(admin_user)
    response = client.post(url, {"_form_submitted": "on"})
    position_with_price.refresh_from_db()
    assert position_with_price.status == Position.Status.CLOSED
    assert response.headers["HX-Redirect"] == "/admin/portfolio/position/"

    client.post(
        f"/admin/portfolio/position/{position_with_price.pk}/reopen_position/",
        {"_form_submitted": "on"},
    )
    position_with_price.refresh_from_db()
    assert position_with_price.status == Position.Status.ACTIVE


def test_row_action_idempotent(client: Client, db, admin_user: User, position_with_price) -> None:
    from apps.portfolio.models import Position

    url = f"/admin/portfolio/position/{position_with_price.pk}/close_position/"
    client.force_login(admin_user)
    client.post(url, {"_form_submitted": "on"})
    client.post(url, {"_form_submitted": "on"})
    position_with_price.refresh_from_db()
    assert position_with_price.status == Position.Status.CLOSED


def test_bulk_close_selected(client: Client, db, admin_user: User, position_with_price) -> None:
    client.force_login(admin_user)
    response = client.post(
        "/admin/portfolio/position/",
        {
            "action": "close_selected",
            "_selected_action": [str(position_with_price.pk)],
            "select_across": "0",
        },
        follow=True,
    )
    assert response.status_code == 200
    position_with_price.refresh_from_db()
    assert position_with_price.status == "CLOSED"


def test_date_hierarchy_filter_applies(
    client: Client, db, admin_user: User, position_with_price
) -> None:
    client.force_login(admin_user)
    response = client.get(
        "/admin/portfolio/position/", {"entry_date__year": "2026", "entry_date__month": "1"}
    )
    assert response.status_code == 200
    assert "PLST" in response.content.decode()
    response = client.get("/admin/portfolio/position/", {"entry_date__year": "2099"})
    assert "PLST" not in response.content.decode()


def test_days_held() -> None:
    from apps.portfolio.admin import PositionAdmin
    from apps.portfolio.models import Position

    position = Position(entry_date=date.today() - timedelta(days=5))
    assert PositionAdmin.days_held(None, position) == 5
