from __future__ import annotations

from django.apps import AppConfig
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


def ensure_paper_config() -> None:
    """Kill-switch ontológico (Fase A.1): credenciales Alpaca sin ALPACA_PAPER
    =True es intentar operar contra dinero real — arranque crash. Sin
     credenciales la app arranca normal (CI/CD); los comandos fallan loud."""
    creds = bool(settings.ALPACA_KEY_ID and settings.ALPACA_SECRET_KEY)
    if creds and not settings.ALPACA_PAPER:
        raise ImproperlyConfigured(
            "kill-switch Alpaca: credenciales presentes con ALPACA_PAPER=False "
            "— se niega el arranque (fase A.1 es paper-only)"
        )


class BrokerConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.broker"

    def ready(self) -> None:
        ensure_paper_config()
