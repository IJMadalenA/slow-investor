"""Single-flight de operaciones orquestadas (Fase F, F-1/F-2).

Lock de SESIÓN de Postgres (pg_advisory_lock), no de transacción: el trabajo
orquestado dura minutos y hace llamadas LLM — retener un lock de transacción
durante red viola la doctrina "las llamadas a red/LLM no deben retener locks
en la DB" (evaluate_view, F-3). El lock de sesión vive fuera de cualquier
transacción, se libera explícitamente en finally y muere solo si la conexión
muere (crash del worker → liberación automática).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

# Claves estables del espacio de advisory locks (58000001 = heat de cartera,
# blueprint.py). El segundo worker ESPERA, encuentra la tarea vacía y retorna
# stats limpios: sin doble LLM, sin veredictos duplicados, sin Telegram doble.
SINGLE_FLIGHT_DISCOVERY = 58000002
SINGLE_FLIGHT_ANCHORS = 58000003
SINGLE_FLIGHT_RADAR = 58000004


@contextmanager
def single_flight(key: int) -> Iterator[None]:
    """Exclusión mutua de operación por clave: el 2º invocante espera su turno."""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s)", [key])
        try:
            yield
        finally:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [key])
