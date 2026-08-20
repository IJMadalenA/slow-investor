"""Lectura de universos de tickers locales (F34.3).

Fuente única compartida: screen_market y hunt leen universos con la misma
función. Un ticker inválido (vacío o >16 chars) se descarta aquí y NUNCA
llega a la DB (barrera contra `value too long for character varying(16)`).
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

MAX_TICKER_LEN = 16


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
