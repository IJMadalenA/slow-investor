"""Retro-score fast-track de outcomes (auditoría 2026-10-19).

Resuelve los horizontes 15/30/60/90d de TODOS los outcomes con el precio ya
en DB (medición del pasado, sin lookahead). Idempotente: las claves ya
medidas no se reescriben — se puede correr tras cada arranque sin coste.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.core.models import SystemEvent
from apps.supply_chain.models import VerdictOutcome
from apps.supply_chain.services.outcomes import measure_fast_track


class Command(BaseCommand):
    help = "Retro-score fast-track (15/30/60/90d) de todos los outcomes."

    def handle(self, *args: Any, **options: Any) -> None:
        today = timezone.now().date()
        cache: dict[Any, Any] = {}
        matured = unmeasurable = pending = 0
        qs = VerdictOutcome.objects.select_related("verdict", "verdict__company")
        total = qs.count()
        for outcome in qs.iterator(chunk_size=200):
            st = measure_fast_track(outcome, today, benchmark_cache=cache)
            if st == VerdictOutcome.FastStatus.MATURED:
                matured += 1
            elif st == VerdictOutcome.FastStatus.UNMEASURABLE:
                unmeasurable += 1
            else:
                pending += 1
        summary = (
            f"retro-score fast-track: {matured} maduras · "
            f"{unmeasurable} inmedibles · {pending} pendientes de {total}"
        )
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.SCORE,
            message=summary,
            payload={
                "total": total,
                "matured": matured,
                "unmeasurable": unmeasurable,
                "pending": pending,
            },
        )
        self.stdout.write(summary)
