"""Ciclo maestro del descubrimiento (Fase W): EXPAND → FEED → SCAN → DRAIN.

Vía CLI del mismo servicio que el endpoint /supply-chain/discovery-cycle
(vía única): reporte del embudo completo en stdout.
"""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand

from apps.supply_chain.services import discovery


class Command(BaseCommand):
    help = "Ciclo de descubrimiento: expandir grafo, alimentarlo, escanear y drenar la cola."

    def add_arguments(self, parser):
        parser.add_argument("--feed-cap", type=int, default=discovery.DISCOVERY_FEED_CAP)
        parser.add_argument("--deadline", type=int, default=discovery.DISCOVERY_CYCLE_DEADLINE_S)

    def handle(self, *args, **options):
        stats = discovery.run_discovery_cycle(
            feed_cap=options["feed_cap"], deadline_seconds=options["deadline"]
        )
        scan, feed, expansion, drain = (
            stats["scan"],
            stats["feed"],
            stats["expansion"],
            stats["drain"],
        )
        self.stdout.write("=== CICLO DE DESCUBRIMIENTO (Fase W) ===")
        self.stdout.write(
            f"EXPANSIÓN  · empresas auto-ingestidas: {expansion['created']} "
            f"{expansion['tickers']} · sin resolver: {expansion['unresolved']}"
        )
        self.stdout.write(
            f"FEED       · 10-K analizados: {feed['analyzed']} "
            f"(fallidos: {feed['failed']}, "
            f"semana: {feed['weekly_extractions']}/{discovery.DISCOVERY_FEED_CAP}) "
            f"{feed['companies']}"
            + (" · [CAP SEMANAL] " if feed["skipped_cap"] else "")
            + (" · [DEADLINE] " if feed["deadline_hit"] else "")
        )
        self.stdout.write(
            f"SCAN       · grupos centrales: {scan['central_groups']} · resueltos: "
            f"{scan['resolved']} · no evaluables: {scan['unresolvable']} · encolados: "
            f"{len(scan['enqueued'])} · ya en cola: {scan['already_queued']}"
        )
        for e in scan["enqueued"]:
            self.stdout.write(
                f"  + {e['ticker']} ({e['supplier_name']}) score={e['score']} "
                f"centralidad={e['centrality']} ruido={e['noise']}"
            )
        self.stdout.write(
            f"DRAIN      · evaluados MAGI: {len(drain['evaluated'])} · rechazados: "
            f"{len(drain['rejected'])} · telegram: {drain['alerted']}"
        )
        for e in drain["evaluated"]:
            self.stdout.write(f"  ⭐ {e['ticker']}: {e['verdict']}")
        for r in drain["rejected"]:
            self.stdout.write(f"  ⛔ {r['ticker']}: {r['error'][:120]}")
        self.stdout.write(f"DURACIÓN   · {stats['duration_s']}s")
        self.stdout.write(json.dumps(stats["scan"].get("enqueued", []), default=str))
