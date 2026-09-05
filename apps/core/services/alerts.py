"""Alertas Telegram para el Portfolio Monitor (F30.A).

Sin dependencias nuevas: httpx directo contra la Bot API. Si el token no
está configurado, devuelve False sin lanzar (modo silencioso para dev).
"""

from __future__ import annotations

import logging

import httpx
from django.conf import settings

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"


def send_telegram_alert(text: str) -> bool:
    """Envía un mensaje al chat configurado. Devuelve True si se entregó."""
    token = getattr(settings, "TELEGRAM_BOT_TOKEN", "") or ""
    chat_id = getattr(settings, "TELEGRAM_CHAT_ID", "") or ""
    if not token or not chat_id:
        logger.warning("alerta Telegram omitida: token o chat sin configurar")
        return False
    url = f"{TELEGRAM_API}/bot{token}/sendMessage"
    try:
        resp = httpx.post(
            url,
            json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
            timeout=15,
        )
        resp.raise_for_status()
        body = resp.json()
        if not body.get("ok"):
            logger.warning("Telegram rechazó el mensaje: %s", body)
            return False
        return True
    except (httpx.HTTPError, ValueError) as exc:
        # ValueError: 200 con cuerpo no-JSON (proxy/HTML) — resp.json() explota.
        # La alerta jamás tumba al llamador (Fase A, A-5).
        # L5-2 (decreto): el exc de httpx arrastra la URL con el bot-token —
        # jamás traceback ni mensaje crudo: solo el tipo de la excepción.
        logger.warning("alerta Telegram no entregada (%s)", type(exc).__name__)
        return False
