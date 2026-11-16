"""Comando del shadow ledger v2."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.tactics.services.shadow import (
    create_retro_shadows,
    gate_audit,
    shadow_report,
    update_open_shadows,
)


class Command(BaseCommand):
    help = "Crea/actualiza trades hipotéticos v2 y reporta alpha vs SPY."

    def add_arguments(self, parser):
        parser.add_argument("--create-retro", action="store_true")
        parser.add_argument("--update", action="store_true")
        parser.add_argument("--report", action="store_true")
        parser.add_argument("--audit", action="store_true")
        parser.add_argument("--start", default="2026-08-23")
        parser.add_argument("--end", default=str(date.today()))
        parser.add_argument("--output")

    def handle(self, *args, **options):
        created = updated = 0
        if options["create_retro"]:
            created = create_retro_shadows(
                date.fromisoformat(options["start"]), date.fromisoformat(options["end"])
            )
        if options["update"] or not (options["create_retro"] or options["report"]):
            updated = update_open_shadows()
        report = shadow_report() if (options["report"] or not options["create_retro"]) else None
        audit = (
            gate_audit(date.fromisoformat(options["start"]), date.fromisoformat(options["end"]))
            if options["audit"]
            else None
        )
        payload = {"created": created, "updated": updated, "report": report, "audit": audit}
        if options["output"]:
            output = Path(options["output"])
            if not output.is_absolute():
                output = Path(settings.BASE_DIR) / output
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        self.stdout.write(json.dumps(payload, ensure_ascii=False))
