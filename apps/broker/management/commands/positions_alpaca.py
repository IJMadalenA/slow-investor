"""Cartera espejo read-only (A.2+): posiciones Alpaca vs blueprints FILLED.

Vía manual de operación (el endpoint es la vía del orquestador — Q2:
exactamente el mismo servicio). Sin escrituras en DB por decreto.
"""

from django.core.management.base import BaseCommand

from apps.broker.services.mirror import run_mirror


class Command(BaseCommand):
    help = (
        "Espejo read-only de la cartera: posiciones reales de Alpaca "
        "cruzadas con blueprints FILLED (cero escrituras)."
    )

    def handle(self, *args, **options) -> None:
        data = run_mirror()
        for row in data["positions"]:
            ocos = ",".join(o["status"] for o in row["ocos"]) or "-"
            self.stdout.write(
                f"{row['ticker']:6} qty {row['alpaca_qty']} (bp {row['blueprint_qty']}) "
                f"@ {row['avg_entry_price']} ahora {row['current_price']} "
                f"P&L {row['unrealized_pl']} OCO {ocos}"
            )
        for u in data["unknown"]:
            self.stdout.write(
                self.style.WARNING(
                    f"DESCONOCIDA {u['symbol']} qty {u['qty']} @ {u['avg_entry_price']} "
                    f"P&L {u['unrealized_pl']} — posición Alpaca sin blueprint"
                )
            )
        for m in data["mismatched"]:
            self.stdout.write(
                self.style.ERROR(
                    f"SIN POSICIÓN {m['ticker']} bp {m['blueprint_qty']} "
                    "— ¿OCO ejecutado sin resolver?"
                )
            )
        self.stdout.write(
            f"total: {data['total']} posiciones Alpaca · "
            f"{len(data['positions'])} con blueprint · "
            f"{len(data['unknown'])} desconocidas · "
            f"{len(data['mismatched'])} sin posición"
        )
