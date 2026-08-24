"""Caza Total (Fase 42): barrido del universo SEC completo, por lotes.

Añade al Motor de Descubrimiento la superficie que los índices ignoran:
micro/small caps fuera de S&P 400/600. Enumeración determinista, reanudable
sin contabilidad nueva y supervivientes persistidos línea a línea.

Ejemplos:
  python manage.py sweep_sec                                   # barrida completa
  python manage.py sweep_sec --offset 3000 --chunk 1000        # lote nocturno n8n
  python manage.py sweep_sec --survivors-file joyas.txt        # TXT para hunt
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import IO, Any, cast

from django.core.management.base import BaseCommand
from django.utils import timezone as dj_timezone
from rich.console import Console
from rich.table import Table

from apps.core.services.pipeline import run_ingest_steps
from apps.core.utils.logs import restore_log_levels, silence_transport_logs
from apps.core.utils.universe import full_local_universe
from apps.filings.models import Company, IngestionBlock
from apps.filings.services.block_ledger import blocked_reason
from apps.filings.services.ingestion import ingest_company
from apps.fundamentals.services.statements import ingest_statements
from apps.market.models import SweepSurvivor
from apps.market.services.prices import ingest_prices
from apps.market.services.screener import _db_metrics, _passes_filters

logger = logging.getLogger(__name__)

DEFAULT_FRESH_DAYS = 7
SWEEPS_DIR = Path(__file__).resolve().parents[4] / "data" / "sweeps"


class Command(BaseCommand):
    help = (
        "Barre el universo SEC completo (F42): ingesta por ticker vía runner "
        "compartido + firewall local. Reanudable por offset/chunk; salta "
        "bloqueados del ledger y tickers con telemetría OK reciente."
    )

    def add_arguments(self, parser):
        parser.add_argument("--offset", type=int, default=0, help="inicio en universo ordenado")
        parser.add_argument(
            "--chunk", type=int, default=0, help="tamaño del lote (0 = hasta el final)"
        )
        parser.add_argument(
            "--fresh-days",
            type=int,
            default=DEFAULT_FRESH_DAYS,
            help="saltar tickers con ingesta OK de menos de N días (0 = re-barre todo)",
        )
        parser.add_argument(
            "--output",
            type=str,
            default=None,
            help="JSONL incremental de supervivientes (default: data/sweeps/sweep_<ts>.jsonl)",
        )
        parser.add_argument(
            "--survivors-file", type=str, default=None, help="TXT con tickers supervivientes"
        )

    def handle(self, *args, **options):
        previous = silence_transport_logs()
        try:
            self._run(options)
        finally:
            restore_log_levels(previous)

    def _run(self, options) -> None:
        console = Console(file=cast(IO[str], self.stdout))
        universe = full_local_universe()
        end = options["offset"] + options["chunk"] if options["chunk"] else len(universe)
        queue = universe[options["offset"] : end]
        console.print(
            f"[bold]Caza Total[/]: universo={len(universe)} "
            f"lote=[{options['offset']}:{end}) → {len(queue)} tickers"
        )
        if not queue:
            return

        blocked = set(IngestionBlock.objects.values_list("ticker", flat=True))
        fresh_until = self._fresh_tickers(options["fresh_days"])
        # F1/F2: cada corrida su archivo — crash-safe incondicional y sin
        # duplicados de append entre re-ejecuciones.
        output_path = (
            Path(options["output"])
            if options["output"]
            else SWEEPS_DIR / f"sweep_{dj_timezone.now():%Y%m%d_%H%M%S_%f}.jsonl"
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        console.print(f"Supervivientes → [underline]{output_path}[/]")
        handle = output_path.open("a", encoding="utf-8")
        processed = skipped_blocked = skipped_fresh = failed = 0
        survivors: list[dict[str, Any]] = []
        try:
            for symbol in queue:
                if symbol in blocked or blocked_reason(symbol):
                    skipped_blocked += 1
                    continue
                if symbol in fresh_until:
                    skipped_fresh += 1
                    continue
                steps = [
                    ("filings", lambda s=symbol: ingest_company(s)),
                    (
                        "financials annual",
                        lambda s=symbol: ingest_statements(s, "income", period="annual"),
                    ),
                    (
                        "financials annual",
                        lambda s=symbol: ingest_statements(s, "balance", period="annual"),
                    ),
                    (
                        "financials annual",
                        lambda s=symbol: ingest_statements(s, "cash", period="annual"),
                    ),
                    ("prices", lambda s=symbol: ingest_prices(s)),
                ]
                errors = run_ingest_steps(symbol, steps)
                processed += 1
                time.sleep(0.2)  # cortesía SEC
                if errors:
                    failed += 1
                    continue
                company = Company.objects.filter(ticker=symbol).first()
                metrics = _db_metrics(company) if company is not None else None
                if metrics and _passes_filters(metrics, None, symbol):
                    row = {"symbol": symbol, **metrics}
                    survivors.append(row)
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                    handle.flush()
                    # F47: joya consultable desde DB (informe semanal).
                    SweepSurvivor.objects.update_or_create(
                        company=company,
                        swept_at=dj_timezone.now().date(),
                        defaults={
                            "fcf_yield": metrics.get("fcfYieldTTM"),
                            "debt_to_equity": metrics.get("debtToEquityTTM"),
                            "revenue_growth": metrics.get("revenueGrowthTTMYoy"),
                            "gross_margin": metrics.get("grossProfitMarginTTM"),
                        },
                    )
            next_offset = min(end, len(universe))
            done = next_offset >= len(universe)
            self._summary(console, processed, failed, skipped_blocked, skipped_fresh, survivors)
            console.print(
                f"Siguiente offset: {next_offset}"
                + (" (campaña completa)" if done else f" — reanuda con --offset {next_offset}")
            )
        finally:
            handle.close()
            if options["survivors_file"]:
                Path(options["survivors_file"]).write_text(
                    "\n".join(s["symbol"] for s in survivors) + "\n", encoding="utf-8"
                )

    def _fresh_tickers(self, fresh_days: int) -> set[str]:
        """Tickers con última corrida OK dentro de la ventana: no retrabajar."""
        if fresh_days <= 0:
            return set()
        from datetime import timedelta

        from django.db.models import F
        from django.utils import timezone

        from apps.core.models import IngestionRun

        since = timezone.now() - timedelta(days=fresh_days)
        recent_ok = IngestionRun.objects.filter(
            created_at__gte=since, ok_steps=F("total_steps")
        ).values_list("ticker", flat=True)
        return set(recent_ok)

    def _summary(
        self,
        console: Console,
        processed: int,
        failed: int,
        blocked: int,
        fresh: int,
        survivors: list[dict[str, Any]],
    ) -> None:
        table = Table(title="Caza Total — resumen")
        for col in ("TICKER", "FCF Yield", "Debt/Equity", "Growth YoY"):
            table.add_column(col, justify="right")
        for row in sorted(survivors, key=lambda r: -(r.get("fcfYieldTTM") or 0)):
            table.add_row(
                str(row.get("symbol") or ""),
                f"{(row.get('fcfYieldTTM') or 0) * 100:.1f}%",
                f"{row.get('debtToEquityTTM') or 0:.2f}",
                f"{(row.get('revenueGrowthTTMYoy') or 0) * 100:.1f}%",
            )
        console.print(table)
        console.print(
            f"Procesados={processed} fallidos={failed} "
            f"bloqueados_skip={blocked} frescos_skip={fresh} supervivientes={len(survivors)}"
        )
