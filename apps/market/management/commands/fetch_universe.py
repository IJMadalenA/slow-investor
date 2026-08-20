"""Extractor de universo Mid/Small Cap (F32.2): S&P 400 + S&P 600 desde Wikipedia.

Sin dependencias: httpx para el fetch y regex + html.unescape (stdlib) para
extraer la columna Symbol de las wikitables. Normaliza BRK.B -> BRK-B.
"""

from __future__ import annotations

import html
import logging
import re
from pathlib import Path
from typing import IO, cast

import httpx
from django.core.management.base import BaseCommand
from rich.console import Console

logger = logging.getLogger(__name__)

SP400_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies"
SP600_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies"
USER_AGENT = "SlowInvestorResearch/1.0 (research bot; contact slow.investor@example.com)"
TIMEOUT = 30.0

OUTPUT_PATH = Path(__file__).resolve().parents[4] / "universe_mid_small.txt"

SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.-]{0,9}$")
TABLE_RE = re.compile(r"<table[^>]*wikitable[^>]*>(.*?)</table>", re.IGNORECASE | re.DOTALL)
ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.IGNORECASE | re.DOTALL)
TAG_RE = re.compile(r"<[^>]+>")


def fetch_page(url: str) -> str:
    resp = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
    resp.raise_for_status()
    return resp.text


def _strip_tags(value: str) -> str:
    return TAG_RE.sub("", value)


def _clean_symbol(raw: str) -> str | None:
    symbol = _strip_tags(raw)
    symbol = html.unescape(symbol)
    symbol = symbol.replace(".", "-").strip().upper()
    if not SYMBOL_RE.match(symbol):
        return None
    return symbol


def extract_symbols(page_html: str) -> list[str]:
    """Símbolos de la primera wikitable con cabecera Symbol (defensivo)."""
    for table_match in TABLE_RE.finditer(page_html):
        table = table_match.group(1)
        header = ROW_RE.search(table)
        if (
            header is None
            or "<th" not in header.group(1)
            or "symbol" not in header.group(1).lower()
        ):
            continue
        symbols: list[str] = []
        for row in ROW_RE.finditer(table):
            cells = CELL_RE.findall(row.group(1))
            if not cells:
                continue
            symbol = _clean_symbol(cells[0])
            if symbol:
                symbols.append(symbol)
        if symbols:
            return symbols
    return []


def build_universe() -> dict[str, list[str]]:
    """S&P 400 + S&P 600 combinados y deduplicados, ordenados."""
    sp400 = extract_symbols(fetch_page(SP400_URL))
    sp600 = extract_symbols(fetch_page(SP600_URL))
    merged = sorted(set(sp400 + sp600))
    return {"sp400": sp400, "sp600": sp600, "merged": merged}


class Command(BaseCommand):
    help = (
        "Descarga los componentes S&P 400 + S&P 600 desde Wikipedia y genera "
        "universe_mid_small.txt."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output", type=str, default=str(OUTPUT_PATH), help="ruta del archivo de salida"
        )

    def handle(self, *args, **options):
        console = Console(file=cast(IO[str], self.stdout))
        data = build_universe()
        output = Path(options["output"])
        output.write_text("\n".join(data["merged"]) + "\n", encoding="utf-8")

        console.print(f"S&P 400: {len(data['sp400'])} tickers")
        console.print(f"S&P 600: {len(data['sp600'])} tickers")
        console.print(f"Total deduplicado: {len(data['merged'])} tickers")
        console.print(f"Escrito en {output}")
        if len(data["merged"]) != 1000:
            console.print(
                f"[yellow]Warning: recuento {len(data['merged'])} != 1000 "
                "(fluctuaciones del mercado o filas no parseadas).[/yellow]"
            )
