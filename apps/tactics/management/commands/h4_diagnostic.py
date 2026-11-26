"""Diagnóstico H4 (etapa 07): muro de valoración y geometría del riesgo."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.tactics.services.h4_diagnostic import build_report, format_report


class Command(BaseCommand):
    help = "Diagnóstico solo lectura: abortos por valoración (4A) y rejilla TP/SL (4B)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--days", type=int, default=90, help="Ventana en días (default 90).")
        parser.add_argument(
            "--save",
            action="store_true",
            help="Escribe el informe en docs/refactor/baselines/YYYY-MM-DD-h4.md.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        report = build_report(options["days"])
        text = format_report(report)
        self.stdout.write(text)
        if options["save"]:
            path = (
                Path(settings.BASE_DIR)
                / "docs/refactor/baselines"
                / f"{timezone.localdate()}-h4.md"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text + "\n", encoding="utf-8")
            self.stdout.write(f"guardado: {path}")
