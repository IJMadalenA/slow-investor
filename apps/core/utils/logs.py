"""Utilidades de logging para comandos de consola.

Los comandos que hablan con proveedores silencian los loggers de transporte
para no ensuciar la interfaz rich. La cascada FMP/fallbacks se recupera sola
por el siguiente eslabón: sus warnings intermedios solo aportan ruido.
"""

from __future__ import annotations

import logging

NOISY_LOGGERS = (
    "httpx",
    "httpcore",
    "urllib3",
    "openbb",
    "openbb_core",
    "asyncio",
    "apps.core.services.client",
    "apps.market.services.prices",
    "apps.fundamentals.services.statements",
    "apps.filings.services.profile",
    "apps.filings.services.ingestion",
    "apps.supply_chain.management.commands.calibrate_tribunal",
)


def silence_transport_logs(level: int = logging.CRITICAL) -> dict[str, int]:
    """Silencia loggers ruidosos y devuelve sus niveles previos (restaurables)."""
    previous: dict[str, int] = {}
    for name in NOISY_LOGGERS:
        lg = logging.getLogger(name)
        previous[name] = lg.level
        lg.setLevel(level)
    return previous


def restore_log_levels(previous: dict[str, int]) -> None:
    for name, level in previous.items():
        logging.getLogger(name).setLevel(level)
