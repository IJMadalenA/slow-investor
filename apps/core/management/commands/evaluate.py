"""Evaluación táctica de un ticker (F29): ingesta + radar + banderas + CIO.

Ejemplos:
  python manage.py evaluate --ticker MSFT
  python manage.py evaluate --ticker MSFT --model qwen/qwen3-30b-a3b

Salida de consola impecable vía rich: métricas clave, sentimiento FinBERT,
banderas [SYSTEM FLAG] y veredicto final del CIO con rationale completo.
Los logs HTTP/upstream se silencian para no ensuciar la interfaz.
"""

from __future__ import annotations

import logging
from typing import IO, cast

from django.core.management.base import BaseCommand, CommandError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from apps.supply_chain.management.commands.calibrate_tribunal import ensure_data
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

_NOISY_LOGGERS = (
    "httpx",
    "httpcore",
    "urllib3",
    "openbb",
    "openbb_core",
    "asyncio",
    # Cascada e ingesta: los fallos de provider individuales (FMP 402/429)
    # se recuperan en silencio por el siguiente eslabón; solo interesa el
    # error final (CommandError), nunca los warnings de la cascada.
    "apps.core.services.client",
    "apps.market.services.prices",
    "apps.fundamentals.services.statements",
    "apps.filings.services.profile",
    "apps.filings.services.ingestion",
    "apps.supply_chain.management.commands.calibrate_tribunal",
)


def _silence_transport_logs() -> dict[str, int]:
    """Silencia loggers ruidosos y devuelve sus niveles previos (restaurables)."""
    previous: dict[str, int] = {}
    for name in _NOISY_LOGGERS:
        lg = logging.getLogger(name)
        previous[name] = lg.level
        lg.setLevel(logging.CRITICAL)
    return previous


def _restore_log_levels(previous: dict[str, int]) -> None:
    for name, level in previous.items():
        logging.getLogger(name).setLevel(level)


def _fmt_money(value: float | None) -> str:
    if value is None:
        return "—"
    return f"${value / 1e9:.1f}B"


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.1f}%"


def _metrics_rows(company) -> list[tuple[str, str]]:
    from apps.fundamentals.models import Statement
    from apps.fundamentals.services.derivatives import derivatives_snapshot
    from apps.fundamentals.services.ratios import _div

    snap = derivatives_snapshot(company)
    debt_to_equity: float | None = None
    balance = (
        Statement.objects.filter(company=company, statement_type="balance", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    )
    if balance:
        debt_to_equity = _div(
            (balance.data or {}).get("total_liabilities"),
            (balance.data or {}).get("total_equity"),
        )
    return [
        ("FCF (último FY)", _fmt_money(snap["fcf"])),
        ("Revenue CAGR 3Y", _fmt_pct(snap["revenue_cagr_3y"])),
        ("Revenue CAGR 5Y", _fmt_pct(snap["revenue_cagr_5y"])),
        ("Margen operativo", _fmt_pct(snap["operating_margin"])),
        ("FCF / Net Income", _fmt_pct(snap["fcf_to_net_income"])),
        ("Deuda / Equity", _fmt_pct(debt_to_equity)),
    ]


def _flags_lines(company, sentiment_score: float | None) -> list[str]:
    from apps.fundamentals.services.derivatives import sentiment_flags, system_flags

    raw = system_flags(company) + sentiment_flags(company, sentiment_score)
    return [line.strip() for line in raw.splitlines() if "[SYSTEM FLAG" in line]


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

        from apps.filings.models import Company
        from apps.nlp.models import CompanySentiment

        company = Company.objects.filter(ticker=symbol).first()
        if company is None:
            raise CommandError(f"ticker no ingerido: {symbol}")

        sentiment = CompanySentiment.objects.filter(company=company).first()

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
        metrics = _metrics_rows(company)
        for label, value in metrics:
            table.add_row(label, value)
        console.print(table)

        if sentiment is not None:
            score = sentiment.sentiment_score
            color = "green" if score >= 0.15 else "red" if score <= -0.15 else "yellow"
            console.print(
                Text(
                    f"SENTIMIENTO (FinBERT): {score:+.2f}  [{sentiment.polarity}]",
                    style=color,
                )
            )
        else:
            console.print(Text("SENTIMIENTO (FinBERT): sin datos de radar", style="dim"))

        flags = _flags_lines(company, sentiment.sentiment_score if sentiment else None)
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
