"""Lectura y enumeración de universos de tickers locales (F34.3, F42).

Fuente única compartida: screen_market y hunt leen universos con la misma
función. Un ticker inválido (vacío o >16 chars) se descarta aquí y NUNCA
llega a la DB (barrera contra `value too long for character varying(16)`).
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

MAX_TICKER_LEN = 16

# Coto de caza (F34.4): solo listados principales. ponytail: NYSE American y
# NYSE Arca quedan fuera a propósito (ETFs/micro-caps); ampliar el set si
# algún día interesan.
ELIGIBLE_EXCHANGES = {"nasdaq", "nyse"}

# Convención NASDAQ Fifth-Character Identifier: en tickers de 5 letras, la
# 5ª posición es calificador estructural (W=warrants, U=units, R=rights,
# Q=quiebra; Y=ADRs). Como sufijo literal colisionaría con common stocks
# legítimos (ROKU, BIDU, EBAY, ORLY, CARR...).
STRUCTURAL_SUFFIXES = ("W", "U", "R", "Q", "Y")


def eligible(ticker: str, exchange: str = "nasdaq") -> bool:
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


def full_local_universe() -> list[str]:
    """Enumeración COMPLETA del universo elegible en DB SEC (F42), sin azar.

    Orden determinista por ticker: los offsets de sweep_sec son estables entre
    corridas. Elegibilidad idéntica al muestreo de dump_universe.
    """
    # import diferido: util core no importa modelos al cargar la app.
    from django.db.models import Q

    from apps.filings.models import Company

    rows = (
        Company.objects.exclude(cik="")
        .filter(Q(exchange__iexact="Nasdaq") | Q(exchange__iexact="NYSE"))
        .order_by("ticker")
        .values_list("ticker", "exchange")
    )
    return [t for t, exchange in rows if eligible(t, exchange)]


def _clean(token: str) -> str | None:
    symbol = token.strip().upper()
    if not symbol or len(symbol) > MAX_TICKER_LEN:
        return None
    return symbol


def _from_json(data: object) -> list[str]:
    """Tres shapes, ni más ni menos: lista plana, lista de dicts, golden set."""
    if isinstance(data, list):
        out: list[str] = []
        for item in data:
            if isinstance(item, str):
                symbol = _clean(item)
                if symbol:
                    out.append(symbol)
            elif isinstance(item, dict):
                for key in ("ticker", "TICKER"):
                    if key in item:
                        symbol = _clean(str(item[key]))
                        if symbol:
                            out.append(symbol)
                        break
        return out
    if isinstance(data, dict):
        for key in ("tickers", "TICKERS"):
            if key in data:
                return _from_json(data[key])
    raise ValueError("JSON sin lista de tickers ni clave 'tickers'")


def read_tickers(path: str) -> list[str]:
    """Tickers desde TXT/CSV (líneas, comentarios #) o JSON (3 shapes). Deduplicados."""
    file = Path(path)
    if file.suffix.lower() == ".json":
        data = json.loads(file.read_text(encoding="utf-8"))
        return list(dict.fromkeys(_from_json(data)))
    tickers: list[str] = []
    with file.open(encoding="utf-8") as handle:
        sample = handle.read(4096)
        handle.seek(0)
        first_line = sample.splitlines()[0] if sample else ""
        if "," in first_line:
            for row in csv.reader(handle):
                if row and row[0].strip():
                    symbol = _clean(row[0])
                    if symbol:
                        tickers.append(symbol)
        else:
            for line in handle:
                token = line.split("#", 1)[0]
                symbol = _clean(token)
                if symbol:
                    tickers.append(symbol)
    return list(dict.fromkeys(tickers))
