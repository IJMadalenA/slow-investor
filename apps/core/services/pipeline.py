"""Orquestación de ingesta idempotente del pipeline de datos (F34.6).

F1: `ensure_data` vivía secuestrada en un módulo de comando CLI
(calibrate_tribunal); 5 comandos de 3 apps la importaban desde el
transporte. Ahora es servicio de aplicación.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any

logger = logging.getLogger(__name__)


def run_ingest_steps(symbol: str, steps: Sequence[tuple[str, Callable[[], Any]]]) -> list[str]:
    """Pasos de ingesta con telemetría completa (F35/F37): logs, ledger de
    bloqueos estructurales, contador de intercepciones BUDA y fila
    IngestionRun. Nunca lanza; devuelve la lista de errores (vacía = OK).
    """
    from apps.core.models import IngestionRun
    from apps.filings.services.block_ledger import SEC_LABELS, classify_and_record
    from apps.fundamentals.services.statements import CorruptStatementError

    errors: list[str] = []
    ok = 0
    corrupt = 0
    for label, step in steps:
        try:
            step()
            ok += 1
            logger.info("%s - Ingesta OK: %s", symbol, label)
        except CorruptStatementError as exc:
            logger.error("%s - Ingesta fallida en %s: %s", symbol, label, exc)
            errors.append(f"{label}: {exc}")
            corrupt += 1
        except Exception as exc:
            logger.error("%s - Ingesta fallida en %s: %s", symbol, label, exc)
            errors.append(f"{label}: {exc}")
            if label in SEC_LABELS:
                classify_and_record(symbol, label, exc)
    try:
        IngestionRun.objects.create(
            ticker=symbol,
            ok_steps=ok,
            total_steps=len(steps),
            corrupt_rejections=corrupt,
            errors="\n".join(errors),
        )
    except Exception as exc:
        logger.error("%s - Telemetría de corrida no registrada: %s", symbol, exc)
    return errors


def ensure_data(ticker: str) -> list[str]:
    """Ingesta idempotente de filings, statements anuales, precios y 10-K.

    Devuelve la lista de errores (vacía = OK). Nunca lanza. Un ticker con
    defecto estructural conocido (Fase 37.2) hace short-circuit sin red.
    """
    symbol = ticker.upper().strip()
    from apps.filings.services.block_ledger import blocked_reason

    structural = blocked_reason(symbol)
    if structural:
        logger.warning("%s - SKIP: defecto estructural (%s)", symbol, structural)
        return [f"bloqueo estructural: {structural}"]
    from apps.filings.services.document import get_latest_annual_context
    from apps.filings.services.ingestion import ingest_company
    from apps.filings.services.insider import ingest_insiders
    from apps.fundamentals.services.statements import ingest_statements
    from apps.market.services.dividends import ingest_dividends
    from apps.market.services.prices import ingest_prices

    steps = [
        ("filings", lambda: ingest_company(symbol)),
        ("financials annual", lambda: ingest_statements(symbol, "income", period="annual")),
        ("financials annual", lambda: ingest_statements(symbol, "balance", period="annual")),
        ("financials annual", lambda: ingest_statements(symbol, "cash", period="annual")),
        ("prices", lambda: ingest_prices(symbol)),
        ("10-K context", lambda: get_latest_annual_context(symbol)),
        ("insiders", lambda: ingest_insiders(symbol)),
        ("dividends", lambda: ingest_dividends(symbol)),
    ]
    errors = run_ingest_steps(symbol, steps)
    if errors:
        logger.warning(
            "%s - Ingesta incompleta (%d/%d pasos OK)", symbol, len(steps) - len(errors), len(steps)
        )
    else:
        logger.info("%s - Ingesta completa (%d/%d pasos)", symbol, len(steps), len(steps))
    return errors
