"""Análisis Deep NLP del 10-K (F31.2): riesgo GPU + dependencias estructurales.

Ejemplos:
  python manage.py analyze_10k --ticker LMT
"""

from __future__ import annotations

import logging
from typing import IO, cast

from django.core.management.base import BaseCommand, CommandError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from apps.filings.services.edgar_parser import extract_10k
from apps.nlp.services.tenk_analysis import section_risk_scores
from apps.supply_chain.management.commands.calibrate_tribunal import ensure_data
from apps.supply_chain.services.risk_extractor import extract_dependencies

SECTION_LABELS = {
    "item_1": "ITEM 1 (Business)",
    "item_1a": "ITEM 1A (Risk Factors)",
    "item_3": "ITEM 3 (Legal)",
    "item_7": "ITEM 7 (MD&A)",
}

_NOISY_LOGGERS = (
    "httpx",
    "httpcore",
    "urllib3",
    "openbb",
    "openbb_core",
    "asyncio",
    "apps.core.services.client",
    "apps.market.services.prices",
    "apps.fundamentals.services.statements",
    "apps.filings.services.profile",
    "apps.filings.services.ingestion",
    "apps.supply_chain.management.commands.calibrate_tribunal",
)


def _silence_transport_logs() -> dict[str, int]:
    previous: dict[str, int] = {}
    for name in _NOISY_LOGGERS:
        lg = logging.getLogger(name)
        previous[name] = lg.level
        lg.setLevel(logging.CRITICAL)
    return previous


def _restore_log_levels(previous: dict[str, int]) -> None:
    for name, level in previous.items():
        logging.getLogger(name).setLevel(level)


def _score_color(score: float) -> str:
    if score <= -0.25:
        return "red"
    if score <= -0.05:
        return "yellow"
    return "green"


class Command(BaseCommand):
    help = "Deep NLP del 10-K: riesgo FinBERT por sección (GPU) y dependencias estructurales (LLM)."

    def add_arguments(self, parser):
        parser.add_argument("--ticker", type=str, required=True, help="ticker a analizar")
        parser.add_argument("--model", type=str, default=None, help="override del modelo LLM")
        parser.add_argument(
            "--force",
            action="store_true",
            help="ignora dependencies_json cacheado y re-evalúa el LLM",
        )

    def handle(self, *args, **options):
        previous = _silence_transport_logs()
        try:
            self._run(options)
        finally:
            _restore_log_levels(previous)

    def _run(self, options) -> None:
        console = Console(file=cast(IO[str], self.stdout))
        symbol = options["ticker"].upper().strip()

        errors = ensure_data(symbol)
        if errors:
            raise CommandError(f"ingesta incompleta para {symbol}: {errors[0]}")
        record = extract_10k(symbol)

        console.print(
            Panel(
                f"{symbol}  ·  10-K {record.filing_date}",
                title="ANÁLISIS DEEP NLP (RTX 5070 Ti + LLM)",
                border_style="bright_blue",
            )
        )

        if console.is_terminal:
            with console.status("[bold]FinBERT puntuando secciones en GPU...[/bold]"):
                scores = section_risk_scores(record)
        else:
            console.print("[bold]FinBERT puntuando secciones en GPU...[/bold]")
            scores = section_risk_scores(record)

        table = Table(title="RIESGO POR SECCIÓN (FinBERT GPU)", show_header=True)
        table.add_column("Sección")
        table.add_column("Score", justify="right")
        table.add_column("Lectura")
        for key, label in SECTION_LABELS.items():
            score = scores.get(key)
            if score is None:
                table.add_row(label, "—", Text("vacía", style="dim"))
                continue
            if score <= -0.25:
                lectura = "carga de riesgo ALTA"
            elif score <= -0.05:
                lectura = "tono mixto"
            else:
                lectura = "tono neutral/positivo"
            table.add_row(label, f"{score:+.2f}", Text(lectura, style=_score_color(score)))
        console.print(table)

        console.print()
        if console.is_terminal:
            with console.status("[bold]Extrayendo dependencias (LLM)...[/bold]"):
                deps = extract_dependencies(
                    record, model=options["model"], force=options["force"]
                ).model_dump()
        else:
            console.print("[bold]Extrayendo dependencias (LLM)...[/bold]")
            deps = extract_dependencies(
                record, model=options["model"], force=options["force"]
            ).model_dump()

        console.print(
            Panel(Text("DEPENDENCIAS ESTRUCTURALES", style="bold"), border_style="bright_black")
        )
        customers = deps.get("customers", [])
        if customers:
            for c in customers:
                pct = c.get("concentration_pct")
                flag = f" [{pct:g}%]" if isinstance(pct, (int, float)) else ""
                style = "red" if isinstance(pct, (int, float)) and pct >= 10 else "white"
                console.print(Text(f"  • {c.get('name', '?')}{flag}", style=style))
                ev = c.get("evidence")
                if ev:
                    console.print(Text(f"      {ev}", style="dim"))
        else:
            console.print(Text("  (sin clientes concentrados identificados)", style="dim"))
        suppliers = deps.get("suppliers", [])
        if suppliers:
            console.print(Text("Cuellos de proveedores:", style="bold"))
            for s in suppliers:
                bottleneck = f" — {s.get('bottleneck')}" if s.get("bottleneck") else ""
                console.print(Text(f"  • {s.get('name', '?')}{bottleneck}", style="yellow"))
        legal = deps.get("legal_risks", [])
        if legal:
            console.print(Text("Cisnes negros legales (Item 3):", style="bold"))
            for legal_risk in legal:
                console.print(
                    Text(
                        f"  • [{legal_risk.get('severity', '?')}] "
                        f"{legal_risk.get('description', '?')}",
                        style="red",
                    )
                )
