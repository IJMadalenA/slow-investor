"""Backfill de CompanySentiment (F55.4): FinBERT sobre el universo activo.

Fuente de titulares: SearXNG interno (`get_company_news`) — cero APIs de pago.
Score: `compute_sentiment` → nlp_engine GPU local. Checkpoint natural: las
empresas que YA tienen fila CompanySentiment se saltan (reanudable gratis con
--force para re-analizar).

Uso:
  python manage.py sentiment_backfill            # piloto --limit 50
  python manage.py sentiment_backfill --limit 200 --sleep 1.0
  python manage.py sentiment_backfill --force --limit 50

Sin titulares del proveedor → la empresa se omite SIN guardar fila (la próxima
corrida reintenta). Fallo del motor → sigue con la siguiente y suma al resumen.
"""

from __future__ import annotations

import json
import logging
import time

from django.core.management.base import BaseCommand

from apps.market.services.news import get_company_news
from apps.nlp.models import CompanySentiment
from apps.nlp.services.sentiment import compute_sentiment

logger = logging.getLogger("apps")


class Command(BaseCommand):
    help = "Backfill de sentimiento FinBERT sobre el universo activo (checkpoint = fila existente)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50, help="máximo de empresas a procesar")
        parser.add_argument(
            "--sleep", type=float, default=0.5, help="pausa entre empresas (SearXNG)"
        )
        parser.add_argument(
            "--force", action="store_true", help="re-analizar aunque ya tengan fila"
        )

    def handle(self, *args, **options):
        from apps.core.services.margin_watch import build_watchlist
        from apps.filings.models import Company

        limit = max(1, options["limit"])
        sleep_s = max(0.0, options["sleep"])
        force = options["force"]

        symbols = sorted(build_watchlist())
        existing = set(CompanySentiment.objects.values_list("company__ticker", flat=True))
        pending = [s for s in symbols if force or s not in existing][:limit]

        self.stdout.write(
            f"universo activo: {len(symbols)} · con fila: {len(existing)}"
            f" · a procesar: {len(pending)}"
        )

        scored = no_news = failed = 0
        for index, symbol in enumerate(pending, start=1):
            company = Company.objects.filter(ticker=symbol).first()
            if company is None:
                continue
            try:
                news = get_company_news(symbol, company.name or symbol)
                if not news:
                    no_news += 1
                    continue
                headlines = [item["title"] for item in news if item.get("title")]
                if not headlines:
                    no_news += 1
                    continue
                score = compute_sentiment(headlines)
                CompanySentiment.objects.update_or_create(
                    company=company,
                    defaults={
                        "sentiment_score": score,
                        "source_data": json.dumps(news, ensure_ascii=False),
                    },
                )
                scored += 1
                self.stdout.write(f"[OK] {symbol}: {score:+.3f}")
            except Exception as exc:
                failed += 1
                logger.warning("sentiment_backfill %s falló: %s", symbol, exc)
            if index < len(pending) and sleep_s:
                time.sleep(sleep_s)
        self.stdout.write(
            self.style.SUCCESS(
                f"resumen: {scored} puntuadas · {no_news} sin titulares · "
                f"{failed} fallos · {max(0, len(pending) - scored - no_news - failed)} omitidas"
            )
        )
