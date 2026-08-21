"""Extractor del Universo Local (F34.3): muestreo desde la DB SEC, sin FMP.

La DB local (Company con cik poblado por fetch_sec_tickers) es la fuente
primaria; el mapa SEC cacheado cubre el déficit. Nunca toca FMP.

Ejemplos:
  python manage.py dump_universe
  python manage.py dump_universe --count 200 --seed 42 --output local_universe.json
"""

from __future__ import annotations

import json
import logging
import random
from pathlib import Path
from typing import IO, cast

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from rich.console import Console

logger = logging.getLogger(__name__)

OUTPUT_PATH = Path(__file__).resolve().parents[4] / "local_universe.txt"

# Coto de caza (F34.4): solo listados principales. ponytail: NYSE American y
# NYSE Arca quedan fuera a propósito (ETFs/micro-caps); ampliar el set si
# algún día interesan.
ELIGIBLE_EXCHANGES = {"nasdaq", "nyse"}

# Convención NASDAQ Fifth-Character Identifier: en tickers de 5 letras, la
# 5ª posición es calificador estructural (W=warrants, U=units, R=rights,
# Q=quiebra; Y=ADRs). Como sufijo literal colisionaría con common stocks
# legítimos (ROKU, BIDU, EBAY, ORLY, CARR...).
STRUCTURAL_SUFFIXES = ("W", "U", "R", "Q", "Y")


def _eligible(ticker: str, exchange: str) -> bool:
    """Solo Nasdaq/NYSE y tickers sin '-' ni '.' (fuera preferentes, warrants, duales).

    F34.9: morralla estructural fuera por quinta posición (OPENW-style);
    warrants de doble sufijo (BCCQWS) por la regla WS.
    """
    if exchange.strip().lower() not in ELIGIBLE_EXCHANGES:
        return False
    return not (
        "-" in ticker
        or "." in ticker
        or (len(ticker) == 5 and ticker.endswith(STRUCTURAL_SUFFIXES))
        or (len(ticker) > 3 and ticker.endswith("WS"))
    )


def build_local_universe(count: int, *, seed: int | None) -> tuple[list[str], int, int]:
    """Muestra aleatoria de tickers. Devuelve (tickers, de_db, de_mapa).

    Primero muestra de Company con cik (solo Nasdaq/NYSE, sin tickers
    exóticos); si faltan, completa con el mapa SEC (fetch_entity_map,
    cacheado 7 días) aplicando el mismo filtro. Sin FMP en ningún eslabón.
    """
    from apps.filings.models import Company
    from apps.filings.services.sec_tickers import fetch_entity_map

    db_tickers = [
        t
        for t in Company.objects.exclude(cik="")
        .exclude(ticker__contains="-")
        .exclude(ticker__contains=".")
        .filter(Q(exchange__iexact="Nasdaq") | Q(exchange__iexact="NYSE"))
        .values_list("ticker", flat=True)
        if _eligible(t, "Nasdaq")
    ]
    rng = random.Random(seed)
    sample = rng.sample(db_tickers, min(count, len(db_tickers)))
    from_db = len(sample)
    deficit = count - len(sample)
    from_map = 0
    if deficit > 0:
        try:
            sec_tickers = [
                t
                for t, entry in fetch_entity_map().items()
                if t not in set(db_tickers) and _eligible(t, entry.exchange)
            ]
        except Exception:
            logger.warning("mapa SEC inaccesible: universo limitado a la DB local", exc_info=True)
            sec_tickers = []
        extra = rng.sample(sec_tickers, min(deficit, len(sec_tickers)))
        sample.extend(extra)
        from_map = len(extra)
    return sample, from_db, from_map


class Command(BaseCommand):
    help = "Extrae N tickers aleatorios del universo SEC local (sin FMP) a un archivo."

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, default=100, help="tamaño de la muestra")
        parser.add_argument(
            "--seed", type=int, default=None, help="semilla para muestreo reproducible"
        )
        parser.add_argument("--output", type=str, default=str(OUTPUT_PATH), help="ruta de salida")

    def handle(self, *args, **options):
        console = Console(file=cast(IO[str], self.stdout))
        tickers, from_db, from_map = build_local_universe(options["count"], seed=options["seed"])
        if not tickers:
            raise CommandError(
                "sin tickers: ejecuta fetch_sec_tickers --create-missing para poblar la DB local"
            )
        output = Path(options["output"])
        if output.suffix.lower() == ".json":
            output.write_text(json.dumps(tickers, indent=2) + "\n", encoding="utf-8")
        else:
            output.write_text("\n".join(tickers) + "\n", encoding="utf-8")
        console.print(
            f"Muestreo: {len(tickers)} tickers (DB local: {from_db}, mapa SEC: {from_map})"
        )
        console.print(f"Escrito en {output}")
