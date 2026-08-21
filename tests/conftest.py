"""Fixtures compartidas de la suite."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest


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
