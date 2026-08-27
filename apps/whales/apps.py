"""Configuración de la app whales (F56: perfiles de ballenas)."""

from django.apps import AppConfig


class WhalesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.whales"
