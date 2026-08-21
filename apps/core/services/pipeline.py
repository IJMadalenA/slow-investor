"""Orquestación de ingesta idempotente del pipeline de datos (F34.6).

F1: `ensure_data` vivía secuestrada en un módulo de comando CLI
(calibrate_tribunal); 5 comandos de 3 apps la importaban desde el
transporte. Ahora es servicio de aplicación.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def ensure_data(ticker: str) -> list[str]:
    """Ingesta idempotente de filings, statements anuales, precios y 10-K.

    Devuelve la lista de errores (vacía = OK). Nunca lanza.
    """
    errors: list[str] = []
    from apps.filings.services.document import get_latest_annual_context
    from apps.filings.services.ingestion import ingest_company
    from apps.fundamentals.services.statements import ingest_statements
    from apps.market.services.prices import ingest_prices

    steps = [
        ("filings", lambda: ingest_company(ticker)),
        ("financials annual", lambda: ingest_statements(ticker, "income", period="annual")),
        ("financials annual", lambda: ingest_statements(ticker, "balance", period="annual")),
        ("financials annual", lambda: ingest_statements(ticker, "cash", period="annual")),
        ("prices", lambda: ingest_prices(ticker)),
        ("10-K context", lambda: get_latest_annual_context(ticker)),
    ]
    for label, step in steps:
        try:
            step()
            logger.info("%s - Ingesta OK: %s", ticker, label)
        except Exception as exc:
            logger.error("%s - Ingesta fallida en %s: %s", ticker, label, exc)
            errors.append(f"{label}: {exc}")
    if errors:
        logger.warning(
            "%s - Ingesta incompleta (%d/%d pasos OK)", ticker, len(steps) - len(errors), len(steps)
        )
    else:
        logger.info("%s - Ingesta completa (%d/%d pasos)", ticker, len(steps), len(steps))
    return errors
