"""Extracción y persistencia del último 10-K (F31.1).

Ejemplos:
  python manage.py fetch_10k --ticker LMT
"""

from __future__ import annotations

import logging
from typing import IO, cast

from django.core.management.base import BaseCommand, CommandError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from apps.filings.services.edgar_parser import extract_10k
from apps.supply_chain.management.commands.calibrate_tribunal import ensure_data

_NOISY_LOGGERS = (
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

SECTIONS = (
    ("ITEM 1 (Business)", "item_1_text"),
    ("ITEM 1A (Risk Factors)", "item_1a_text"),
    ("ITEM 3 (Legal)", "item_3_legal"),
    ("ITEM 7 (MD&A)", "item_7_mda"),
)

PREVIEW_CHARS = 150


def _silence_transport_logs() -> dict[str, int]:
    previous: dict[str, int] = {}
    for name in _NOISY_LOGGERS:
        lg = logging.getLogger(name)
        previous[name] = lg.level
        lg.setLevel(logging.CRITICAL)
    return previous


def _restore_log_levels(previous: dict[str, int]) -> None:
    for name, level in previous.items():
        logging.getLogger(name).setLevel(level)


def _preview(text: str) -> str:
    collapsed = " ".join(text.split())
    if not collapsed:
        return "(vacío)"
    return collapsed[:PREVIEW_CHARS] + ("..." if len(collapsed) > PREVIEW_CHARS else "")


class Command(BaseCommand):
    help = "Descarga y persiste el último 10-K: Items 1/1A/3/7 con conteos y preview."

    def add_arguments(self, parser):
        parser.add_argument("--ticker", type=str, required=True, help="ticker a extraer")

    def handle(self, *args, **options):
        previous = _silence_transport_logs()
        try:
            self._run(options)
        finally:
            _restore_log_levels(previous)

    def _run(self, options) -> None:
        console = Console(file=cast(IO[str], self.stdout))
        symbol = options["ticker"].upper().strip()

        errors = ensure_data(symbol)
        if errors:
            raise CommandError(f"ingesta incompleta para {symbol}: {errors[0]}")

        record = extract_10k(symbol)

        console.print(
            Panel(
                f"{symbol}  ·  {record.accession_number}  ·  {record.filing_date}",
                title="EXTRACCIÓN EDGAR 10-K",
                border_style="bright_blue",
            )
        )
        table = Table(show_header=True, title="SECCIONES EXTRAÍDAS")
        table.add_column("Sección")
        table.add_column("Chars", justify="right")
        table.add_column("Palabras", justify="right")
        table.add_column("Preview")
        for label, field in SECTIONS:
            text = getattr(record, field) or ""
            words = len(text.split())
            table.add_row(label, str(len(text)), str(words), _preview(text))
        console.print(table)
