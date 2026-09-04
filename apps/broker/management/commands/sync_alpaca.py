"""El Vigía (Fase A.2): CLI del circuito de vuelta.

Thin wrapper sobre apps/broker/services/sync.py::run_sync — el endpoint
/api/v1/broker/sync (n8n) comparte la MISMA implementación (Q2: cero
discrepancias de comportamiento por origen de ejecución).
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.broker.services.sync import run_sync


class Command(BaseCommand):
    help = "Sincroniza órdenes, fills y ciclo OCO del broker (idempotente)."

    def handle(self, *args: str, **options: str) -> None:
        stats = run_sync()
        self.stdout.write(
            f"sync_alpaca: {stats['synced']} sync, {stats['filled']} llenadas, "
            f"{stats['closed']} cerradas, {stats['oco']} OCO, {stats['fills']} fills "
            f"nuevos, {stats['errors']} errores aislados, {stats['unknown']} desconocidas, "
            f"{stats['exits']} salidas OCO"
        )
