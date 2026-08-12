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
        "/admin/auth/user/",
        "/admin/auth/group/",
    ],
)
def test_admin_changelists(client: Client, db, admin_user: User, url: str) -> None:
    client.force_login(admin_user)
    assert client.get(url).status_code == 200
