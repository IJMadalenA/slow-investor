"""Scraper soberano de Capitol Trades (F56.c-v2): feed interno vía curl_cffi.

Descubrimiento empírico (56.c-v2, auditoría de la web):
- `api.capitoltrades.com` NO EXISTE (DNS negativo definitivo).
- La web es Next.js/Astro híbrido en www.capitoltrades.com; el feed de filas
  vive en el BFF `bff.capitoltrades.com/trades` (referenciado por
  NEXT_PUBLIC_BFF_URL en los chunks de la app).
- httpx/atlas genérico recibe 429/503: la plataforma filtra por fingerprint
  TLS — por eso curl_cffi con impersonate="chrome124".

Cadena de candidatos (el primero que devuelva filas gana):
    1. BFF directo con cookies de sesión previa del site.
    2. RSC payload del propio www (Next.js App Router, header RSC:1).

Contrato nunca-lanza: cualquier anomalía → volcado forense en
storage/debug/capitol_trades_last_error.log + logger.warning + [].
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

BFF_URL = "https://bff.capitoltrades.com/trades"
SITE_TRADES_URL = "https://www.capitoltrades.com/trades"
DEBUG_LOG = Path("storage/debug/capitol_trades_last_error.log")
MAX_BYTES_DEBUG = 200_000
_TIMEOUT = 30.0

_REFERER_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.capitoltrades.com/trades",
    "Origin": "https://www.capitoltrades.com",
}


def _session() -> Any:
    from curl_cffi import requests

    return requests.Session(impersonate="chrome124")


def _dump_forensic(context: str, detail: str) -> None:
    """Volcado forense para depurar el feed real desde la máquina del usuario."""
    try:
        DEBUG_LOG.parent.mkdir(parents=True, exist_ok=True)
        existing = DEBUG_LOG.read_text(errors="replace") if DEBUG_LOG.exists() else ""
        entry = f"\n===== {context} =====\n{detail[:MAX_BYTES_DEBUG]}\n"
        DEBUG_LOG.write_text((existing + entry)[-MAX_BYTES_DEBUG * 2 :], encoding="utf-8")
    except OSError:
        logger.warning("no se pudo escribir el volcado forense de %s", context, exc_info=True)


def _session_warmup(session: Any) -> None:
    """Visita la página de trades para heredar cookies/estado del frontend."""
    try:
        session.get(SITE_TRADES_URL, timeout=_TIMEOUT)
    except Exception:
        logger.debug("warmup del site falló (no bloquea)", exc_info=True)


def _extract_from_rsc(body: str) -> list[dict[str, Any]]:
    """Filas embebidas en el flight payload de Next.js, si el RSC las trae.

    El formato exacto del flight depende del build — extracción genérica:
    localiza segmentos JSON que contengan txDate/_txId y decódugalos.
    """
    rows: list[dict[str, Any]] = []
    if "txDate" not in body and "_txId" not in body:
        return rows
    import json

    for match in re.finditer(r"\[[^\[\]]{80,}?\]", body):
        snippet = match.group(0).replace('\\"', '"').replace("\\\\", "\\")
        try:
            parsed = json.loads(snippet)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, dict) and ("txDate" in item or "_txId" in item):
                    rows.append(item)
    return rows


def _try_bff(session: Any, page: int, page_size: int) -> list[dict[str, Any]] | None:
    try:
        resp = session.get(
            BFF_URL,
            params={"page": page, "pageSize": page_size},
            headers=_REFERER_HEADERS,
            timeout=_TIMEOUT,
        )
    except Exception as exc:
        _dump_forensic("bff_network_error", str(exc))
        return None
    if resp.status_code != 200:
        _dump_forensic(
            f"bff_http_{resp.status_code}",
            f"url={BFF_URL}?page={page} · body={resp.text[:4000]}",
        )
        return None
    try:
        payload = resp.json()
    except Exception:
        _dump_forensic("bff_non_json", resp.text[:4000])
        return None
    rows = payload if isinstance(payload, list) else payload.get("data", [])
    return rows if isinstance(rows, list) else []


def _try_rsc(session: Any, page: int) -> list[dict[str, Any]] | None:
    try:
        resp = session.get(
            SITE_TRADES_URL,
            headers={**_REFERER_HEADERS, "RSC": "1"},
            timeout=_TIMEOUT,
        )
    except Exception as exc:
        _dump_forensic("rsc_network_error", str(exc))
        return None
    if resp.status_code != 200:
        _dump_forensic(f"rsc_http_{resp.status_code}", resp.text[:4000])
        return None
    rows = _extract_from_rsc(resp.text)
    if not rows:
        _dump_forensic("rsc_no_rows", resp.text[:4000])
    return rows


def scrape_capitol_trades(page: int = 1, page_size: int = 100) -> list[dict[str, Any]] | None:
    """Filas crudas del feed interno de Capitol Trades.

    Nunca lanza. Contrato: list = éxito (puede venir vacío) · None = fallo —
    el adaptador distingue "vacío legítimo" de "scraper roto".
    """
    session = _session()
    _session_warmup(session)

    rows = _try_bff(session, page, page_size)
    if rows is None:
        rows = _try_rsc(session, page)
    if rows is None:
        logger.warning("Capitol Trades: ambos candidatos fallaron — sin filas")
        return None  # contrato: None = scraper roto (distinto de [] vacío legítimo)
    return rows


POLITICIANS_WIDGET_URL = "https://www.capitoltrades.com/trades"


def extract_top_politicians(html: str) -> list[dict[str, Any]]:
    """Políticos del widget embebido en el RSC payload de /trades (56.e.1).

    El HTML server-renderizado incrusta el listado con su countTrades
    histórico — el ranking de actividad es calculable, no inventable.
    Devuelve [{external_id, name, count_trades}] ordenado desc.
    """
    ids = re.findall(r'_politicianId\\?":\\?"([A-Z0-9]+)', html)
    names = re.findall(r'fullName\\?":\\?"([^"\\]+)', html)
    counts = re.findall(r'countTrades\\?":(\d+)', html)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for external_id, name, count in zip(ids, names, counts, strict=False):
        if external_id in seen or not name:
            continue
        seen.add(external_id)
        out.append({"external_id": external_id, "name": name, "count_trades": int(count)})
    out.sort(key=lambda p: -p["count_trades"])
    return out


def fetch_politicians_widget() -> list[dict[str, Any]]:
    """Widget de políticos desde la página /trades. [] si falla (nunca lanza)."""
    session = _session()
    _session_warmup(session)
    try:
        resp = session.get(POLITICIANS_WIDGET_URL, timeout=_TIMEOUT)
    except Exception as exc:
        _dump_forensic("widget_network_error", str(exc))
        return []
    if resp.status_code != 200:
        _dump_forensic(f"widget_http_{resp.status_code}", resp.text[:4000])
        return []
    return extract_top_politicians(resp.text)


def top_politicians(percent: int = 15) -> list[dict[str, Any]]:
    """Top de legisladores por actividad histórica (56.e.1).

    percent sobre el total del widget (213 hoy → top 32). [] si la página
    está bloqueada o vacía (nunca lanza).
    """
    roster = fetch_politicians_widget()
    if not roster:
        return []
    limit = max(1, round(len(roster) * min(max(percent, 1), 100) / 100))
    return roster[:limit]
