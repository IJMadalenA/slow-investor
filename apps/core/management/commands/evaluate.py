"""Evaluación táctica de un ticker (F29): ingesta + radar + banderas + CIO.

Ejemplos:
  python manage.py evaluate --ticker MSFT
  python manage.py evaluate --ticker MSFT --model qwen/qwen3-30b-a3b

Salida de consola impecable vía rich: métricas clave, sentimiento FinBERT,
banderas [SYSTEM FLAG] y veredicto final del CIO con rationale completo.
Los logs HTTP/upstream se silencian para no ensuciar la interfaz.
"""

from __future__ import annotations

from typing import IO, cast

from django.core.management.base import BaseCommand, CommandError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from apps.core.services import pipeline
from apps.core.services.evaluation import (
    collect_sentiment,
    flags_lines,
    metrics_pairs,
)
from apps.core.utils.logs import restore_log_levels, silence_transport_logs
from apps.supply_chain.services import verdict_store
from apps.supply_chain.services.tribunal import expand_rationale, run_tribunal

VERDICT_COLORS = {
    "STRONG_BUY": "green",
    "BUY": "green",
    "SPECULATIVE_BUY": "cyan",
    "WEAK_SELL": "yellow",
    "SELL": "orange1",
    "TOXIC": "red",
    "UNPARSEABLE": "magenta",
}


def _try_expand(
    symbol: str,
    result,
    metrics: list[tuple[str, str]],
    flags: list[str],
    *,
    model: str | None,
    console: Console,
) -> str | None:
    """Expansión con diagnóstico visible: nunca rompe el comando."""
    try:
        return expand_rationale(
            symbol,
            result.verdict,
            result.rationale,
            result.quant,
            result.supply,
            result.geopolitical,
            result.devil,
            metrics,
            flags,
            model=model,
        )
    except Exception as exc:
        console.print(Text(f"  [análisis] {str(exc)[:140]}", style="dim"))
        return None


class Command(BaseCommand):
    help = "Evaluación táctica completa de un ticker: ingesta, radar, banderas y veredicto del CIO."

    def add_arguments(self, parser):
        parser.add_argument("--ticker", type=str, required=True, help="ticker a evaluar")
        parser.add_argument("--model", type=str, default=None, help="override del modelo LLM")

    def handle(self, *args, **options):
        previous = silence_transport_logs()
        try:
            self._run(options)
        finally:
            restore_log_levels(previous)

    def _run(self, options) -> None:
        console = Console(file=cast(IO[str], self.stdout))
        symbol = options["ticker"].upper().strip()

        errors = pipeline.ensure_data(symbol)
        if errors:
            raise CommandError(f"ingesta incompleta para {symbol}: {errors[0]}")

        from apps.filings.models import Company

        company = Company.objects.filter(ticker=symbol).first()
        if company is None:
            raise CommandError(f"ticker no ingerido: {symbol}")

        score, sentiment_line = collect_sentiment(company)

        console.print(
            Panel(
                Text(
                    f"{company.name or symbol}  ·  {symbol}",
                    style="bold white",
                    justify="center",
                ),
                title="EVALUACIÓN TÁCTICA",
                border_style="bright_blue",
            )
        )

        table = Table(title="MÉTRICAS CLAVE", show_header=False, box=None)
        table.add_column(style="dim")
        table.add_column(style="bold", justify="right")
        metrics = metrics_pairs(company)
        for row_label, row_value in metrics:
            table.add_row(row_label, row_value)
        console.print(table)

        if "sin datos" not in sentiment_line:
            color = (
                "green" if (score or 0) >= 0.15 else "red" if (score or 0) <= -0.15 else "yellow"
            )
            console.print(Text(sentiment_line, style=color))
        else:
            console.print(Text(sentiment_line, style="dim"))

        flags = flags_lines(company, score)
        console.print(Text("BANDERAS DEL SISTEMA:", style="bold"))
        if flags:
            for flag in flags:
                console.print(Text(f"  {flag}", style="yellow"))
        else:
            console.print(Text("  (sin banderas)", style="dim"))

        from apps.filings.models import Filing10K
        from apps.supply_chain.services.risk_extractor import (
            RiskExtraction,
            summarize_dependencies,
        )

        tenk = Filing10K.objects.filter(company=company).order_by("-filing_date").first()
        if tenk is not None and tenk.dependencies_json:
            extraction = RiskExtraction.model_validate(tenk.dependencies_json)
            summary = summarize_dependencies(extraction)
            if summary:
                console.print(
                    Panel(
                        Text(summary, style="yellow"),
                        title="CUELLOS DE BOTELLA Y RIESGOS (SEC 10-K)",
                        border_style="yellow",
                    )
                )
        elif tenk is not None:
            console.print(
                Text("(inteligencia 10-K: requiere escaneo previo con analyze_10k)", style="dim")
            )

        console.print()
        if console.is_terminal:
            with console.status("[bold]Tribunal deliberando (5 roles LLM)...[/bold]"):
                result = run_tribunal(symbol, model=options["model"])
        else:
            console.print("[bold]Tribunal deliberando (5 roles LLM)...[/bold]")
            result = run_tribunal(symbol, model=options["model"])

        color = VERDICT_COLORS.get(result.verdict, "white")
        verdict_store.record_verdict(result, source="evaluate")
        console.print(
            Panel(
                Text(result.verdict, style=f"bold {color}", justify="center"),
                title="VEREDICTO FINAL DEL CIO",
                border_style=color,
            )
        )
        console.print(
            Panel(
                result.rationale,
                title="RATIONALE",
                border_style="bright_black",
            )
        )
        if console.is_terminal:
            with console.status("[bold]Redactando análisis detallado...[/bold]"):
                analysis = _try_expand(
                    symbol, result, metrics, flags, model=options["model"], console=console
                )
        else:
            console.print("[bold]Redactando análisis detallado...[/bold]")
            analysis = _try_expand(
                symbol, result, metrics, flags, model=options["model"], console=console
            )
        if analysis is not None:
            console.print(
                Panel(
                    analysis,
                    title="ANÁLISIS DETALLADO",
                    border_style="bright_black",
                )
            )
        else:
            console.print(Text("ANÁLISIS DETALLADO no disponible (LLM falló)", style="dim"))
