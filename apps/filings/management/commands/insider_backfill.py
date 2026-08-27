"""Backfill de InsiderTransaction (F56.a): convicción interna sobre el universo.

Gemelo de `sentiment_backfill`: recorre el universo activo (build_watchlist)
llamando al `ingest_insiders` existente — idempotente por dedupe
(accession_number, row_index), que es el checkpoint natural. Con el fix del
resolver XSL (56.a) los Form 4 que antes se descartaban como "XML corrupto"
(now HTML renderizado del viewer EDGAR) ya no llegan a fallar.

Uso:
  python manage.py insider_backfill                 # piloto --limit 20
  python manage.py insider_backfill --limit 50 --sleep 0.5
  python manage.py insider_backfill --force --limit 20   # re-ingesta completa

Respeto al rate limit de la SEC: --sleep entre empresas (0.2s por defecto) +
el User-Agent de la casa en cada request (document.py).
"""

from __future__ import annotations

import logging
import time

from django.core.management.base import BaseCommand

from apps.filings.services.insider import ingest_insiders

logger = logging.getLogger("apps")


class Command(BaseCommand):
    help = (
        "Backfill de compras insider (Form 4) sobre el universo activo."
        " Checkpoint = dedupe accession+row."
    )

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=20, help="máximo de empresas a procesar")
        parser.add_argument(
            "--sleep", type=float, default=0.2, help="pausa entre empresas (SEC politeness)"
        )
        parser.add_argument(
            "--force", action="store_true", help="re-ingestar aunque ya tengan transacciones"
        )

    def handle(self, *args, **options):
        from apps.core.services.margin_watch import build_watchlist
        from apps.filings.models import Company, InsiderTransaction

        limit = max(1, options["limit"])
        sleep_s = max(0.0, options["sleep"])
        force = options["force"]

        symbols = sorted(build_watchlist())
        if not force:
            with_rows = set(InsiderTransaction.objects.values_list("company__ticker", flat=True))
            pending = [s for s in symbols if s not in with_rows]
        else:
            pending = list(symbols)
        pending = pending[:limit]

        self.stdout.write(f"universo activo: {len(symbols)} · a procesar: {len(pending)}")

        totals = {"created": 0, "updated": 0, "filings_seen": 0}
        with_purchases = no_cik = 0
        for index, symbol in enumerate(pending, start=1):
            company = Company.objects.filter(ticker=symbol).first()
            if company is None or not company.cik:
                no_cik += 1
                continue
            try:
                result = ingest_insiders(symbol)
            except Exception as exc:  # ingest_insiders nunca lanza, defensa extra
                logger.warning("insider_backfill %s falló: %s", symbol, exc)
                continue
            for key in totals:
                totals[key] += result.get(key, 0)
            # C1: solo las que APORTARON filas nuevas cuentan como "con compras"
            # — una re-ingesta idempotente (updated sin created) no es señal.
            if result["created"]:
                with_purchases += 1
                self.stdout.write(
                    f"[OK] {symbol}: {result['created']}+{result['updated']} "
                    f"sobre {result['filings_seen']} Form 4"
                )
            if index < len(pending) and sleep_s:
                time.sleep(sleep_s)

        self.stdout.write(
            self.style.SUCCESS(
                f"resumen: {with_purchases} empresas con compras · "
                f"{totals['created']} creadas · {totals['updated']} actualizadas · "
                f"{totals['filings_seen']} Form 4 vistos · {no_cik} sin CIK"
            )
        )
