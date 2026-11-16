from __future__ import annotations

from collections.abc import MutableMapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from django.templatetags.static import static
from django.urls import reverse_lazy
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Env(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")
    tactical_nominal_equity: int = 0
    # Alpha First (2026-11-16): congelar compras nuevas durante la remediación.
    tactical_buy_paused: bool = False
    tactical_strategy_version: str = "v1"

    secret_key: str = "insecure-dev-only-secret-key"
    debug: bool = False
    api_key: str = ""
    database_url: str = "postgres://slow_investor:slow_investor@localhost:5433/slow_investor"
    allowed_hosts: str = "*"
    openrouter_api_key: str = ""
    openrouter_model: str = "deepseek/deepseek-v4-flash-0731"
    openrouter_model_operative: str = "deepseek/deepseek-v4-pro-0813"
    openrouter_model_frontier: str = "moonshotai/kimi-k3"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_decision_model: str = "~typesafe/jev-latest"
    openbb_fmp_api_key: str = ""
    openbb_tiingo_token: str = ""
    openbb_alpha_vantage_api_key: str = ""
    # Fase A.1: brazo de ejecución Alpaca (solo paper). ALPACA_PAPER=False con
    # credenciales presentes = arranque crash (kill-switch ontológico).
    alpaca_paper: bool = False
    alpaca_key_id: str = ""
    alpaca_secret_key: str = ""
    nlp_engine_url: str = "http://nlp_engine:8001"
    kronos_engine_url: str = "http://kronos:8003"
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    # Fase 2 de observabilidad: autopsia de código vía GlitchTip. Vacío =
    # el sistema ni se entera (doctrina: sin DSN no rompe, no reporta).
    sentry_dsn: str = ""


env = Env()


def _parse_db_url(url: str) -> dict[str, str]:
    parsed = urlparse(url)
    engine = "postgresql" if parsed.scheme in {"postgres", "postgresql"} else parsed.scheme
    return {
        "ENGINE": f"django.db.backends.{engine}",
        "NAME": parsed.path.lstrip("/") or "postgres",
        "USER": parsed.username or "",
        "PASSWORD": parsed.password or "",
        "HOST": parsed.hostname or "localhost",
        "PORT": str(parsed.port or 5432),
    }


SECRET_KEY = env.secret_key
DEBUG = env.debug
API_KEY = env.api_key
ALLOWED_HOSTS = [h.strip() for h in env.allowed_hosts.split(",") if h.strip()]
OPENROUTER_API_KEY = env.openrouter_api_key
# Flota de 3 modelos (decreto del operador):
#   OPENROUTER_MODEL          = Motor de Percepción (extracción 10-K, devora tokens)
#   OPENROUTER_MODEL_OPERATIVE = Intelecto Operativo (Tribunal MAGI, 90% veredictos)
#   OPENROUTER_MODEL_FRONTIER  = Juez de Última Instancia (compuertas A y B, Kimi K3)
OPENROUTER_MODEL = env.openrouter_model
OPENROUTER_MODEL_OPERATIVE = env.openrouter_model_operative
OPENROUTER_MODEL_FRONTIER = env.openrouter_model_frontier
OPENROUTER_BASE_URL = env.openrouter_base_url
# Motor determinista (Fase D2): modelo de decisión vía /api/alpha/decisions.
# El prefijo "~" es obligatorio: chat/completions rechaza modelos de decisión.
OPENROUTER_DECISION_MODEL = env.openrouter_decision_model
DECISION_TIMEOUT = 10
# Suelo de confianza calibrada para compuertas deterministas (Fase D3). Por
# debajo, la compuerta emite su banda de incertidumbre y deja SystemEvent.
DECISION_CONFIDENCE_MIN = 0.85
FMP_API_KEY = env.openbb_fmp_api_key
TIINGO_TOKEN = env.openbb_tiingo_token
NLP_ENGINE_URL = env.nlp_engine_url
# Kronos (shadow mode): servicio stateless de inferencia GPU.
KRONOS_ENGINE_URL = env.kronos_engine_url
KRONOS_MODEL = "NeoQuasar/Kronos-base"
KRONOS_TOKENIZER = "NeoQuasar/Kronos-Tokenizer-base"
KRONOS_LOOKBACK = 400
KRONOS_PRED_LEN = 20
KRONOS_SAMPLE_COUNT = 3
KRONOS_TEMPERATURE = 1.0
KRONOS_TOP_P = 0.9
KRONOS_SHADOW_CAP = 60
# Frescura máxima del último close para anclar un forecast (días).
KRONOS_MAX_PRICE_AGE_DAYS = 7
# Cutoff out-of-sample: Kronos se publicó 2025-08; las anclas
# anteriores son in-sample y no sirven para el gate.
KRONOS_BACKTEST_CUTOFF = "2025-08-17"
TELEGRAM_BOT_TOKEN = env.telegram_bot_token
TELEGRAM_CHAT_ID = env.telegram_chat_id
ALPHA_VANTAGE_API_KEY = env.openbb_alpha_vantage_api_key

INSTALLED_APPS = [
    "unfold",
    "unfold.contrib.filters",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "apps.core",
    "apps.filings",
    "apps.fundamentals",
    "apps.supply_chain",
    "apps.market",
    "apps.portfolio",
    "apps.nlp",
    "apps.whales",
    "apps.tactics",
    "apps.broker",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "apps.core.middleware.ApiKeyMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

UNFOLD = {
    "SITE_TITLE": "NERV",
    "SITE_HEADER": "SLOW-INVESTOR",
    "SITE_SUBHEADER": "特務機関 // DEEP VALUE DATA ENGINE",
    "SITE_SYMBOL": "radar",
    "SITE_FAVICONS": [
        {"rel": "icon", "href": "/static/img/nerv_favicon.svg", "type": "image/svg+xml"},
    ],
    "SHOW_HISTORY": True,
    "SHOW_VIEW_ON_SITE": False,
    "THEME": "dark",
    # NERV Operations Console — OKLCH ramps anchored at canonical hexes:
    # base 800=#1A1A1A 900=#0A0A0A 950=#000000 100=#E0E0E0 · primary 500=#FF9900
    "COLORS": {
        "base": {
            "50": "oklch(98.5% 0.000 0)",
            "100": "oklch(90.7% 0.000 0)",
            "200": "oklch(80.8% 0.000 0)",
            "300": "oklch(71.0% 0.000 0)",
            "400": "oklch(61.1% 0.000 0)",
            "500": "oklch(51.3% 0.000 0)",
            "600": "oklch(41.5% 0.000 0)",
            "700": "oklch(31.6% 0.000 0)",
            "800": "oklch(21.8% 0.000 0)",
            "900": "oklch(14.5% 0.000 0)",
            "950": "oklch(0% 0.000 0)",
        },
        "primary": {
            "50": "oklch(99% 0.068 64.6)",
            "100": "oklch(99% 0.091 64.6)",
            "200": "oklch(99% 0.113 64.6)",
            "300": "oklch(94.2% 0.134 64.6)",
            "400": "oklch(85.7% 0.154 64.6)",
            "500": "oklch(77.2% 0.174 64.6)",
            "600": "oklch(69.7% 0.154 64.6)",
            "700": "oklch(62.2% 0.134 64.6)",
            "800": "oklch(55.7% 0.113 64.6)",
            "900": "oklch(49.2% 0.091 64.6)",
            "950": "oklch(40.7% 0.068 64.6)",
        },
        "font": {
            "subtle-light": "var(--color-base-500)",
            "subtle-dark": "var(--color-base-500)",
            "default-light": "var(--color-base-200)",
            "default-dark": "var(--color-base-300)",
            "important-light": "var(--color-base-900)",
            "important-dark": "var(--color-base-100)",
        },
    },
    "STYLES": [lambda request: static("css/nerv_unfold.css")],
    "SITE_LINKS": [],
    "SIDEBAR": {
        "navigation": [
            {
                "title": "Dashboard 監視",
                "separator": True,
                "items": [
                    {
                        "title": "Panorama",
                        "icon": "dashboard",
                        "link": "/admin/dashboard/",
                    },
                    {
                        "title": "Radar 電探",
                        "icon": "radar",
                        "link": "/admin/radar/",
                    },
                    {
                        "title": "Calendario 日程",
                        "icon": "calendar_month",
                        "link": "/admin/calendar/",
                    },
                    {
                        "title": "Evaluar 判定",
                        "icon": "psychology",
                        "link": "/admin/evaluate/",
                    },
                    {
                        "title": "Whales 鯨",
                        "icon": "water",
                        "link": "/admin/whales/",
                    },
                    {
                        "title": "Monitor 診断",
                        "icon": "monitoring",
                        "link": "/admin/monitor/",
                    },
                    {
                        "title": "Rendimiento 成績",
                        "icon": "analytics",
                        "link": "/admin/performance/",
                    },
                    {
                        "title": "Supply Chain 供給",
                        "icon": "hub",
                        "link": "/admin/supply-chain/",
                    },
                    {
                        "title": "Pólizas 戦術",
                        "icon": "shield",
                        "link": "/admin/polizas/",
                    },
                ],
            },
            {
                "title": "Tribunal 法廷",
                "separator": True,
                "items": [
                    {
                        "title": "Veredictos",
                        "icon": "gavel",
                        "link": reverse_lazy("admin:supply_chain_tribunalverdict_changelist"),
                    },
                    {
                        "title": "Outcomes",
                        "icon": "fact_check",
                        "link": reverse_lazy("admin:supply_chain_verdictoutcome_changelist"),
                    },
                    {
                        "title": "Transiciones de tesis",
                        "icon": "sync_alt",
                        "link": reverse_lazy("admin:supply_chain_thesistransition_changelist"),
                    },
                    {
                        "title": "Cola de descubrimiento",
                        "icon": "travel_explore",
                        "link": reverse_lazy("admin:supply_chain_discoveryqueue_changelist"),
                    },
                ],
            },
            {
                "title": "Táctica 戦術",
                "separator": True,
                "items": [
                    {
                        "title": "Trade Blueprints",
                        "icon": "receipt_long",
                        "link": reverse_lazy("admin:tactics_tradeblueprint_changelist"),
                    },
                ],
            },
            {
                "title": "Filings 書類",
                "separator": True,
                "items": [
                    {
                        "title": "Companies",
                        "icon": "domain",
                        "link": reverse_lazy("admin:filings_company_changelist"),
                    },
                    {
                        "title": "Filings SEC",
                        "icon": "description",
                        "link": reverse_lazy("admin:filings_filing_changelist"),
                    },
                    {
                        "title": "Filing Documents",
                        "icon": "folder_open",
                        "link": reverse_lazy("admin:filings_filingdocument_changelist"),
                    },
                    {
                        "title": "Insiders",
                        "icon": "person_search",
                        "link": reverse_lazy("admin:filings_insidertransaction_changelist"),
                    },
                    {
                        "title": "Bloqueos de ingesta",
                        "icon": "block",
                        "link": reverse_lazy("admin:filings_ingestionblock_changelist"),
                    },
                ],
            },
            {
                "title": "Fundamentals 基礎",
                "separator": True,
                "items": [
                    {
                        "title": "Statements",
                        "icon": "table_chart",
                        "link": reverse_lazy("admin:fundamentals_statement_changelist"),
                    },
                    {
                        "title": "Anclas intrínsecas",
                        "icon": "anchor",
                        "link": reverse_lazy("admin:fundamentals_valuationfact_changelist"),
                    },
                ],
            },
            {
                "title": "Market 市場",
                "separator": True,
                "items": [
                    {
                        "title": "Precios diarios",
                        "icon": "bar_chart",
                        "link": reverse_lazy("admin:market_dailyprice_changelist"),
                    },
                    {
                        "title": "Supervivientes del sweep",
                        "icon": "filter_alt",
                        "link": reverse_lazy("admin:market_sweepsurvivor_changelist"),
                    },
                ],
            },
            {
                "title": "Portfolio 資産",
                "separator": True,
                "items": [
                    {
                        "title": "Posiciones",
                        "icon": "payments",
                        "link": reverse_lazy("admin:portfolio_position_changelist"),
                    },
                ],
            },
            {
                "title": "Supply Chain 供給",
                "separator": True,
                "items": [
                    {
                        "title": "Extracciones",
                        "icon": "hub",
                        "link": reverse_lazy("admin:supply_chain_extraction_changelist"),
                    },
                    {
                        "title": "Menciones proveedores",
                        "icon": "local_shipping",
                        "link": reverse_lazy("admin:supply_chain_suppliermention_changelist"),
                    },
                    {
                        "title": "Menciones clientes",
                        "icon": "group",
                        "link": reverse_lazy("admin:supply_chain_customermention_changelist"),
                    },
                    {
                        "title": "Menciones riesgos",
                        "icon": "warning",
                        "link": reverse_lazy("admin:supply_chain_riskmention_changelist"),
                    },
                ],
            },
            {
                "title": "Whales 鯨",
                "separator": True,
                "items": [
                    {
                        "title": "Filers vigilados",
                        "icon": "visibility",
                        "link": reverse_lazy("admin:whales_watchedfiler_changelist"),
                    },
                    {
                        "title": "Transacciones",
                        "icon": "swap_horiz",
                        "link": reverse_lazy("admin:whales_filertransaction_changelist"),
                    },
                    {
                        "title": "Holdings 13F",
                        "icon": "inventory_2",
                        "link": reverse_lazy("admin:whales_filer13fholding_changelist"),
                    },
                ],
            },
            {
                "title": "Sistema 機構",
                "separator": True,
                "items": [
                    {
                        "title": "Eventos del sistema",
                        "icon": "event_note",
                        "link": reverse_lazy("admin:core_systemevent_changelist"),
                    },
                    {
                        "title": "Alertas de margen",
                        "icon": "notification_important",
                        "link": reverse_lazy("admin:core_marginalert_changelist"),
                    },
                    {
                        "title": "Corridas de ingesta",
                        "icon": "downloading",
                        "link": reverse_lazy("admin:core_ingestionrun_changelist"),
                    },
                ],
            },
            {
                "title": "Accesos 人事",
                "separator": True,
                "items": [
                    {
                        "title": "Usuarios",
                        "icon": "manage_accounts",
                        "link": reverse_lazy("admin:auth_user_changelist"),
                    },
                    {
                        "title": "Grupos",
                        "icon": "groups",
                        "link": reverse_lazy("admin:auth_group_changelist"),
                    },
                ],
            },
        ],
    },
}

DATABASES = {"default": _parse_db_url(env.database_url)}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = False
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# F35.1: telemetría del embudo — trazas [LEVEL] TICKER - evento en stderr.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"funnel": {"format": "[%(levelname)s] %(message)s"}},
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "funnel",
        }
    },
    "loggers": {
        "apps": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}

# --- Fase 58: Motor de Ejecución Táctica (Risk-First) ---
# Fase 73: equity operable REAL de la cuenta (posiciones + cash, Alpaca paper).
# Manda sobre la cartera registrada, que solo refleja posiciones.
TACTICAL_NOMINAL_EQUITY = env.tactical_nominal_equity
TACTICAL_BUY_PAUSED = env.tactical_buy_paused
TACTICAL_STRATEGY_VERSION = env.tactical_strategy_version

# --- Fase A.1: brazo de ejecución Alpaca (adapter aislado en apps/broker) ---
# Solo paper-api: la ruta live NO existe en el código de esta fase.
ALPACA_PAPER = env.alpaca_paper
ALPACA_KEY_ID = env.alpaca_key_id
ALPACA_SECRET_KEY = env.alpaca_secret_key


# --- Observabilidad Fase 2: autopsia de código vía GlitchTip (Sentry-SDK) ---
# Doctrina: el SDK SOLO se inicializa si SENTRY_DSN existe en el .env. Sin
# DSN el sistema funciona idéntico y no reporta a nadie. traces_sample_rate=0:
# solo excepciones (autopsia), cero overhead de tracing en el hot path.
def _before_send(event: MutableMapping[str, Any], hint: Any) -> MutableMapping[str, Any] | None:
    """Fase Ruido: el ruido de guardas de datos se agrupa por familia (un
    barrido de 715 tickers colapsa a 1-2 issues en vez de uno por ticker);
    las excepciones reales pasan intactas con su fingerprint por defecto.

    Ruido de proveedor (auditoría 2026-10-19): los logs ERROR internos de
    yfinance (delisted, Failed download, Period inválido) disparaban cientos
    de issues y una alerta de Telegram por minuto durante el backfill. El
    ruido de un proveedor externo no es autopsia de código: se descarta
    devolviendo None (el SDK no envía el evento)."""
    logentry = event.get("logentry") or {}
    formatted = str(logentry.get("formatted") or logentry.get("message") or "")
    values = (event.get("exception") or {}).get("values") or []
    first_type = str(values[0].get("type") or "") if values else ""
    if str(event.get("logger") or "").startswith("yfinance") or first_type.startswith("YF"):
        return None
    if logentry and any(
        patron in formatted
        for patron in ("possibly delisted", "Failed download", "Period 'max' is invalid")
    ):
        return None
    if "DATA_SCALE" in formatted:
        event["fingerprint"] = ["data-scale"]
    elif "DATA_CORRUPTED" in formatted or "MKT_CAP_CORRUPTED" in formatted:
        event["fingerprint"] = ["data-corrupted"]
    else:
        if values and values[0].get("type") == "UpstreamError":
            event["fingerprint"] = ["dei-upstream"]
    return event


if env.sentry_dsn:
    import sentry_sdk

    sentry_sdk.init(
        dsn=env.sentry_dsn,
        environment="slow-investor",
        send_default_pii=False,
        traces_sample_rate=0,
        # ty: ignore[invalid-argument-type] — sentry_sdk declara Event como TypedDict
        before_send=_before_send,
    )
