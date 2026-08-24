"""Golden set dinámico (Fase 40): proponer casos validados POR EL MERCADO.

Solo entran tickers donde el outcome maduro confirma al Tribunal
(hit con |alpha| >= umbral): el validador es el precio, no otro LLM.
Sin --write solo propone (gate humano); con --write añade al set activo.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import IO, cast

from django.core.management.base import BaseCommand
from rich.console import Console
from rich.table import Table

from apps.supply_chain.models import VerdictOutcome
from apps.supply_chain.services.outcomes import build_scorecard, is_hit

GOLDEN_SET_PATH = Path(__file__).resolve().parents[4] / "tests" / "fixtures" / "golden_set.json"


class Command(BaseCommand):
    help = (
        "Propone entradas de golden set a partir de outcomes validados por el mercado "
        "(hit con |alpha| >= --min-alpha). Dedup por ticker y contra el set existente."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--min-alpha", type=float, default=15.0, help="|alpha| mínimo en %% (default 15)"
        )
        parser.add_argument("--top", type=int, default=10, help="máximo de propuestas (default 10)")
        parser.add_argument(
            "--write", action="store_true", help="añade las propuestas al golden set activo"
        )
        parser.add_argument(
            "--path", type=str, default=None, help="ruta del golden set (default: fixtures)"
        )

    def handle(self, *args, **options):
        console = Console(file=cast(IO[str], self.stdout))
        rows = (
            VerdictOutcome.objects.filter(
                status=VerdictOutcome.Status.MATURED, alpha_pct__isnull=False
            )
            .select_related("verdict", "verdict__company")
            .order_by("-created_at")
        )
        threshold = options["min_alpha"]
        best_by_ticker: dict[str, VerdictOutcome] = {}
        for row in rows:
            alpha = float(row.alpha_pct)
            if not is_hit(row.verdict.verdict, alpha) or abs(alpha) < threshold:
                continue
            current = best_by_ticker.get(row.verdict.company.ticker)
            if current is None or abs(float(current.alpha_pct)) < abs(alpha):
                best_by_ticker[row.verdict.company.ticker] = row

        path = Path(options["path"]) if options["path"] else GOLDEN_SET_PATH
        existing = {t["ticker"] for t in json.loads(path.read_text())["tickers"]}
        proposals = [
            row
            for ticker, row in sorted(
                best_by_ticker.items(),
                key=lambda kv: abs(float(kv[1].alpha_pct)),
                reverse=True,
            )[: options["top"]]
            if ticker not in existing
        ]
        if not proposals:
            console.print("[yellow]Sin candidatos: ningún outcome validado supera el umbral.[/]")
            return

        table = Table(title=f"Candidatos golden set (|alpha| >= {threshold}%)")
        for col in ("TICKER", "VEREDICTO", "ALPHA %", "SOURCE", "FECHA"):
            table.add_column(col)
        for row in proposals:
            table.add_row(
                row.verdict.company.ticker,
                row.verdict.verdict,
                f"{float(row.alpha_pct):+.1f}",
                row.verdict.source,
                str(row.verdict.created_at.date()),
            )
        console.print(table)

        if not options["write"]:
            console.print("[dim]Vista previa: pasa --write para añadirlos al set.[/]")
            return
        data = json.loads(path.read_text())
        data["tickers"].extend(
            {
                "ticker": row.verdict.company.ticker,
                "expected": [row.verdict.verdict],
                "category": "outcome_validated",
            }
            for row in proposals
        )
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        console.print(f"[green]{len(proposals)} entradas añadidas a {path}[/]")

        # Telemetría de cortesía: estado global del comité tras el refresco.
        card = build_scorecard()
        console.print(f"Scorecard global: n={card['n']} hit_rate={card['hit_rate_pct']}%")
