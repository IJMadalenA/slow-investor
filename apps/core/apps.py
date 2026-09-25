"""AppConfig de core: faulthandler para diagnóstico de ciclos colgados.

Auditoría 2026-09-25: un ciclo de discovery estuvo 65 min sin una sola SQL
y sin stack visible. Con esto, `docker kill -s USR1 slow_investor-web-1`
vuelca TODOS los stacks al log (stderr) sin parar el proceso.
"""

import contextlib
import faulthandler
import signal

from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "apps.core"
    label = "core"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        # Sin main thread (tests) o señal ya tomada: diagnóstico best-effort.
        with contextlib.suppress(ValueError, RuntimeError, OSError):
            faulthandler.register(signal.SIGUSR1)
