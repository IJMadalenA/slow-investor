"""Fixtures compartidas de la suite."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from django.contrib.auth.models import User


def pytest_configure(config: pytest.Config) -> None:
    """Guard de aislamiento: los tests jamás deben apuntar a la DB real.

    pytest-django crea una DB `test_` separada; este guard falla al arranque
    si la configuración (TEST.NAME o DATABASE_URL) dejara los tests mirando
    a la misma DB que desarrollo/producción. Más vale un arranque roto que
    una suite escribiendo sobre datos reales.
    """
    from django.conf import settings

    db = settings.DATABASES["default"]
    test_name = db.get("TEST", {}).get("NAME") or f"test_{db['NAME']}"
    if test_name == db["NAME"]:
        pytest.exit(
            f"riesgo de aislamiento roto: la DB de tests ({test_name}) es la misma "
            "que la de desarrollo/producción. Revisa config/settings/test.py.",
            returncode=1,
        )


@pytest.fixture
def admin_user(db) -> User:
    from django.contrib.auth.models import User

    return User.objects.create_superuser("admin", "admin@example.com", "admin-pass")


@pytest.fixture
def funnel_logs(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """Captura trazas del embudo (F35.1).

    El logger "apps" tiene propagate=False en producción (LOGGING en base.py);
    se reactiva temporalmente para que caplog (handler en root) capture.
    """
    apps_logger = logging.getLogger("apps")
    old_propagate = apps_logger.propagate
    apps_logger.propagate = True
    caplog.set_level(logging.INFO, logger="apps")
    yield caplog
    apps_logger.propagate = old_propagate


@pytest.fixture(autouse=True)
def _no_market_reference(monkeypatch):
    """Fase N-bis: el Oráculo Externo (yfinance) OFF por defecto — cero red en
    tests. Los tests del Oráculo (test_fase_nbis) lo re-parchean explícitamente."""
    monkeypatch.setattr(
        "apps.market.services.reference_shares.reference_shares",
        lambda ticker: None,
    )
