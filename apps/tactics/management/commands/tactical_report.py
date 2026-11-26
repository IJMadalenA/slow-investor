"""Línea base de ejecución (etapa 00 del refactor experimental).

Informe de solo lectura: ocupación de capital, heat, embudo, fills del LIMIT,
PnL por causa y tiempo en mercado. No escribe en la base.

  uv run python manage.py tactical_report --days 90
  uv run python manage.py tactical_report --days 90 --save
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.broker.alpaca_service import AlpacaService
from apps.tactics.services.execution_metrics import build_report, format_report


class Command(BaseCommand):
    help = "Línea base de ejecución: ocupación, fills, PnL por causa. Solo lectura."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--days", type=int, default=90, help="Ventana en días (default 90).")
        parser.add_argument(
            "--no-broker",
            action="store_true",
            help="No consulta la cuenta real (degrada a SIN_BROKER).",
        )
        parser.add_argument(
            "--save",
            action="store_true",
            help="Guarda el informe en docs/refactor/baselines/YYYY-MM-DD.md.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        account = None if options["no_broker"] else self._read_account()
        report = build_report(int(options["days"]), account=account)
        text = format_report(report)
        self.stdout.write(text)
        if options["save"]:
            path = (
                Path(settings.BASE_DIR)
                / "docs"
                / "refactor"
                / "baselines"
                / f"{timezone.localdate().isoformat()}.md"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text + "\n", encoding="utf-8")
            self.stdout.write(f"\nguardado: {path}")

    def _read_account(self) -> dict[str, Any] | None:
        """Degradación deliberada: un fallo del broker no tumba el informe."""
        service: AlpacaService | None = None
        try:
            service = AlpacaService()
            return service.get_account()
        except Exception as exc:
            self.stderr.write(f"broker no disponible: {exc}")
            return None
        finally:
            if service is not None:
                service.close()
