"""Configuración de la app whales (F56: perfiles de ballenas)."""

from django.apps import AppConfig


class WhalesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.whales"

    def ready(self):
        """Registro admin en ready() — durante setup() el register silencioso
        no persistía (56.e.8: bug cazado con assert en el propio módulo)."""
        from django.contrib import admin

        from .admin import Filer13FHoldingAdmin, FilerTransactionAdmin, WatchedFilerAdmin
        from .models import Filer13FHolding, FilerTransaction, WatchedFiler

        admin.site.register(WatchedFiler, WatchedFilerAdmin)
        admin.site.register(FilerTransaction, FilerTransactionAdmin)
        admin.site.register(Filer13FHolding, Filer13FHoldingAdmin)
