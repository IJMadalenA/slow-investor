"""Radar Semántico V2 — ciclo completo en Django (opción B).

No confundir con apps/market/services/radar.py (comparador de candidatos
del sweep, F52) — este es el motor del análisis de titulares.

Universo activo → RSS Yahoo por ticker → filtro 48h → FinBERT → persistencia
en CompanySentiment. n8n solo dispara POST /nlp/radar-scan (doctrina del
orquestador: n8n orquesta, Django ejecuta). El WF 5 anterior tenía el nodo
RSS como stub sin implementar: este servicio es la implementación real,
testeable en la suite (el sandbox de n8n no lo es).

Parseo: xml.etree stdlib (el RSS de Yahoo es RSS 2.0 plano — verificado en
vivo: 18 items por ticker). Sin feedparser ni xml2js. Doctrina de fechas:
un titular sin pubDate parseable se DESCARTA — sin fecha no hay decaimiento
EMA y el score perdería su propiedad temporal (patrón de errores BUDA:
dato parcial es peor que dato ausente).
"""

from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from django.utils import timezone

from apps.core.services.singleflight import SINGLE_FLIGHT_RADAR, single_flight
from apps.nlp.services.sentiment import compute_sentiment, persist_sentiment

logger = logging.getLogger(__name__)

RADAR_MAX_TICKERS = 200  # universo real 33 — margen 6x; protege el timeout 900s
HEADLINE_WINDOW_HOURS = 48  # doctrina FinBERT: halflife 48h
MAX_HEADLINES_PER_TICKER = 30  # H-4: batch GPU acotado + EMA no saturada
RSS_TIMEOUT = 8.0
RSS_RETRY_BACKOFF = 1.0  # H-3: un reintento ante fallo transitorio de Yahoo
RADAR_SLEEP_SECONDS = 1.0  # gentileza con Yahoo entre requests
YAHOO_RSS_URL = "https://feeds.finance.yahoo.com/rss/2.0/headline"

# H-2: whitelist en frontera — el universo agrega watchlist.json editable por
# el operador; un ticker con &/#/espacios inyectaría parámetros en la query.
_TICKER_RE = re.compile(r"^[A-Za-z0-9.\-]{1,16}$")


class RadarFetchError(Exception):
    """Fallo transitorio o estructural del feed RSS de un ticker."""


def _fetch_rss_body(ticker: str) -> str:
    """Cuerpo del feed con 1 reintento ante fallo transitorio (H-3)."""
    url = f"{YAHOO_RSS_URL}?s={ticker}&region=US&lang=en-US"
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            resp = httpx.get(
                url,
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
                timeout=RSS_TIMEOUT,
            )
            resp.raise_for_status()
            return resp.text
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(RSS_RETRY_BACKOFF)
    raise RadarFetchError(f"yahoo rss {ticker}: {last_exc}") from last_exc


def fetch_yahoo_headlines(ticker: str) -> tuple[list[str], list[datetime]]:
    """Titulares con fecha parseable del feed Yahoo del ticker.

    Titulares sin pubDate parseable se descartan (doctrina: sin fecha no hay
    decaimiento temporal). Fallas de red/parseo → RadarFetchError.
    """
    body = _fetch_rss_body(ticker)
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise RadarFetchError(f"yahoo rss {ticker}: XML malformado") from exc

    headlines: list[str] = []
    dates: list[datetime] = []
    for item in root.findall(".//item"):
        title = item.findtext("title")
        if not title or not title.strip():
            continue
        raw_date = item.findtext("pubDate")
        try:
            published = parsedate_to_datetime(raw_date) if raw_date else None
        except (TypeError, ValueError):
            published = None
        if published is None:
            continue
        if published.tzinfo is None:
            published = published.replace(tzinfo=UTC)
        headlines.append(title.strip())
        dates.append(published)
    return headlines, dates


def _fresh_window_headlines(
    headlines: list[str], dates: list[datetime]
) -> tuple[list[str], list[datetime]]:
    """Filtro 48h + cap de titulares (H-4): las MAX más recientes.

    Sin cap, un ticker hiper-noticioso generaría un batch GPU que revienta
    el timeout del motor y contaría failed cada corrida para siempre.
    """
    cutoff = timezone.now() - timedelta(hours=HEADLINE_WINDOW_HOURS)
    fresh = [(h, d) for h, d in zip(headlines, dates, strict=True) if d >= cutoff]
    fresh.sort(key=lambda pair: pair[1], reverse=True)
    fresh = fresh[:MAX_HEADLINES_PER_TICKER]
    if not fresh:
        return [], []
    kept_headlines, kept_dates = zip(*fresh, strict=True)
    return list(kept_headlines), list(kept_dates)


def scan_universe(limit: int = RADAR_MAX_TICKERS) -> dict[str, Any]:
    """Ciclo completo del radar. Nunca lanza: fallos por ticker → failed++."""
    started = time.monotonic()
    with single_flight(SINGLE_FLIGHT_RADAR):
        return _scan_universe_locked(limit=limit, started=started)


def _scan_universe_locked(*, limit: int, started: float) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "universe_total": 0,
        "processed": 0,
        "analyzed": 0,
        "skipped_no_headlines": 0,
        "failed": 0,
        "failed_tickers": [],
    }
    universe = active_universe()
    tickers = list(universe.get("tickers", []))
    stats["universe_total"] = len(tickers)
    if not tickers:
        return _finalize(stats, started)

    tickers = tickers[:limit]
    stats["processed"] = len(tickers)

    for ticker in tickers:
        if not _TICKER_RE.match(ticker):
            # H-2: frontera — un ticker malformado jamás toca la red.
            logger.warning("radar %s: ticker malformado, omitido", ticker)
            stats["failed"] += 1
            stats["failed_tickers"].append(ticker)
            continue
        try:
            headlines, dates = fetch_yahoo_headlines(ticker)
            fresh, fresh_dates = _fresh_window_headlines(headlines, dates)
            if not fresh:
                stats["skipped_no_headlines"] += 1
                continue
            score = compute_sentiment(fresh, published_at=fresh_dates)
            _persist(ticker, fresh, fresh_dates, score)
            stats["analyzed"] += 1
        except Exception as exc:
            logger.warning("radar %s: %s", ticker, exc)
            stats["failed"] += 1
            stats["failed_tickers"].append(ticker)
        time.sleep(RADAR_SLEEP_SECONDS)

    return _finalize(stats, started)


def active_universe() -> dict[str, Any]:
    """Universo activo (fuente de verdad compartida con el WF 01)."""
    from apps.core.services.universe import active_universe as _active

    return _active()


def _persist(ticker: str, headlines: list[str], dates: list[datetime], score: float) -> None:
    from apps.filings.models import Company

    company = Company.objects.filter(ticker=ticker).first()
    if company is None:
        # Ticker del universo sin Company (fuente de universo desincronizada):
        # cuenta como fallo de persistencia, no como análisis.
        raise RuntimeError(f"ticker no ingerido: {ticker}")
    persist_sentiment(company, headlines, dates, score)


def _finalize(stats: dict[str, Any], started: float) -> dict[str, Any]:
    """Telemetría de corrida (SystemEvent SCORE por sesión de radar).

    H-1: best-effort — un fallo de telemetría jamás pierde la corrida ya
    completada ni viola la doctrina 'nunca lanza' de scan_universe.
    """
    from apps.core.models import SystemEvent

    stats["duration_seconds"] = round(time.monotonic() - started, 1)
    try:
        SystemEvent.objects.create(
            company=None,
            kind=SystemEvent.Kind.SCORE,
            message=(
                f"radar semántico: {stats['analyzed']} analizados, "
                f"{stats['skipped_no_headlines']} sin titulares frescos, "
                f"{stats['failed']} fallos (universo {stats['universe_total']})"
            ),
            payload=dict(stats),
        )
    except Exception:
        logger.exception("telemetría del radar no persistida")
    return stats
