"""Bucle de Caza (F34): del screener al tribunal, sin manos humanas.

Cierra el dead-end del Motor de Descubrimiento: supervivientes del screener
→ ingesta idempotente → tribunal (5 roles LLM) → ranking por veredicto.

Ejemplos:
  python manage.py hunt
  python manage.py hunt --top 5
  python manage.py hunt --universe-file universe.txt --model qwen/qwen3-30b-a3b
"""

from __future__ import annotations

from typing import IO, Any, cast

from django.core.management.base import BaseCommand, CommandError
from rich.console import Console
from rich.table import Table
from rich.text import Text

from apps.core.utils.logs import restore_log_levels, silence_transport_logs
from apps.supply_chain.management.commands.calibrate_tribunal import ensure_data
from apps.supply_chain.services.tribunal import SIX_LEVELS, run_tribunal

VERDICT_RANK = {level: index for index, level in enumerate(SIX_LEVELS)}

# Eval T11: deepseek-v4-flash, 6 tickers, $0.024 → ~$0.004/tribunal completo.
COST_PER_TICKER = 0.004

TABLE_COLUMNS = ("TICKER", "VERDICT", "FCF Yield", "Gross Margin", "Debt/Equity", "RATIONALE")


def rank_survivors(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ordena el ranking: compra primero (escala oficial) y dentro, FCF yield desc.

    SKIP/ERROR/veredictos no parseables caen al final.
    """

    def sort_key(row: dict[str, Any]) -> tuple[int, float]:
        verdict = str(row.get("verdict") or "")
        rank = VERDICT_RANK.get(verdict, len(SIX_LEVELS))
        fcf = row.get("fcfYieldTTM")
        return (rank, -(float(fcf) if isinstance(fcf, (int, float)) else 0.0))

    return sorted(rows, key=sort_key)


class Command(BaseCommand):
    help = "Cierra el bucle de descubrimiento: screener → ingesta → tribunal → ranking."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100, help="universo del screener")
        parser.add_argument(
            "--top", type=int, default=10, help="supervivientes que pasan al tribunal"
        )
        parser.add_argument(
            "--universe-file", type=str, default=None, help="plan B: tickers locales"
        )
        parser.add_argument("--model", type=str, default=None, help="override del modelo LLM")

    def handle(self, *args, **options):
        previous = silence_transport_logs()
        try:
            self._run(options)
        finally:
            restore_log_levels(previous)

    def _run(self, options) -> None:
        console = Console(file=cast(IO[str], self.stdout))
        from apps.market.management.commands.screen_market import _read_tickers
        from apps.market.services import screener as svc

        if options["universe_file"]:
            rows = svc.screen_from_universe(_read_tickers(options["universe_file"]))
        else:
            try:
                rows = svc.screen_market(limit=options["limit"])
            except svc.ScreenerUnavailableError as exc:
                raise CommandError(str(exc)) from exc
        if not rows:
            console.print(
                "[yellow]Sin supervivientes: relaja filtros o revisa el tier FMP.[/yellow]"
            )
            return

        queue = rows[: options["top"]]
        console.print(f"Supervivientes: {len(rows)} → Tribunal: {len(queue)}")
        results: list[dict[str, Any]] = []
        for row in queue:
            symbol = str(row.get("symbol") or "")
            if not symbol:
                continue
            console.print(Text(f"Tribunal deliberando {symbol}...", style="bold"))
            errors = ensure_data(symbol)
            if errors:
                results.append({**row, "verdict": "SKIP", "rationale": errors[0][:60]})
                console.print(Text(f"  SKIP {symbol}: {errors[0][:80]}", style="dim"))
                continue
            try:
                result = run_tribunal(symbol, model=options["model"])
            except Exception as exc:
                results.append({**row, "verdict": "ERROR", "rationale": str(exc)[:60]})
                console.print(Text(f"  ERROR {symbol}: {str(exc)[:80]}", style="red"))
                continue
            results.append({**row, "verdict": result.verdict, "rationale": result.rationale})

        table = Table(title="CAZA (F34): ranking del Tribunal", show_lines=True)
        for col in TABLE_COLUMNS:
            table.add_column(col, justify="right" if col != "RATIONALE" else "left")
        for r in rank_survivors(results):
            table.add_row(
                str(r.get("symbol") or ""),
                str(r.get("verdict") or "—"),
                f"{(r.get('fcfYieldTTM') or 0) * 100:.1f}%",
                f"{(r.get('grossProfitMarginTTM') or 0) * 100:.1f}%",
                f"{r.get('debtToEquityTTM') or 0:.2f}",
                str(r.get("rationale") or "")[:100],
            )
        console.print(table)
        evaluated = [r for r in results if r["verdict"] not in ("SKIP", "ERROR")]
        console.print(
            f"Tribunales completos: {len(evaluated)}/{len(results)} | "
            f"coste LLM estimado: ${len(evaluated) * COST_PER_TICKER:.2f}"
        )
