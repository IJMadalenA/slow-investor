from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

from django.urls import reverse_lazy
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Env(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    secret_key: str = "insecure-dev-only-secret-key"
    debug: bool = False
    api_key: str = ""
    database_url: str = "postgres://slow_investor:slow_investor@localhost:5432/slow_investor"
    allowed_hosts: str = "*"
    openrouter_api_key: str = ""
    openrouter_model: str = "deepseek/deepseek-v4-flash"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openbb_fmp_api_key: str = ""
    openbb_tiingo_token: str = ""
    openbb_alpha_vantage_api_key: str = ""
    nlp_engine_url: str = "http://nlp_engine:8001"
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""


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
OPENROUTER_MODEL = env.openrouter_model
OPENROUTER_BASE_URL = env.openrouter_base_url
FMP_API_KEY = env.openbb_fmp_api_key
TIINGO_TOKEN = env.openbb_tiingo_token
NLP_ENGINE_URL = env.nlp_engine_url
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
    "SITE_TITLE": "slow-investor",
    "SITE_HEADER": "slow-investor",
    "SITE_SUBHEADER": "Data Engine — Deep Value",
    "SITE_SYMBOL": "database",
    "SHOW_HISTORY": True,
    "SHOW_VIEW_ON_SITE": False,
    "THEME": None,
    "SITE_LINKS": [
        {
            "name": "Teable",
            "url": "http://localhost:8081",
            "icon": "table_chart",
            "target": "_blank",
        },
    ],
    "SIDEBAR": {
        "navigation": [
            {
                "title": "Dashboard",
                "separator": True,
                "items": [
                    {
                        "title": "Panorama",
                        "icon": "dashboard",
                        "link": "/admin/dashboard/",
                    },
                    {
                        "title": "Radar",
                        "icon": "radar",
                        "link": "/admin/radar/",
                    },
                    {
                        "title": "Calendario",
                        "icon": "calendar",
                        "link": "/admin/calendar/",
                    },
                ],
            },
            {
                "title": "Filings",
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
                ],
            },
            {
                "title": "Fundamentals",
                "separator": True,
                "items": [
                    {
                        "title": "Statements",
                        "icon": "table_chart",
                        "link": reverse_lazy("admin:fundamentals_statement_changelist"),
                    },
                ],
            },
            {
                "title": "Market",
                "separator": True,
                "items": [
                    {
                        "title": "Precios diarios",
                        "icon": "bar_chart",
                        "link": reverse_lazy("admin:market_dailyprice_changelist"),
                    },
                ],
            },
            {
                "title": "Portfolio",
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
                "title": "Supply Chain",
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
                "title": "Accesos",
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
