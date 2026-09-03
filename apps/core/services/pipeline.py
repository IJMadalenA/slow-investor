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


def run_ingest_steps(
    symbol: str, steps: Sequence[tuple[str, Callable[[], Any]]], *, record_telemetry: bool = True
) -> list[str]:
    """Pasos de ingesta con telemetría completa (F35/F37): logs, ledger de
    bloqueos estructurales, contador de intercepciones BUDA y fila
    IngestionRun. Nunca lanza; devuelve la lista de errores (vacía = OK).
    `record_telemetry=False` permite agrupar varias tandas en UNA fila —
    la escribe el llamador con `write_run_telemetry`.
    """
    errors, _corrupt = run_ingest_steps_counted(symbol, steps, record_telemetry=record_telemetry)
    return errors


def run_ingest_steps_counted(
    symbol: str, steps: Sequence[tuple[str, Callable[[], Any]]], *, record_telemetry: bool = True
) -> tuple[list[str], int]:
    """Igual que `run_ingest_steps` pero devolviendo también el conteo de
    intercepciones BUDA (para telemetría combinada de una corrida)."""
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
        if not record_telemetry:
            return errors, corrupt
        IngestionRun.objects.create(
            ticker=symbol,
            ok_steps=ok,
            total_steps=len(steps),
            corrupt_rejections=corrupt,
            errors="\n".join(errors),
        )
    except Exception as exc:
        logger.error("%s - Telemetría de corrida no registrada: %s", symbol, exc)
    return errors, corrupt


def write_run_telemetry(
    symbol: str,
    *,
    ok: int,
    total: int,
    corrupt: int,
    errors: list[str],
) -> None:
    """Una fila IngestionRun por corrida completa (hard+soft combinados)."""
    from apps.core.models import IngestionRun

    try:
        IngestionRun.objects.create(
            ticker=symbol,
            ok_steps=ok,
            total_steps=total,
            corrupt_rejections=corrupt,
            errors="\n".join(errors),
        )
    except Exception as exc:
        logger.error("%s - Telemetría de corrida no registrada: %s", symbol, exc)


def ensure_data(ticker: str) -> list[str]:
    """Ingesta idempotente de filings, statements anuales, precios y 10-K.

    Devuelve la lista de errores (vacía = OK). Nunca lanza. Un ticker con
    defecto estructural conocido (Fase 37.2) hace short-circuit sin red.
    Wrapper compatible: los avisos de pasos soft van aparte en
    `ensure_data_detail`; aquí solo cuentan como error los duros.
    """
    errors, _ = ensure_data_detail(ticker)
    return errors


def ensure_data_detail(ticker: str) -> tuple[list[str], list[str]]:
    """Versión detallada: (errores_duros, avisos).

    Hard = filings/financials/prices: sin ellos no hay scores ni ancla → el
    evaluador aborta. Soft = 10-K context/insiders/dividends: la AUSENCIA es un
    dato legítimo del negocio (RDDT no paga dividendo; el proveedor devuelve un
    payload roto en vez de lista vacía y confundíamos negocio con fallo). Los
    soft no bloquean la deliberación pero sí se registran en telemetría/logs —
    jamás silenciosos.
    """
    symbol = ticker.upper().strip()
    from apps.filings.services.block_ledger import blocked_reason

    structural = blocked_reason(symbol)
    if structural:
        logger.warning("%s - SKIP: defecto estructural (%s)", symbol, structural)
        return [f"bloqueo estructural: {structural}"], []
    from apps.filings.services.document import get_latest_annual_context
    from apps.filings.services.ingestion import ingest_company
    from apps.filings.services.insider import ingest_insiders
    from apps.fundamentals.services.statements import (
        ingest_statements,
        normalize_statement_history,
    )
    from apps.market.services.dividends import ingest_dividends
    from apps.market.services.prices import ingest_prices

    hard_steps = [
        ("filings", lambda: ingest_company(symbol)),
        ("financials annual", lambda: ingest_statements(symbol, "income", period="annual")),
        ("financials annual", lambda: ingest_statements(symbol, "balance", period="annual")),
        ("financials annual", lambda: ingest_statements(symbol, "cash", period="annual")),
        # Fase N-Deep: la historia recién ingesta nace limpia (splits y
        # unidades del proveedor retro-ajustados; idempotente por marcador).
        ("ndeep history", lambda: normalize_statement_history(symbol)),
        ("prices", lambda: ingest_prices(symbol)),
    ]
    soft_steps = [
        ("10-K context", lambda: get_latest_annual_context(symbol)),
        ("insiders", lambda: ingest_insiders(symbol)),
        ("dividends", lambda: ingest_dividends(symbol)),
    ]
    total_steps = len(hard_steps) + len(soft_steps)
    hard_errors, hard_corrupt = run_ingest_steps_counted(symbol, hard_steps, record_telemetry=False)
    soft_warnings, soft_corrupt = run_ingest_steps_counted(
        symbol, soft_steps, record_telemetry=False
    )
    # Telemetría F37.3: UNA fila por corrida completa (contrato original).
    write_run_telemetry(
        symbol,
        ok=total_steps - len(hard_errors) - len(soft_warnings),
        total=total_steps,
        corrupt=hard_corrupt + soft_corrupt,
        errors=hard_errors + soft_warnings,
    )
    problems = hard_errors + [f"{w} (no bloqueante)" for w in soft_warnings]
    if hard_errors:
        logger.warning(
            "%s - Ingesta incompleta (%d/%d pasos OK)",
            symbol,
            total_steps - len(problems),
            total_steps,
        )
    else:
        logger.info(
            "%s - Ingesta completa (%d/%d pasos, %d avisos soft)",
            symbol,
            total_steps - len(soft_warnings),
            total_steps,
            len(soft_warnings),
        )
    return hard_errors, soft_warnings
